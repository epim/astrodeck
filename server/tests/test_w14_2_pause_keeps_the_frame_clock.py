# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A resume does not leave a stale frame clock behind (#1383).

`_last_frame_at` is the wall time of the last recorded frame. Two rules read it:
the silent-camera rule at the reconnect gate (`_camera_is_silent`, #16) and the
no-progress watchdog (`_watchdog_check`). `_checkpoint` blocks at the TOP of the
frame loop, before the gate, so after an operator pause the run is no longer
paused when the gate runs and the clock still holds the whole pause. Any pause
longer than the silent bound (3 frame times, 180 s floor) made the gate close
and reopen a camera that had never stopped answering, and a pause longer than
the watchdog's threshold tripped the watchdog the moment the run resumed.

`SequenceEngine.resume()` now stamps the clock, beside the paused-time
accounting. Each case below has its control: a real stall, with no pause, still
trips the same rule, so a green here means the pause path re-stamps the clock
and not that the harness cannot see the rule fire.

No test waits on a real long sleep: the silent rule's constants are patched down
(the sim's overhead EMA is about 10 s, so the production formula would need a
30 s pause), a pause or a stall is 60 virtual seconds made by advancing the
clock the engine reads, and the watchdog is asked directly with a pause moved
into the past.
"""
from __future__ import annotations

import asyncio
import time
import types

import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target

pytestmark = pytest.mark.asyncio

_REAL_TIME = time.time

#: Virtual seconds. A pause or a stall is made by advancing the engine's clock by
#: this much, not by waiting, so it outlasts the silent bound (floor 30 s below)
#: whatever the machine does with the real milliseconds around it (#1422).
PAUSE_S = 60.0
STALL_S = 60.0


class _SkewedClock(types.ModuleType):
    """What `engine_mod.time` is in these tests: the real clock plus a skew the
    test advances. Everything else (`monotonic`, `strftime`, ...) is the real
    `time` module's, so the engine's own sleeps and deadlines still run on real
    time and only the engine's reading of the wall clock moves."""

    def __init__(self):
        super().__init__("time")
        self.skew = 0.0

    def time(self) -> float:
        return _REAL_TIME() + self.skew

    def advance(self, seconds: float) -> None:
        self.skew += seconds

    def __getattr__(self, name):
        return getattr(time, name)


_CLOCK = _SkewedClock()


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


@pytest.fixture
def resume_on(temp_store, monkeypatch):
    esc = temp_store.cfg().escalation
    monkeypatch.setattr(esc, "reconnect_resume", True)
    monkeypatch.setattr(esc, "reconnect_retries", 2)
    monkeypatch.setattr(temp_store.cfg().safety, "solar_avoidance", False)
    return temp_store


def _light_plan(count: int) -> SequencePlan:
    t = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=count)])
    return SequencePlan(name="pause", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[t])


class _Reconnects:
    """Record every `hub.reconnect_role`, running the real one."""

    def __init__(self, hub, monkeypatch):
        self.roles: list[str] = []
        self._real = hub.reconnect_role
        monkeypatch.setattr(hub, "reconnect_role", self.reconnect_role)

    async def reconnect_role(self, role):
        self.roles.append(role)
        return await self._real(role)


