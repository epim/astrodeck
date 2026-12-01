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
30 s pause), and the watchdog is asked directly with a pause moved into the past.
"""
from __future__ import annotations

import asyncio
import time

import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target

pytestmark = pytest.mark.asyncio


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


def _shrink_the_silent_rule(monkeypatch) -> None:
    """The production floor is 180 s and the bound is 3 x (exposure + overhead).
    The sim's overhead EMA is about 10 s, so the formula alone would need a 30 s
    pause. Floor 0.5 s and factor 0.01 make a 1.5 s pause the same kind of
    pause (longer than the bound) in a test that runs in seconds."""
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FLOOR_S", 0.5)
    monkeypatch.setattr(engine_mod, "_CAMERA_SILENT_FACTOR", 0.01)


async def test_a_pause_longer_than_the_silent_bound_reconnects_nothing(
        sim_hub, resume_on, monkeypatch):
    """The stage 1 red test, promoted. An operator pause with the camera
    untouched, longer than the silent bound: the gate at the next boundary must
    leave a camera that never stopped answering alone."""
    _shrink_the_silent_rule(monkeypatch)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    cam = sim_hub.devices["camera"]
    eng = SequenceEngine(sim_hub)
    eng.start(_light_plan(8))
    assert await _wait(lambda: eng._frames_done >= 2)

    eng.pause()
    t0 = time.time()
    await asyncio.sleep(1.5)
    paused_for = time.time() - t0       # asyncio.sleep can return early
    assert cam.connected is True
    eng.resume()
    assert paused_for > _silent_bound(eng), (
        "premise: the pause, as measured, outlasted the silent bound")

    assert await _wait(lambda: eng.state.get("state") in _ENDED)
    assert eng.state.get("state") == "complete", eng.state
    assert reconnects.roles == [], (
        f"a healthy camera was reconnected after a pause: {reconnects.roles}")


async def test_control_a_stall_before_the_gate_does_trip_the_same_rule(
        sim_hub, resume_on, monkeypatch):
    """Positive control for the pause case: the same shrunk constants, with a
    1 s stall injected at the boundary just before the gate and NO pause, do
    reconnect the (healthy) camera. The rule fires on a real stall; the pause
    case is green because the pause path re-stamps the clock."""
    _shrink_the_silent_rule(monkeypatch)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)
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
    assert stalled["done"], "the stall was never injected"
    assert stalled["s"] > _silent_bound(eng), (
        "premise: the stall, as measured, outlasted the silent bound")
    assert reconnects.roles == ["camera"]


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
