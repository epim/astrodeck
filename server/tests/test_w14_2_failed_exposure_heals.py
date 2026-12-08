# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A camera that fails IN the exposure is healed and the frame retaken (#16).

The reconnect gate runs at the top of a frame boundary. A camera that fell off
between frames is healed there. A camera that fell off IN the exposure, which
is how a real strand shows (2026-09-12: ASIStartExposure answering
VIDEO_MODE_ACTIVE), raises out of the frame loop before the next boundary is
reached, so the run ends `error` with `reconnect_resume` on and the gate never
runs. The owner's ruling D-6 (plan 2): "the fix reconnects the camera when a
capture fails that way".

What these pin, each as a number or a state and not a sentence:

* a failed exposure with the camera now reading NOT connected is healed through
  the real gate and the same frame is taken again, once;
* a refusal with the camera still reading connected is not a drop and is not
  retried; a second failure of the same frame ends the run with its own words;
  `reconnect_resume` off changes nothing;
* the retaken frame is ONE frame in every count (frames done, ledger rows,
  saved files, exposures opened);
* every gate looks again before the retake: a stop that became true while the
  camera was reconnecting is honoured and no frame is taken.

It engages for the backends whose `connected` is a measurement (the native
cameras, the Alpaca transport). NINA, ASIAIR and the Alpaca imageready timeout
leave `connected` true and so stay as they were (#1385).

No test here waits on a real long sleep: exposures are 0.05 s and the reconnect
back-off is patched to 10 ms.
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


def _light_plan(count: int = FRAMES) -> SequencePlan:
    t = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=count)])
    return SequencePlan(name="strand", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[t])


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
            # A reconnect that puts a NEW device object in the role: the old
            # one is left reading dropped, the new one reads connected.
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


def _silent_bound(eng) -> float:
    """The silent-camera bound exactly as `_camera_is_silent` evaluates it, with
    whatever constants are in force when this is called."""
    expected = max(0.0, float(eng._cur_exposure_s)) + float(eng._overhead_ema)
    return max(engine_mod._CAMERA_SILENT_FLOOR_S,
               engine_mod._CAMERA_SILENT_FACTOR * expected)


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


def _files(hub) -> list:
    return sorted(hub_module.CAPTURE_DIR.rglob("*.fit*"))


async def test_a_failed_exposure_is_healed_and_the_frame_retaken(
        sim_hub, resume_on, monkeypatch):
    """The stage 1 red test, promoted. `reconnect_resume` is on, the camera
    measured itself dropped on the exposure that failed: the gate reopens it
    and the frame is taken again, so the run finishes all six."""
    strand = _Strand(sim_hub.devices["camera"])
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _light_plan())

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

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "error"
    assert REFUSAL in str(eng.state.get("detail"))
    assert strand.refused == 1
    assert strand.taken == 2, "no frame was retaken"
    assert reconnects.roles == []
    assert eng._frames_done == 2


async def test_the_retake_happens_once_a_second_failure_ends_the_run(
        sim_hub, resume_on, monkeypatch):
    """The same frame fails twice (the reopen did not clear the strand): the
    retake is the only one, and the SECOND error ends the run. Bounded: a loop
    that retook forever would never end, and `_run_to_the_end` aborts it after 20 s
    with the refusal count far above two."""
    strand = _Strand(sim_hub.devices["camera"], refusals=50, sticky=True)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _light_plan())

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

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "error"
    assert REFUSAL in str(eng.state.get("detail"))
    assert strand.refused == 1
    assert reconnects.roles == []
    assert sim_hub.devices["camera"].connected is False
    assert eng._frames_done == 2
    # The setting is what keeps the handler out, not the gate's own early
    # return: a line that says a reconnect is under way, with none made, is a
    # defect, and so is a frame clock restarted by a failure nobody healed.
    assert _lines_since(t0, "taking the frame again") == []
    assert _lines_since(t0, "reconnecting") == []
    assert eng._last_frame_at < strand.failed_at, (
        "the failure restarted the frame clock")