async def _wait(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


_ENDED = ("complete", "error", "aborted", "stopped")


def _silent_bound(eng) -> float:
    """The silent-camera bound exactly as `_camera_is_silent` evaluates it, with
    whatever constants are in force when this is called."""
    expected = max(0.0, float(eng._cur_exposure_s)) + float(eng._overhead_ema)
    return max(engine_mod._CAMERA_SILENT_FLOOR_S,
               engine_mod._CAMERA_SILENT_FACTOR * expected)


@pytest.fixture
def frame_clock(monkeypatch):
    """Requested by name, not autouse: the two watchdog tests at the end of the
    file ask `time.time()` of the real clock and must not see the skew."""
    _CLOCK.skew = 0.0
    monkeypatch.setattr(engine_mod, "time", _CLOCK)
    return _CLOCK


def _shrink_the_silent_rule(monkeypatch) -> None:
    """Floor 30 s and factor 0.01. A 60 s pause or stall, made by advancing
    `_CLOCK`, is longer than the bound; no real step of the plan comes near it
    (a quiet machine: 6 to 18 ms per boundary). The bound was 0.5 s of REAL time
    and a 0.5 s hiccup on a loaded runner tripped it a second time (#1422)."""
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FLOOR_S", 30.0)
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FACTOR", 0.01)


def _notice_the_park(eng, monkeypatch) -> asyncio.Event:
    """Set when the run reaches `_checkpoint` with a pause standing, which is
    where it blocks. `pause()` publishes `paused` at once, so the published
    state says nothing about where the run is: a run still inside an exposure
    banks its frame AFTER a clock advance made right after `pause()`, and that
    frame's stamp hides the whole pause from the gate (the test would pass with
    the stamp in `resume()` deleted: measured)."""
    parked = asyncio.Event()
    real = eng._checkpoint

    async def checkpoint():
        if not eng._paused.is_set():
            parked.set()
        return await real()

    monkeypatch.setattr(eng, "_checkpoint", checkpoint)
    return parked


async def test_a_pause_longer_than_the_silent_bound_reconnects_nothing(
        sim_hub, resume_on, monkeypatch, frame_clock):
    """The stage 1 red test, promoted. An operator pause with the camera
    untouched, longer than the silent bound: the gate at the next boundary must
    leave a camera that never stopped answering alone. The pause is 60 virtual
    seconds, made once the run is blocked in `_checkpoint`."""
    _shrink_the_silent_rule(monkeypatch)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    cam = sim_hub.devices["camera"]
    eng = SequenceEngine(sim_hub)
    parked = _notice_the_park(eng, monkeypatch)
    eng.start(_light_plan(8))
    assert await _wait(lambda: eng._frames_done >= 2)

    eng.pause()
    await asyncio.wait_for(parked.wait(), 10)
    t0 = frame_clock.time()
    frame_clock.advance(PAUSE_S)
    paused_for = frame_clock.time() - t0
    assert cam.connected is True
    eng.resume()
    assert paused_for > _silent_bound(eng), (
        "premise: the pause, as measured, outlasted the silent bound")

    assert await _wait(lambda: eng.state.get("state") in _ENDED)
    assert eng.state.get("state") == "complete", eng.state
    assert reconnects.roles == [], (
        f"a healthy camera was reconnected after a pause: {reconnects.roles}")


async def test_control_a_stall_before_the_gate_does_trip_the_same_rule(
        sim_hub, resume_on, monkeypatch, frame_clock):
    """Positive control for the pause case: the same shrunk constants, with a
    60 s stall (virtual) injected at the boundary just before the gate and NO
    pause, do reconnect the (healthy) camera. The rule fires on a real stall; the
    pause case is green because the pause path re-stamps the clock."""
    _shrink_the_silent_rule(monkeypatch)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)
    stalled = {"done": False, "s": None}
    real_tick = eng._frame_alerts_tick

    async def stall_once():
        if eng._frames_done >= 2 and not stalled["done"]:
            stalled["done"] = True
            t0 = frame_clock.time()
            frame_clock.advance(STALL_S)
            stalled["s"] = frame_clock.time() - t0
        return await real_tick()

    monkeypatch.setattr(eng, "_frame_alerts_tick", stall_once)
    eng.start(_light_plan(6))

    assert await _wait(lambda: eng.state.get("state") in _ENDED)
    assert stalled["done"], "the stall was never injected"
    assert stalled["s"] > _silent_bound(eng), (
        "premise: the stall, as measured, outlasted the silent bound")
    assert reconnects.roles == ["camera"], (
        f"reconnects={reconnects.roles} stalled_s={stalled['s']:.1f} "
        f"bound_s={_silent_bound(eng):.1f}")


def _engine_running_with_a_frame_an_hour_ago(hub) -> SequenceEngine:
    """A bare engine at state `running` with frames expected, whose last frame
    was an hour ago and whose operator pause began then and ends now: the
    moment after a one-hour pause is resumed."""
    eng = SequenceEngine(hub)
    eng._set_state(state="running")
    eng._progress_expected = True
    eng._last_frame_at = time.time() - 3600.0
    eng.pause()
    eng._pause_started_at = time.time() - 3600.0
    return eng


async def test_the_watchdog_does_not_trip_the_moment_a_long_pause_ends(sim_hub):
    """The OTHER reader of the clock. `_watchdog_check` returns False while
    paused, so a one-hour pause is quiet; but the clock still held the hour, so
    the first check after the resume saw an hour of silence against a 10 minute
    threshold and tripped (`_watchdog_tripped`, which the run task turns into an
    abort or a pause by `safety.on_unsafe`). Before the stamp this outcome was
    True for any pause longer than the threshold; after it the watchdog
    measures from the resume."""
    threshold = 600.0
    eng = _engine_running_with_a_frame_an_hour_ago(sim_hub)
    assert eng._watchdog_check(threshold, False) is False, (
        "paused: the watchdog is quiet")

    eng.resume()

    assert eng._watchdog_check(threshold, False) is False
    assert eng._watchdog_tripped in (None, ""), eng._watchdog_tripped


async def test_control_the_watchdog_still_trips_on_a_real_stall_after_a_resume(
        sim_hub):
    """The stamp starts the watchdog's clock afresh at a resume; it does not
    switch the watchdog off. A stall of an hour AFTER the resume trips it."""
    threshold = 600.0
    eng = _engine_running_with_a_frame_an_hour_ago(sim_hub)
    eng.resume()
    assert eng._watchdog_check(threshold, False) is False

    eng._last_frame_at = time.time() - 3600.0     # a real hour with no frame

    assert eng._watchdog_check(threshold, False) is True
    assert eng._watchdog_tripped
