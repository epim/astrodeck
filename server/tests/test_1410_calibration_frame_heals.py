# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A calibration frame that fails IN the exposure is healed like a light (#1410).

WP 14.2 (#16) heals a LIGHT frame: the exposure raises, the camera then reads
not connected, the reconnect gate runs and the frame is taken again, round the
frame loop so that every gate looks again. `_run_calibration` took its frames in
a `for` loop with no way to repeat an index, so the same strand in a dark set,
a flat set, a cloud-hold dark or a day dark still ended the run `error` (and an
`error` run does not park).

What these pin, each as a number or a state and not a sentence, on the cases
of `test_w14_2_failed_exposure_heals.py` moved onto a calibration target:

* a failed dark with the camera reading NOT connected is healed through the
  real gate and the same index is taken again, once;
* a refusal with the camera still connected is not retried; a second failure of
  the same frame ends the run with its own words; `reconnect_resume` off
  changes nothing; a SafetyAbort is never healed;
* the retaken frame is ONE frame in every count, and the one frame whose wall
  time holds the reconnect is marked as an event;
* every gate looks again before the retake;
* when the gate cannot heal, its own SafetyAbort ends the run and parks, as it
  does for a drop between frames;
* a cloud-hold dark and a flat set (whose metering survives the heal) are
  healed the same way;
* a day dark that cannot be healed ends the run as a drop between two day darks
  already does.

No test waits on a real long sleep: exposures are 0.05 s (the flat set's 1.8 s
flats aside), the reconnect back-off is patched to 10 ms and no assertion is a
duration.
"""
from __future__ import annotations

import asyncio
import copy
import time

import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.devices.base import DeviceError
from astrodeck.events import bus
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target
from astrodeck.sequence.engine import SafetyAbort

pytestmark = pytest.mark.asyncio

FRAMES = 6
REFUSAL = "ASI SDK ASIStartExposure failed (VIDEO_MODE_ACTIVE, code 14)"
HOLD_S = 0.3


@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="Test", latitude=45.0, longitude=-116.0,
                        is_default=False))
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "config_store", store)
    monkeypatch.setattr(engine_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(engine_mod, "RECONNECT_BACKOFF_S", 0.01)
    return store


@pytest.fixture
async def sim_hub(temp_store, monkeypatch):
    monkeypatch.setattr(Hub, "_check_solar",
                        lambda self, ra, dec, *, force=False: None)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _reconnect_resume(store, monkeypatch, *, on: bool) -> None:
    esc = store.cfg().escalation
    monkeypatch.setattr(esc, "reconnect_resume", on)
    monkeypatch.setattr(esc, "reconnect_retries", 2)
    monkeypatch.setattr(store.cfg().safety, "solar_avoidance", False)


@pytest.fixture
def resume_on(temp_store, monkeypatch):
    _reconnect_resume(temp_store, monkeypatch, on=True)
    return temp_store


@pytest.fixture
def resume_off(temp_store, monkeypatch):
    _reconnect_resume(temp_store, monkeypatch, on=False)
    return temp_store


def _dark_plan(count: int = FRAMES) -> SequencePlan:
    """A calibration-only plan: every exposure the camera is asked for is a
    dark frame, so exposure number 3 is dark 3."""
    t = Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
               autofocus_first=False,
               steps=[ExposureStep(exposure_s=0.05, count=count,
                                   frame_type="Dark")])
    return SequencePlan(name="darkstrand", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        cloud_hold_darks=0, targets=[t])


def _light_plan(count: int = FRAMES, *, cloud_hold_darks: int = 0) -> SequencePlan:
    t = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=count)])
    return SequencePlan(name="strand", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        cloud_hold_darks=cloud_hold_darks, targets=[t])


class _Strand:
    """Make the sim camera fail its exposure the way a stranded NativeCamera
    does: from exposure number `fail_on` (1-based, so frames 1 to fail_on - 1
    are banked first) it raises a DeviceError, `refusals` times in all.
    `marks_dropped` is the WP-47 measurement: the failure flips `connected`
    false, and only a fresh `connect()` clears it. `sticky` keeps the camera
    refusing after the reopen (a strand a reopen does not clear)."""

    def __init__(self, cam, *, fail_on: int = 3, refusals: int = 1,
                 marks_dropped: bool = True, sticky: bool = False,
                 fail_calls: frozenset = frozenset(),
                 error: type = DeviceError):
        self.cam = cam
        self.error = error
        self.failed_at = None       # wall time of the first refusal
        self.fail_on = fail_on
        self.fail_calls = fail_calls    # exact exposure numbers that fail, each healed on its own
        self.refusals_left = refusals
        self.marks_dropped = marks_dropped
        self.sticky = sticky
        self.healed = False
        self.calls = 0              # exposures asked of the camera
        self.refused = 0            # exposures that raised
        self.taken = 0              # exposures that returned a frame
        self._expose = cam.expose
        self._connect = cam.connect
        cam.expose = self.expose
        cam.connect = self.connect

    async def expose(self, *a, **k):
        self.calls += 1
        due = (self.calls in self.fail_calls if self.fail_calls
               else self.calls >= self.fail_on and not self.healed
               and self.refusals_left > 0)
        if due:
            self.refused += 1
            self.refusals_left -= 1
            if self.failed_at is None:
                self.failed_at = time.time()
            if self.marks_dropped:
                self.cam.connected = False
            raise self.error(REFUSAL if self.refused == 1
                             else REFUSAL + " (again)")
        frame = await self._expose(*a, **k)
        self.taken += 1
        return frame

    async def connect(self):
        if not self.sticky:
            self.healed = True
        await self._connect()


class _Reconnects:
    """Record every `hub.reconnect_role`, running the real one."""

    def __init__(self, hub, monkeypatch, *, after=None, replace=False):
        self.roles: list[str] = []
        self._hub = hub
        self._real = hub.reconnect_role
        self._after = after
        self._replace = replace
        monkeypatch.setattr(hub, "reconnect_role", self.reconnect_role)

    async def reconnect_role(self, role):
        self.roles.append(role)
        ok = await self._real(role)
        if self._replace:
            old = self._hub.devices[role]
            new = copy.copy(old)
            old.connected = False
            new.connected = True
            self._hub.devices[role] = new
        if self._after is not None:
            self._after()
        return ok


async def _wait(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


_ENDED = ("complete", "error", "aborted", "stopped")


def _lines_since(t0: float, fragment: str) -> list[str]:
    """The log lines the bus has kept since wall time `t0` that contain
    `fragment`. By timestamp and not by count: the ring is bounded and outlives
    a test."""
    return [e["data"]["message"] for e in bus.log_history
            if e.get("type") == "log" and e["ts"] >= t0
            and fragment in e["data"]["message"]]


async def _run_to_the_end(eng, plan):
    """Start `plan` and wait for the run to end; returns the run's session
    ledger. A run that does not end in 20 s is aborted so a failing test
    cannot leave the engine looping.

    THE END STATE IS PUBLISHED BEFORE THE WIND-DOWN RUNS: the run-level
    `except SafetyAbort` sets `aborted` first and only then starts the unsafe
    wind-down (the park, the cooler). So this waits for the run's own task to
    finish as well, and a test may read what the wind-down did."""
    eng.start(plan)
    session = eng._session          # the engine lets go of it when the run ends
    task = eng._task
    ended = await _wait(lambda: eng.state.get("state") in _ENDED)
    if not ended:
        await eng.abort()
    assert ended, f"the run did not end: {eng.state}"
    finished, _pending = await asyncio.wait({task}, timeout=20.0)
    assert finished, f"the run's task did not finish its wind-down: {eng.state}"
    return session


def _files() -> list:
    return sorted(hub_module.CAPTURE_DIR.rglob("*.fit*"))


def _cannot_reconnect(cam) -> None:
    """A camera that, once dropped, does not come back."""

    async def connect():
        raise DeviceError("USB device not found")

    cam.connect = connect


# ---------------------------------------------------------------- the dark set


async def test_a_failed_dark_is_healed_and_retaken(
        sim_hub, resume_on, monkeypatch):
    """`reconnect_resume` is on, the camera measured itself dropped on the dark
    that failed: the gate reopens it and the same dark is taken again, so the
    set finishes all six."""
    strand = _Strand(sim_hub.devices["camera"])
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _dark_plan())

    assert eng.state.get("state") == "complete", (
        f"run ended {eng.state.get('state')!r} after {eng._frames_done} of "
        f"{FRAMES} frames: {eng.state.get('detail')}")
    assert eng._frames_done == FRAMES
    assert strand.refused == 1
    assert reconnects.roles == ["camera"]
    assert sim_hub.devices["camera"].connected is True


async def test_a_refusal_with_the_camera_still_connected_is_not_retried(
        sim_hub, resume_on, monkeypatch):
    """A DeviceError that does NOT leave the camera reading dropped is not a
    drop: nothing is reconnected, nothing is retaken, and the run ends with the
    camera's own words, as before."""
    strand = _Strand(sim_hub.devices["camera"], marks_dropped=False)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _dark_plan())

    assert eng.state.get("state") == "error"
    assert REFUSAL in str(eng.state.get("detail"))
    assert strand.refused == 1
    assert strand.taken == 2, "no frame was retaken"
    assert reconnects.roles == []
    assert eng._frames_done == 2