def _counts(eng, session, hub) -> dict:
    return {
        "frames_done": eng._frames_done,
        "done_per_step": sorted(eng._done.values()),
        "exposures_opened": eng._exposures_taken,
        "ledger_rows": len(session.frames),
        "ledger_accepted_per_step": sorted(session.accepted_by_step().values()),
        "saved_files": len(_files(hub)),
        # WP 14.1's count of light frames that completed: the failed attempt
        # is not one (the retake goes round the loop before it is appended).
        "light_starts": len(eng._light_starts),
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


async def test_one_healed_frame_is_one_frame_in_every_count(
        sim_hub, resume_on, monkeypatch, tmp_path):
    """Frames done, the ledger rows, the saved files, the exposures the loop
    opened and the completed light frames after a healed frame equal those of a
    run that had no failure; and the healed frame, whose wall time holds the
    reconnect, is the one frame left out of the overhead average."""
    strand = _Strand(sim_hub.devices["camera"])
    eng = SequenceEngine(sim_hub)
    healed_flags = _watch_event_flags(eng)
    session = await _run_to_the_end(eng, _light_plan())
    assert eng.state.get("state") == "complete", eng.state
    healed = _counts(eng, session, sim_hub)

    # The control run: a fresh hub and capture directory, nothing injected.
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "control")
    hub2 = Hub()
    await hub2.connect_sim()
    try:
        control_eng = SequenceEngine(hub2)
        control_flags = _watch_event_flags(control_eng)
        control_session = await _run_to_the_end(control_eng, _light_plan())
        assert control_eng.state.get("state") == "complete"
        control = _counts(control_eng, control_session, hub2)
    finally:
        await hub2.disconnect_all()

    assert control["frames_done"] == FRAMES
    assert control["ledger_rows"] == FRAMES
    assert control["saved_files"] == FRAMES
    assert control["light_starts"] == FRAMES
    assert healed == control
    assert strand.taken == FRAMES, "six frames came back, the refused one is not among them"
    # The first frame of any run carries the setup's own event; the control
    # says which frames those are, and the healed run differs by the retaken
    # frame (the third) and by nothing else.
    assert control_flags[2] is False
    assert healed_flags == control_flags[:2] + [True] + control_flags[3:], (
        "exactly the retaken frame is marked as an event")


async def test_two_different_frames_each_failing_once_are_each_healed(
        sim_hub, resume_on, monkeypatch):
    """Once per FRAME, not once per run: the 3rd and the 5th exposure asked of
    the camera fail (frames 3 and 4 on their first try), each is healed, and
    the run completes with its six frames."""
    strand = _Strand(sim_hub.devices["camera"], fail_calls=frozenset({3, 5}))
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert eng._frames_done == FRAMES
    assert strand.refused == 2
    assert reconnects.roles == ["camera", "camera"]


async def test_a_failure_in_each_of_two_targets_is_healed_in_each(
        sim_hub, resume_on, monkeypatch):
    """The once-per-frame state is a visit's own, so it cannot leak across
    targets: the 2nd and the 4th exposure fail, the first in target A and the
    second in target B, and both are healed."""
    strand = _Strand(sim_hub.devices["camera"], fail_calls=frozenset({2, 4}))
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)
    plan = _light_plan(2)
    plan.targets.append(Target(
        name="B", ra_hours=5.6, dec_deg=-5.4, center=False,
        autofocus_first=False,
        steps=[ExposureStep(filter="L", exposure_s=0.05, count=2)]))

    await _run_to_the_end(eng, plan)

    assert eng.state.get("state") == "complete", eng.state
    assert eng._frames_done == 4
    assert strand.refused == 2
    assert reconnects.roles == ["camera", "camera"]


async def test_a_reconnect_that_replaces_the_device_object_still_heals(
        sim_hub, resume_on, monkeypatch):
    """A reconnect may put a NEW device object in the hub's camera role, with
    the old one left reading dropped. The verdict on the heal reads the hub's
    camera again after the gate; reading the object held from before it would
    call a healed camera dropped and end the run on the original error."""
    _Strand(sim_hub.devices["camera"])
    reconnects = _Reconnects(sim_hub, monkeypatch, replace=True)
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert eng._frames_done == FRAMES
    assert reconnects.roles == ["camera"]
    assert sim_hub.devices["camera"].connected is True


