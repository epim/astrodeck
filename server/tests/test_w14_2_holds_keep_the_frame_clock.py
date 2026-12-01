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
No test waits on a real long sleep: the hold lasts about 1.5 s.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target

pytestmark = pytest.mark.asyncio

HOLD_S = 1.5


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
    """Floor 0.5 s and factor 0.01: a 1.5 s hold is longer than the silent
    bound, as a 20 minute hold is longer than the production one."""
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FLOOR_S", 0.5)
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

        async def gate():
            # The watchdog's own measure, read without tripping it.
            self.idle_at_gate.append(time.time() - eng._last_frame_at)
            self.bound_at_gate.append(_silent_bound(eng))
            return await real_gate()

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


async def test_a_cloud_hold_longer_than_the_silent_bound_reconnects_nothing(
        sim_hub, resume_on, monkeypatch):
    """A real cloud hold, about 1.5 s against a 0.5 s silent bound, opened at a
    frame boundary the way the safety gate opens one. When it releases, the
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
    assert watch.reconnects == [], (
        f"a healthy camera was reconnected after a cloud hold: {watch.reconnects}")
    assert max(watch.idle_at_gate) < seen["held_s"], (
        f"the frame clock still carried the hold: {watch.idle_at_gate}")


async def test_control_a_stall_with_no_hold_trips_the_same_rule(
        sim_hub, resume_on, monkeypatch):
    """Positive control: the same shrunk constants and a 1 s stall at the
    boundary just before the gate, with no hold, do reconnect the camera, and
    the clock the watchdog reads is old at the gate."""
    _shrink_the_silent_rule(monkeypatch)
    eng = SequenceEngine(sim_hub)
    watch = _Watch(eng, sim_hub, monkeypatch)
    stalled = {"done": False, "s": None}
    real_tick = eng._frame_alerts_tick

    async def stall_once():
        if eng._frames_done >= 2 and not stalled["done"]:
            stalled["done"] = True
            t0 = time.time()
            await asyncio.sleep(1.0)
            stalled["s"] = time.time() - t0     # asyncio.sleep can return early
        return await real_tick()

    monkeypatch.setattr(eng, "_frame_alerts_tick", stall_once)
    eng.start(_light_plan(6))
    assert await _wait(lambda: eng.state.get("state") in _ENDED)

    assert stalled["done"]
    assert watch.reconnects == ["camera"]
    # The gate saw at least the stall as measured, and more than the bound the
    # silent rule applies, evaluated as production evaluates it.
    gate_idle, gate_bound = max(zip(watch.idle_at_gate, watch.bound_at_gate))
    assert gate_idle >= stalled["s"]
    assert gate_idle > gate_bound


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
    assert watch.reconnects == [], (
        f"a healthy camera was reconnected after a hold: {watch.reconnects}")
    assert max(watch.idle_at_gate) < seen["held_s"], (
        f"the frame clock still carried the hold: {watch.idle_at_gate}")


def _safety_pause_of(eng, monkeypatch):
    """A real `_park_hold_pause` that reads unsafe for HOLD_S, then safe. The
    monitor is stood in only for the span of the pause, so the run's own gate
    never sees the stand-in."""
    monkeypatch.setattr(engine_mod, "SAFETY_PAUSE_POLL_S", 0.05)
    async def enter():
        target = eng.plan.targets[0]
        started = time.time()

        async def read():
            return SimpleNamespace(is_safe=(time.time() - started) >= HOLD_S,
                                   stale=False, reason="rain", source="test")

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
    assert watch.reconnects == [], (
        f"a healthy camera was reconnected after a safety pause: {watch.reconnects}")
    assert max(watch.idle_at_gate) < seen["held_s"], (
        f"the frame clock still carried the pause: {watch.idle_at_gate}")