async def test_the_retake_happens_once_a_second_failure_ends_the_run(
        sim_hub, resume_on, monkeypatch):
    """The same dark fails twice (the reopen did not clear the strand): the
    retake is the only one, and the SECOND error ends the run. Bounded: a loop
    that retook forever would never end, and `_run_to_the_end` aborts it after
    20 s with the refusal count far above two."""
    strand = _Strand(sim_hub.devices["camera"], refusals=50, sticky=True)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _dark_plan())

    assert eng.state.get("state") == "error"
    assert "(again)" in str(eng.state.get("detail")), (
        "the run must end with the second failure's words")
    assert strand.refused == 2
    assert reconnects.roles == ["camera"], "one heal, then the second error"
    assert eng._frames_done == 2


async def test_with_reconnect_resume_off_nothing_changes(
        sim_hub, resume_off, monkeypatch):
    """The setting is off by default and the abort path is unchanged for anyone
    who has not asked: the run ends `error`, the camera is not reopened."""
    strand = _Strand(sim_hub.devices["camera"])
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)
    t0 = time.time()

    await _run_to_the_end(eng, _dark_plan())

    assert eng.state.get("state") == "error"
    assert REFUSAL in str(eng.state.get("detail"))
    assert strand.refused == 1
    assert reconnects.roles == []
    assert sim_hub.devices["camera"].connected is False
    assert eng._frames_done == 2
    assert _lines_since(t0, "taking the frame again") == []
    assert _lines_since(t0, "reconnecting") == []