def _cannot_reconnect(cam) -> None:
    """A camera that, once dropped, does not come back."""

    async def connect():
        raise DeviceError("USB device not found")

    cam.connect = connect


async def _end_of(hub, plan, *, drop_between_frames: bool, monkeypatch) -> tuple:
    """(state, end_reason, frames, parked) of a run on `hub` whose camera drops after
    frame two and cannot be reopened: measured by the exposure itself, or by an
    idle poll at the frame boundary."""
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


async def test_an_unhealable_drop_in_the_exposure_ends_as_one_between_frames_does(
        sim_hub, resume_on, monkeypatch, tmp_path):
    """When the gate cannot heal the camera, its own SafetyAbort ends the run:
    the same state and end_reason as a drop measured between frames, the
    abort's wind-down (which parks) and not the error arm (which only stops).
    Before this the in-exposure case ended `error`. The warning line carries
    the original failure's own words."""
    t0 = time.time()
    in_exposure = await _end_of(sim_hub, _light_plan(), drop_between_frames=False,
                                monkeypatch=monkeypatch)
    said = _lines_since(t0, "taking the frame again")

    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "between")
    hub2 = Hub()
    await hub2.connect_sim()
    try:
        between = await _end_of(hub2, _light_plan(), drop_between_frames=True,
                                monkeypatch=monkeypatch)
    finally:
        await hub2.disconnect_all()

    assert between[0] != "error", between
    assert in_exposure == between, (in_exposure, between)
    assert in_exposure[3] is True and between[3] is True, (
        "the abort's wind-down parks the mount, in both")
    assert len(said) == 1, said
    assert REFUSAL in said[0]


async def test_a_stop_that_became_true_while_reconnecting_is_honoured(
        sim_hub, resume_on, monkeypatch):
    """No gate is skipped because time passed. A reconnect takes as long as the
    camera takes to reopen, so by the time it is done the target's window can
    have closed. The gate driven here is the frozen stop boundary
    (`_enforce_stop_boundary`): it turns true DURING the reconnect, and no
    frame may be taken after it."""
    cam = sim_hub.devices["camera"]
    strand = _Strand(cam)
    eng = SequenceEngine(sim_hub)

    def close_the_window():
        target = eng.plan.targets[0]
        eng._frozen[id(target)] = (0.0, time.time() - 1.0)

    reconnects = _Reconnects(sim_hub, monkeypatch, after=close_the_window)

    await _run_to_the_end(eng, _light_plan())

    assert reconnects.roles == ["camera"], "the failed exposure must be healed first"
    assert strand.taken == 2, (
        "a frame was taken after the window closed during the reconnect")
    assert eng._frames_done == 2
    assert eng.state.get("state") != "error", eng.state


async def test_the_reconnect_does_not_make_the_healed_camera_look_silent(
        sim_hub, resume_on, monkeypatch):
    """A reconnect takes time nobody asked the camera for a frame. With the
    silent rule's floor 30 s and a reopen that takes 60 virtual seconds, the
    gate that the retake goes round to must find the frame clock restarted, or
    it reopens the camera it has just healed."""
    import types
    real_time = time.time

    class _Clock(types.ModuleType):
        """engine_mod.time for this test: the real clock plus a skew."""
        skew = 0.0

        def __init__(self):
            super().__init__("time")

        def time(self) -> float:
            return real_time() + self.skew

        def __getattr__(self, name):
            return getattr(time, name)

    clock = _Clock()
    monkeypatch.setattr(engine_mod, "time", clock)
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FLOOR_S", 30.0)
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FACTOR", 0.01)
    _Strand(sim_hub.devices["camera"])
    reconnects = _Reconnects(sim_hub, monkeypatch)
    real_connect = sim_hub.devices["camera"].connect

    took = {}

    async def slow_connect():
        t0 = clock.time()
        clock.skew += 60.0          # the reopen "takes" a virtual minute; nothing real is waited
        await real_connect()
        took["s"] = clock.time() - t0

    sim_hub.devices["camera"].connect = slow_connect
    eng = SequenceEngine(sim_hub)

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert took["s"] > _silent_bound(eng), (
        "premise: the reopen took longer than the silent bound, as measured")
    assert reconnects.roles == ["camera"], (
        f"the healed camera was reopened again: {reconnects.roles}")


