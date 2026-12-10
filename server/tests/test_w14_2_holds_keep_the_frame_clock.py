# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A hold that ends does not leave a stale frame clock behind (#1383).

`test_w14_2_pause_keeps_the_frame_clock.py` covers the operator pause, whose
exit is `resume()`. The engine's own holds do not go through `resume()`: a cloud
hold (`_hold_for_clear`) sets state `holding` and releases itself, and a safety
pause (`_park_hold_pause`) sets state `paused (unsafe)` and releases itself. Both
return into the frame loop whose next gate is the reconnect gate, with
`_progress_expected` still true, so a stale frame clock would let the silent
rule reopen a healthy camera and the no-progress watchdog trip the moment the
hold ended.

These drive the REAL hold, longer than the silent bound (the production
formula's constants pinned down by monkeypatch, as in the pause test), inside a
real run, and ask what the gate and the watchdog's measure find when it ends.
No test waits on a real long sleep: a hold lasts 60 virtual seconds, made by
advancing the clock the engine reads (#1422).
"""
from __future__ import annotations

import asyncio
import time
import types
from types import SimpleNamespace

import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target

pytestmark = pytest.mark.asyncio

_REAL_TIME = time.time

#: Virtual seconds. A hold or a stall is made by advancing the engine's clock by
#: this much, not by waiting, so it outlasts the silent bound (floor 30 s below)
#: whatever the machine does with the real milliseconds around it (#1422).
HOLD_S = 60.0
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


@pytest.fixture(autouse=True)
def frame_clock(monkeypatch):
    _CLOCK.skew = 0.0
    monkeypatch.setattr(engine_mod, "time", _CLOCK)
    return _CLOCK


def _gate_report(watch) -> str:
    """What each reconnect gate found, so a red run says which gate tripped and
    by how much (#1422)."""
    return (f"reconnects={watch.reconnects} "
            f"idle_at_gate={[round(x, 3) for x in watch.idle_at_gate]} "
            f"bound_at_gate={[round(x, 3) for x in watch.bound_at_gate]}")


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
    return SequencePlan(name="hold", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        cloud_hold_darks=0, targets=[t])


async def _wait(pred, timeout=30.0):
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


def _shrink_the_silent_rule(monkeypatch) -> None:
    """Floor 30 s and factor 0.01. A 60 s hold or stall, made by advancing
    `_CLOCK`, is longer than the bound; no real step of the plan comes near it (a
    quiet machine: 6 to 18 ms per boundary, and 0.4 s before a dark set's first
    gate, the sim wheel's unpaced move). The bound was 0.5 s of REAL time and a
    0.5 s hiccup on a loaded runner tripped it a second time (#1422)."""
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FLOOR_S", 30.0)
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FACTOR", 0.01)


class _Watch:
    """What the reconnect gate and the watchdog's measure find, at each gate."""

    def __init__(self, eng, hub, monkeypatch):
        self.reconnects: list[str] = []
        self.idle_at_gate: list[float] = []
        self.bound_at_gate: list[float] = []
        real_role = hub.reconnect_role
        real_gate = eng._reconnect_gate

        async def role(name):
            self.reconnects.append(name)
            return await real_role(name)

        async def gate(**kw):
            # The watchdog's own measure, read without tripping it. The hold's
            # own pass asks the gate with ``check_silence=False`` (#1430).
            self.idle_at_gate.append(_CLOCK.time() - eng._last_frame_at)
            self.bound_at_gate.append(_silent_bound(eng))
            return await real_gate(**kw)

        monkeypatch.setattr(hub, "reconnect_role", role)
        monkeypatch.setattr(eng, "_reconnect_gate", gate)


def _hold_at_the_third_boundary(eng, enter, monkeypatch) -> dict:
    """Open the real hold `enter()` from the third frame boundary's safety gate,
    exactly where the gate itself opens one, and say how long it lasted."""
    seen = {"calls": 0, "held_s": None}
    real_gate = eng._safety_gate

    async def gate(**kw):
        seen["calls"] += 1
        if seen["calls"] == 3 and seen["held_s"] is None:
            started = _CLOCK.time()
            await enter()
            seen["held_s"] = _CLOCK.time() - started
        return await real_gate(**kw)

    monkeypatch.setattr(eng, "_safety_gate", gate)
    return seen


async def _cloud_hold_of(eng, monkeypatch):
    """A real `_hold_for_clear` whose first look sees cloud and moves the clock
    HOLD_S on, and whose next look sees clear."""
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.05)
    looks = {"n": 0}

    async def probe(target):
        looks["n"] += 1
        if looks["n"] == 1:
            _CLOCK.advance(HOLD_S)
            return True                                   # True = cloudy
        return False

    monkeypatch.setattr(eng, "_cloud_probe", probe)
    return lambda: eng._hold_for_clear("clouds", eng.plan.targets[0])


async def test_a_cloud_hold_longer_than_the_silent_bound_reconnects_nothing(
        sim_hub, resume_on, monkeypatch):
    """A real cloud hold, 60 virtual seconds against a 30 s silent bound, opened
    at a frame boundary the way the safety gate opens one. When it releases, the
    gate must leave the healthy camera alone and the watchdog's measure must
    not carry the hold."""
    _shrink_the_silent_rule(monkeypatch)
    eng = SequenceEngine(sim_hub)
    watch = _Watch(eng, sim_hub, monkeypatch)
    seen = _hold_at_the_third_boundary(
        eng, await _cloud_hold_of(eng, monkeypatch), monkeypatch)

    eng.start(_light_plan(6))
    assert await _wait(lambda: eng.state.get("state") in _ENDED)

    assert eng.state.get("state") == "complete", eng.state
    assert seen["held_s"] is not None and seen["held_s"] >= HOLD_S, seen
    assert seen["held_s"] > _silent_bound(eng), (
        "premise: the hold, as measured, outlasted the silent bound")
    assert watch.reconnects == [], (
        f"a healthy camera was reconnected after a cloud hold: "
        f"{_gate_report(watch)}")
    assert max(watch.idle_at_gate) < seen["held_s"], (
        f"the frame clock still carried the hold: {_gate_report(watch)}")


async def test_control_a_stall_with_no_hold_trips_the_same_rule(
        sim_hub, resume_on, monkeypatch):
    """Positive control: the same shrunk constants and a 60 s stall (virtual) at
    the boundary just before the gate, with no hold, do reconnect the camera,
    and the clock the watchdog reads is old at the gate."""
    _shrink_the_silent_rule(monkeypatch)
    eng = SequenceEngine(sim_hub)
    watch = _Watch(eng, sim_hub, monkeypatch)
    stalled = {"done": False, "s": None}
    real_tick = eng._frame_alerts_tick

    async def stall_once():
        if eng._frames_done >= 2 and not stalled["done"]:
            stalled["done"] = True
            t0 = _CLOCK.time()
            _CLOCK.advance(STALL_S)
            stalled["s"] = _CLOCK.time() - t0
        return await real_tick()

    monkeypatch.setattr(eng, "_frame_alerts_tick", stall_once)
    eng.start(_light_plan(6))
    assert await _wait(lambda: eng.state.get("state") in _ENDED)

    assert stalled["done"]
    assert watch.reconnects == ["camera"], _gate_report(watch)
    # The gate saw at least the stall as measured, and more than the bound the
    # silent rule applies, evaluated as production evaluates it.
    gate_idle, gate_bound = max(zip(watch.idle_at_gate, watch.bound_at_gate))
    assert gate_idle >= stalled["s"], _gate_report(watch)
    assert gate_idle > gate_bound, _gate_report(watch)


async def test_a_boundary_slow_in_real_time_does_not_trip_the_rule_the_control_relies_on(
        sim_hub, resume_on, monkeypatch):
    """#1422: a real frame boundary that takes 0.6 s of REAL time (a starved
    runner, a slow fsync in the session save) must not reconnect a healthy
    camera. With the silent bound at 0.5 s of real time it did: the CI failure
    `['camera', 'camera'] == ['camera']`, here made deterministic."""
    _shrink_the_silent_rule(monkeypatch)
    eng = SequenceEngine(sim_hub)
    watch = _Watch(eng, sim_hub, monkeypatch)
    real_record = eng._record_session_frame
    calls = {"n": 0}

    def slow_record(*a, **k):
        calls["n"] += 1
        if calls["n"] == 4:
            time.sleep(0.6)
        return real_record(*a, **k)

    monkeypatch.setattr(eng, "_record_session_frame", slow_record)
    eng.start(_light_plan(6))
    assert await _wait(lambda: eng.state.get("state") in _ENDED)

    assert eng.state.get("state") == "complete", eng.state
    assert calls["n"] >= 4, "premise: the slow boundary was reached"
    assert max(watch.idle_at_gate) >= 0.5, (
        "premise: a gate saw the slow boundary; " + _gate_report(watch))
    assert watch.reconnects == [], _gate_report(watch)


def _dark_plan(count: int) -> SequencePlan:
    t = Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
               autofocus_first=False,
               steps=[ExposureStep(exposure_s=0.05, count=count,
                                   frame_type="Dark")])
    return SequencePlan(name="darkhold", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        cloud_hold_darks=0, targets=[t])


async def test_a_cloud_hold_in_a_calibration_set_reconnects_nothing(
        sim_hub, resume_on, monkeypatch):
    """The target a hold's release does NOT re-set-up: a calibration target has
    no mount to restore, so the release runs no `_setup_target` and nothing
    there stamps the frame clock. The same hold, opened from the dark set's own
    frame boundary, must still leave the camera alone."""
    _shrink_the_silent_rule(monkeypatch)
    eng = SequenceEngine(sim_hub)
    watch = _Watch(eng, sim_hub, monkeypatch)
    seen = _hold_at_the_third_boundary(
        eng, await _cloud_hold_of(eng, monkeypatch), monkeypatch)

    eng.start(_dark_plan(6))
    assert await _wait(lambda: eng.state.get("state") in _ENDED)

    assert eng.state.get("state") == "complete", eng.state
    assert seen["held_s"] is not None and seen["held_s"] >= HOLD_S, seen
    assert seen["held_s"] > _silent_bound(eng), (
        "premise: the hold, as measured, outlasted the silent bound")
    assert watch.reconnects == [], (
        f"a healthy camera was reconnected after a hold: {_gate_report(watch)}")
    assert max(watch.idle_at_gate) < seen["held_s"], (
        f"the frame clock still carried the hold: {_gate_report(watch)}")


def _safety_pause_of(eng, monkeypatch):
    """A real `_park_hold_pause` that reads unsafe for HOLD_S, then safe. The
    monitor is stood in only for the span of the pause, so the run's own gate
    never sees the stand-in."""
    monkeypatch.setattr(engine_mod, "SAFETY_PAUSE_POLL_S", 0.05)
    async def enter():
        target = eng.plan.targets[0]
        reads = {"n": 0}

        async def read():
            reads["n"] += 1
            if reads["n"] == 1:
                _CLOCK.advance(HOLD_S)
            return SimpleNamespace(is_safe=reads["n"] > 1, stale=False,
                                   reason="rain", source="test")

        eng._read_safety = read
        try:
            await eng._park_hold_pause("rain", target)
        finally:
            del eng._read_safety

    return enter


async def test_a_safety_pause_in_a_calibration_set_reconnects_nothing(
        sim_hub, resume_on, monkeypatch):
    """The engine's own safety pause (`paused (unsafe)`, not the operator's),
    released when the weather is safe again, on a calibration target, whose
    release re-sets-up nothing. The gate after it must leave the camera alone."""
    _shrink_the_silent_rule(monkeypatch)
    eng = SequenceEngine(sim_hub)
    watch = _Watch(eng, sim_hub, monkeypatch)
    seen = _hold_at_the_third_boundary(eng, _safety_pause_of(eng, monkeypatch),
                                       monkeypatch)

    eng.start(_dark_plan(6))
    assert await _wait(lambda: eng.state.get("state") in _ENDED)

    assert eng.state.get("state") == "complete", eng.state
    assert seen["held_s"] is not None and seen["held_s"] >= HOLD_S, seen
    assert seen["held_s"] > _silent_bound(eng), (
        "premise: the hold, as measured, outlasted the silent bound")
    assert watch.reconnects == [], (
        f"a healthy camera was reconnected after a safety pause: "
        f"{_gate_report(watch)}")
    assert max(watch.idle_at_gate) < seen["held_s"], (
        f"the frame clock still carried the pause: {_gate_report(watch)}")