def _counts(eng, session) -> dict:
    return {
        "frames_done": eng._frames_done,
        "done_per_step": sorted(eng._done.values()),
        "ledger_rows": len(session.frames),
        "saved_files": len(_files()),
    }


def _watch_event_flags(eng) -> list[bool]:
    """The per-frame `_frame_had_event` flag as `_record_frame` finds it, one
    entry per banked frame. A frame that carried an event (a dither, a sweep, a
    reconnect) is left out of the overhead average, so its wall time never
    reaches the finish clock; reading the flag is how this shows it without a
    timing race."""
    flags: list[bool] = []
    real = eng._record_frame

    def spy(*a, **k):
        flags.append(bool(eng._frame_had_event))
        return real(*a, **k)

    eng._record_frame = spy
    return flags


async def test_one_healed_dark_is_one_frame_in_every_count(
        sim_hub, resume_on, monkeypatch, tmp_path):
    """Frames done, the ledger rows and the saved files after a healed dark
    equal those of a run that had no failure; and the healed frame, whose wall
    time holds the reconnect, is the one frame left out of the overhead
    average. (`exposures_opened` and `light_starts` are the light loop's own
    counts: `_run_calibration` moves neither.)"""
    strand = _Strand(sim_hub.devices["camera"])
    eng = SequenceEngine(sim_hub)
    healed_flags = _watch_event_flags(eng)
    session = await _run_to_the_end(eng, _dark_plan())
    assert eng.state.get("state") == "complete", eng.state
    healed = _counts(eng, session)

    # The control run: a fresh hub and capture directory, nothing injected.
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "control")
    hub2 = Hub()
    await hub2.connect_sim()
    try:
        control_eng = SequenceEngine(hub2)
        control_flags = _watch_event_flags(control_eng)
        control_session = await _run_to_the_end(control_eng, _dark_plan())
        assert control_eng.state.get("state") == "complete"
        control = _counts(control_eng, control_session)
    finally:
        await hub2.disconnect_all()

    assert control["frames_done"] == FRAMES
    assert control["saved_files"] == FRAMES
    assert healed == control
    assert strand.taken == FRAMES, "six frames came back, the refused one is not among them"
    assert control_flags[2] is False
    assert healed_flags == control_flags[:2] + [True] + control_flags[3:], (
        "exactly the retaken frame is marked as an event")