async def test_a_safety_abort_out_of_the_exposure_is_never_healed(
        sim_hub, resume_on, monkeypatch, tmp_path):
    """`SafetyAbort` is a `DeviceError`, so a handler that took every
    DeviceError would swallow the engine's own stop and take the frame again.
    The capture raises SafetyAbort while the camera reads dropped and the
    setting is on: the run ends exactly as the same abort ends it with the
    setting off (state, end reason, detail, whether the mount was parked),
    nothing is reconnected, the exposure is not opened a second time and no
    line says it is being retaken."""
    async def outcome(hub):
        strand = _Strand(hub.devices["camera"], error=SafetyAbort)
        reconnects = _Reconnects(hub, monkeypatch)
        eng = SequenceEngine(hub)
        t0 = time.time()
        await _run_to_the_end(eng, _light_plan())
        ended = (eng.state.get("state"), eng.state.get("end_reason"),
                 eng.state.get("detail"), eng._frames_done,
                 await hub.devices["telescope"].is_parked())
        return strand, reconnects, t0, ended

    strand, reconnects, t0, ended = await outcome(sim_hub)

    # The reference: the same abort with the setting off, on a fresh hub.
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "off")
    monkeypatch.setattr(config_mod.config_store.cfg().escalation,
                        "reconnect_resume", False)
    hub2 = Hub()
    await hub2.connect_sim()
    try:
        _s, _r, _t, reference = await outcome(hub2)
    finally:
        await hub2.disconnect_all()

    assert ended[:2] == ("aborted", "unsafe"), ended
    assert REFUSAL in str(ended[2])
    assert ended[4] is True, "the abort's wind-down parks the mount"
    assert reference[4] is True, "the reference abort parks the mount"
    assert ended == reference, (ended, reference)
    assert reconnects.roles == []
    assert strand.calls == 3 and strand.refused == 1, (
        "the exposure was opened a second time")
    assert _lines_since(t0, "taking the frame again") == []


async def test_a_gate_that_returns_without_the_camera_back_retakes_nothing(
        sim_hub, resume_on, monkeypatch):
    """The handler's contract does not rest on the gate's. The reconnect gate
    either reconnects a dropped camera or raises (its attempts loop ends in a
    SafetyAbort), and returns with it dropped only when the role has no device
    at all, which the handler has already ruled out; but a gate that did
    return that way must not send the frame round again. The camera is
    stranded, the setting is on, the gate does nothing: the frame is not taken
    again, the original error ends the run with its own words, and nothing is
    said to be healed."""
    strand = _Strand(sim_hub.devices["camera"])
    eng = SequenceEngine(sim_hub)
    t0 = time.time()

    async def gate_that_does_nothing():
        return None

    monkeypatch.setattr(eng, "_reconnect_gate", gate_that_does_nothing)

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "error", eng.state
    assert REFUSAL in str(eng.state.get("detail"))
    assert strand.refused == 1
    assert strand.calls == 3, "the frame was taken again"
    assert eng._frames_done == 2
    assert _lines_since(t0, "is back after") == []


async def test_a_failed_exposure_is_not_left_in_flight_through_the_retake(
        sim_hub, resume_on, monkeypatch):
    """`_begin_frame` marks the exposure in flight (`_frame_started_at`, which
    the published state serves as `frame_started_at_ms` for the sub-frame bar
    and the ETA). The attempt that failed is not in flight, and the retake goes
    round the whole gate stack (a flip, a guiding recovery, a refocus can take
    minutes) before its own `_begin_frame`: `_end_discarded_frame` is what
    takes the marker off in between. Read at the boundary the retake goes round
    to."""
    strand = _Strand(sim_hub.devices["camera"])
    eng = SequenceEngine(sim_hub)
    seen = []
    real_tick = eng._frame_alerts_tick

    async def tick():
        if strand.refused:
            seen.append(eng._frame_started_at)
        return await real_tick()

    monkeypatch.setattr(eng, "_frame_alerts_tick", tick)

    await _run_to_the_end(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert seen and seen[0] == 0.0, (
        f"the failed attempt was still marked in flight: {seen[:2]}")