async def _end_of(hub, plan, *, drop_between_frames: bool, monkeypatch) -> tuple:
    """(state, end_reason, frames, parked) of a run on `hub` whose camera drops
    after frame two and cannot be reopened: measured by the exposure itself, or
    by an idle poll at the frame boundary."""
    cam = hub.devices["camera"]
    eng = SequenceEngine(hub)
    if drop_between_frames:
        _cannot_reconnect(cam)
        real_tick = eng._frame_alerts_tick
        ticks = {"n": 0}

        async def drop_at_the_third_boundary():
            ticks["n"] += 1
            if ticks["n"] == 3:
                cam.connected = False
            return await real_tick()

        monkeypatch.setattr(eng, "_frame_alerts_tick", drop_at_the_third_boundary)
    else:
        _Strand(cam, sticky=True)
        _cannot_reconnect(cam)
    await _run_to_the_end(eng, plan)
    return (eng.state.get("state"), eng.state.get("end_reason"),
            eng._frames_done, await hub.devices["telescope"].is_parked())


async def test_an_unhealable_drop_in_a_dark_ends_as_one_between_frames_does(
        sim_hub, resume_on, monkeypatch, tmp_path):
    """When the gate cannot heal the camera, its own SafetyAbort ends the run:
    the same state and end_reason as a drop measured between frames, the
    abort's wind-down (which parks) and not the error arm (which only stops).
    Before this the in-exposure case ended `error`."""
    t0 = time.time()
    in_exposure = await _end_of(sim_hub, _dark_plan(), drop_between_frames=False,
                                monkeypatch=monkeypatch)
    said = _lines_since(t0, "taking the frame again")

    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "between")
    hub2 = Hub()
    await hub2.connect_sim()
    try:
        between = await _end_of(hub2, _dark_plan(), drop_between_frames=True,
                                monkeypatch=monkeypatch)
    finally:
        await hub2.disconnect_all()

    assert between[0] != "error", between
    assert in_exposure == between, (in_exposure, between)
    assert in_exposure[3] is True and between[3] is True, (
        "the abort's wind-down parks the mount, in both")
    assert len(said) == 1, said
    assert REFUSAL in said[0]


async def test_a_safety_abort_out_of_a_calibration_exposure_is_never_healed(
        sim_hub, resume_on, monkeypatch):
    """`SafetyAbort` is a `DeviceError`, so a handler that took every
    DeviceError would swallow the engine's own stop and take the frame again.
    The capture raises SafetyAbort while the camera reads dropped and the
    setting is on: the run ends as the abort it is, nothing is reconnected, the
    exposure is not opened a second time and no line says it is being
    retaken."""
    strand = _Strand(sim_hub.devices["camera"], error=SafetyAbort)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)
    t0 = time.time()

    await _run_to_the_end(eng, _dark_plan())

    assert (eng.state.get("state"), eng.state.get("end_reason")) == (
        "aborted", "unsafe"), eng.state
    assert reconnects.roles == []
    assert strand.calls == 3 and strand.refused == 1, (
        "the exposure was opened a second time")
    assert _lines_since(t0, "taking the frame again") == []


async def test_every_gate_looks_again_before_the_retake(
        sim_hub, resume_on, monkeypatch):
    """No gate is skipped because time passed. By the time a reconnect is done
    the target's window can have closed. The gate driven here is the frozen stop
    boundary (`_enforce_stop_boundary`): it turns true DURING the reconnect, and
    no dark may be taken after it."""
    strand = _Strand(sim_hub.devices["camera"])
    eng = SequenceEngine(sim_hub)

    def close_the_window():
        target = eng.plan.targets[0]
        eng._frozen[id(target)] = (0.0, time.time() - 1.0)

    reconnects = _Reconnects(sim_hub, monkeypatch, after=close_the_window)

    await _run_to_the_end(eng, _dark_plan())

    assert reconnects.roles == ["camera"], "the failed exposure must be healed first"
    assert strand.taken == 2, (
        "a dark was taken after the window closed during the reconnect")
    assert eng._frames_done == 2
    assert eng.state.get("state") != "error", eng.state


async def test_a_failed_exposure_is_not_left_in_flight_through_the_retake(
        sim_hub, resume_on, monkeypatch):
    """`_begin_frame` marks the exposure in flight (`_frame_started_at`, which
    the published state serves as `frame_started_at_ms`). The attempt that
    failed is not in flight, and the retake goes round the whole gate stack
    before its own `_begin_frame`: `_end_discarded_frame` is what takes the
    marker off in between. Read at the boundary the retake goes round to."""
    strand = _Strand(sim_hub.devices["camera"])
    eng = SequenceEngine(sim_hub)
    seen = []
    real_tick = eng._frame_alerts_tick

    async def tick():
        if strand.refused:
            seen.append(eng._frame_started_at)
        return await real_tick()

    monkeypatch.setattr(eng, "_frame_alerts_tick", tick)

    await _run_to_the_end(eng, _dark_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert seen and seen[0] == 0.0, (
        f"the failed attempt was still marked in flight: {seen[:2]}")


# ------------------------------------------------------------- the hold dark


def _hold_at_the_third_boundary(eng, enter, monkeypatch) -> dict:
    """Open the real hold `enter()` from the third frame boundary's safety gate,
    exactly where the gate itself opens one, and say how long it lasted."""
    seen = {"calls": 0, "held_s": None}
    real_gate = eng._safety_gate

    async def gate(**kw):
        seen["calls"] += 1
        if seen["calls"] == 3 and seen["held_s"] is None:
            started = time.time()
            await enter()
            seen["held_s"] = time.time() - started
        return await real_gate(**kw)

    monkeypatch.setattr(eng, "_safety_gate", gate)
    return seen


async def _cloud_hold_of(eng, monkeypatch):
    """A real `_hold_for_clear` that sees cloud for HOLD_S, then clear."""
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.05)
    started = {"t": None}

    async def probe(target):
        if started["t"] is None:
            started["t"] = time.time()
        return (time.time() - started["t"]) < HOLD_S      # True = cloudy

    monkeypatch.setattr(eng, "_cloud_probe", probe)
    return lambda: eng._hold_for_clear("clouds", eng.plan.targets[0])


class _HoldDarkStrand(_Strand):
    """Refuses the one exposure the cloud hold's dark asks for, picked by the
    engine's state and not by a count: `fail_on` is out of reach, so nothing
    else is ever refused."""

    def __init__(self, cam, eng):
        super().__init__(cam, fail_on=10 ** 6)
        self.eng = eng

    async def expose(self, *a, **k):
        if self.eng._holding_for_clear and self.refused == 0:
            self.fail_calls = frozenset({self.calls + 1})
        return await super().expose(*a, **k)


async def test_a_hold_dark_is_healed_and_retaken_and_the_hold_goes_on(
        sim_hub, resume_on, monkeypatch):
    """A real cloud hold opened at the third frame boundary of a light run that
    asks for one hold dark. The camera drops in that dark's exposure. Before
    this the failure was swallowed by `_hold_darks` ("cloud-hold darks failed"),
    the dark (already counted as taken) was never retried and the light loop's
    own gate healed the camera afterwards: the run completed having lost the
    dark. Now the dark is healed and retaken inside the hold, so the camera
    answers the six lights AND the dark."""
    eng = SequenceEngine(sim_hub)
    strand = _HoldDarkStrand(sim_hub.devices["camera"], eng)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    seen = _hold_at_the_third_boundary(
        eng, await _cloud_hold_of(eng, monkeypatch), monkeypatch)

    await _run_to_the_end(eng, _light_plan(cloud_hold_darks=1))

    assert strand.refused == 1, "premise: the failure was in the hold's dark"
    assert eng._hold_darks_want == 1
    assert seen["held_s"] is not None, seen
    assert eng.state.get("state") == "complete", eng.state
    assert reconnects.roles == ["camera"]
    assert eng._hold_darks_taken == 1
    assert strand.taken == FRAMES + 1, (
        f"the camera answered {strand.taken} exposures: the hold's dark was "
        f"not retaken")


# -------------------------------------------------------------- the flat set


class _SavedOnlyStrand(_Strand):
    """Counts and refuses only SAVED exposures: the metering trials are
    `save=False`, and are neither counted nor refused."""

    async def expose(self, *a, **k):
        if not k.get("save"):
            return await self._expose(*a, **k)
        return await super().expose(*a, **k)


async def _flat_run(hub, *, strand_calls, monkeypatch):
    """One run of the flat step of `test_flat_sequence.py` on `hub`, with its
    simulated panel. Returns (engine, strand or None, the solver's results,
    every Flat capture as (exposure_s, save))."""
    eng = SequenceEngine(hub)
    strand = (_SavedOnlyStrand(hub.devices["camera"],
                               fail_calls=frozenset(strand_calls))
              if strand_calls else None)
    solved: list[tuple] = []
    real_solve = eng._solve_flat_exposure

    async def spy(step, target, start_exposure_s=None):
        out = await real_solve(step, target, start_exposure_s)
        solved.append(out)
        return out

    monkeypatch.setattr(eng, "_solve_flat_exposure", spy)
    captures: list[tuple] = []
    real_capture = hub.capture

    async def capture(exposure_s, gain, offset, binning=1, **kw):
        captures.append((exposure_s, bool(kw.get("save", False)),
                         kw.get("frame_type", "Light")))
        return await real_capture(exposure_s, gain, offset, binning, **kw)

    monkeypatch.setattr(hub, "capture", capture)
    step = ExposureStep(exposure_s=0.5, count=3, frame_type="Flat", gain=0,
                        offset=30, binning=1, adu_target=20000,
                        panel_brightness=180)
    plan = SequencePlan(name="Flats", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        targets=[Target(name="Flats", ra_hours=0, dec_deg=0,
                                        calibration=True, autofocus_first=False,
                                        steps=[step])])
    await _run_to_the_end(eng, plan)
    return eng, strand, solved, captures


async def test_a_flat_set_keeps_its_metering_across_a_heal(
        sim_hub, resume_on, monkeypatch, tmp_path):
    """The exposure a flat set converged on is a local of its step, and a retake
    goes round the frame loop without touching it: no re-meter after the heal,
    and every saved flat, the refused attempt and the retake included, is shot
    at the solved exposure and not at the 0.5 s seed. (With a panel lit no
    re-meter is ever due, so the metering state under test is the solved
    exposure alone.)"""
    control_eng, _none, control_solved, _caps = await _flat_run(
        sim_hub, strand_calls=(), monkeypatch=monkeypatch)
    assert control_eng.state.get("state") == "complete", control_eng.state
    assert len(control_solved) == 1
    assert control_solved[0][1] is True, "premise: the control converged"
    assert control_solved[0][0] != 0.5, "premise: the solve moved off the seed"

    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "healed")
    hub2 = Hub()
    await hub2.connect_sim()
    try:
        eng, strand, solved, captures = await _flat_run(
            hub2, strand_calls=(2,), monkeypatch=monkeypatch)
    finally:
        await hub2.disconnect_all()

    assert strand.refused == 1
    assert eng.state.get("state") == "complete", eng.state
    assert eng._frames_done == 3
    assert len(solved) == len(control_solved), "the heal forced a re-meter"
    exposure = solved[0][0]
    assert exposure != 0.5
    saved = [c for c in captures if c[1] and c[2] == "Flat"]
    assert len(saved) == 4, saved
    assert [c[0] for c in saved] == [exposure] * 4, (
        f"a flat after the heal was not shot at the solved {exposure}: {saved}")


# ------------------------------------------------------------------ day darks


async def test_an_unhealable_drop_in_a_day_dark_ends_the_run_as_one_between_day_darks_does(
        sim_hub, resume_on, monkeypatch):
    """Day darks through a real run, with the scheduler stubbed so that no light
    is shot and the night ends at once. The camera drops in the exposure of the
    second day dark and cannot be reopened.

    THIS RECORDS THE ENDING AS IT IS TODAY. The heal runs wherever
    `_run_calibration` runs, so the gate's SafetyAbort leaves `_day_darks`
    (which re-raises it) instead of the old "day darks stopped" and the warm
    ramp: the run ends `aborted` / `unsafe`, the same end a drop between two
    day darks already has, and the abort's own wind-down (`on_unsafe` defaults
    to "pause") asks for no warm ramp although the plan said
    `warm_cooler_when_done`. Issue 1440 reports that a SafetyAbort out of the
    day darks re-ends a night whose first wind-down had finished, and issue
    1441 that the published state is left at running after day darks; whoever
    corrects them changes this test with it."""
    cam = sim_hub.devices["camera"]
    _Strand(cam, fail_calls=frozenset({2}), sticky=True)
    _cannot_reconnect(cam)
    light = Target(name="M31", ra_hours=0.7, dec_deg=41.0, center=False,
                   autofocus_first=False,
                   steps=[ExposureStep(filter="L", exposure_s=0.05, gain=100,
                                       offset=30, count=2)])
    plan = SequencePlan(name="Day darks", guide=False, dither_every=0,
                        targets=[light], day_darks=3, park_when_done=True,
                        warm_cooler_when_done=True)
    eng = SequenceEngine(sim_hub)

    async def run_scheduled(_plan):
        return None

    monkeypatch.setattr(eng, "_run_scheduled", run_scheduled)
    warm_calls: list[bool] = []
    real_warm = eng._wind_down_warm

    async def warm(w):
        warm_calls.append(w)
        return await real_warm(w)

    monkeypatch.setattr(eng, "_wind_down_warm", warm)

    eng.start(plan)
    await asyncio.wait_for(eng._task, 30)

    assert eng._calibration_frames_done == 1, "premise: one day dark was banked"
    assert eng.state.get("state") == "aborted", eng.state
    assert eng.state.get("end_reason") == "unsafe"
    assert warm_calls == [False], (
        f"the wind-down asked for the warm ramp as {warm_calls}")
