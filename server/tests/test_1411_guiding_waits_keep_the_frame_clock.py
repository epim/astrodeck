# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A wait in which nobody asked the camera for a frame restarts the frame
clock (#1411).

`test_w14_2_holds_keep_the_frame_clock.py` covers the operator pause, the cloud
hold and the safety pause. Three more waits return to the frame loop with the
frame clock still holding the whole wait, while `_progress_expected` is true:

  1. the guiding holds, `_hold_for_guiding` and `_hold_for_unfit_guiding`,
     which are made of `_guide_retry_wait` (a 60 s gap, a 600 s retry spell,
     the unfit-guiding ticks);
  2. the `continue` after the post-dither and post-autofocus skip gate (#848,
     `L_SKIP`), which can follow minutes of work with no frame behind it;
  3. the `hold_for_clear` instruction on a calibration target (already
     stamped by the release of `_hold_for_clear`; the control below pins the
     instruction route).

With `reconnect_resume` on, a stale clock lets the silent-camera rule
(`_camera_is_silent`, the production bound `max(180 s, 3 x (exposure +
overhead))`) close and reopen a camera that never stopped answering.

Nothing here depends on a shrunk wall-clock bound or on an exact reconnect
count under real time (#1422). Case A runs on the clocked harness, so a 600 s
spell costs no wall time and the production constants apply unchanged. Cases B,
C and D set the clock 10,000 s stale and ask for an age under 5 s.
"""
from __future__ import annotations

import time

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import AppConfig
from astrodeck.devices.base import DeviceError
from astrodeck.guide.base import GuideStats
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.engine import GUIDE_RETRY_WAIT_S
from astrodeck.sequence.instructions import FiredAction
from astrodeck.sequence.models import ExposureStep, Target

from _group_harness import (  # noqa: F401
    Night, group_hub, group_store, single)

STALE_S = 10_000.0
FRESH_S = 5.0
ITERATION_CAP = 8
SELF_STOP = "native guider: dither settle failed (guiding stopped itself)"

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------------------ A

def _plan(count: int = 3) -> SequencePlan:
    return SequencePlan(
        name="n1411", guide=True, recover_guiding=True, max_guide_rms=5.0,
        dither_every=0, autofocus_every=0, meridian_flip=False,
        park_when_done=False, warm_cooler_when_done=False,
        targets=[single("Alpha", count=count)])


async def test_a_guiding_retry_spell_reconnects_nothing(
        group_hub, group_store, monkeypatch):
    """The guide start fails three times and the first attempt of the first
    spell succeeds, so the first frame follows a 600 s spell: longer than the
    production silent bound, with `reconnect_resume` on. The gate on the pass
    after the spell must leave the healthy camera alone."""
    esc = group_store.cfg().escalation
    monkeypatch.setattr(esc, "reconnect_resume", True)
    monkeypatch.setattr(esc, "reconnect_retries", 1)
    reconnects: list[str] = []

    async def reconnect_role(role):
        reconnects.append(role)
        return True

    monkeypatch.setattr(group_hub, "reconnect_role", reconnect_role)

    night = Night(group_hub, monkeypatch, guide=lambda who, n: n >= 4)
    try:
        night.done = await night.run(_plan(), wall_s=60.0)
    finally:
        await night.close()

    assert night.done
    spells = [m for _t, _lvl, m in night.lines if "is retried in 10 min" in m]
    assert len(spells) == 1, "premise: the spell was taken once"
    first_shot = night.captures[0]["t"]
    assert first_shot - night.t0 >= GUIDE_RETRY_WAIT_S, (
        "premise: the first frame followed the whole spell's wait")
    assert len(night.captures) == 3, night.shots()
    assert reconnects == [], (
        f"a healthy camera was reconnected after a guiding spell: {reconnects}")


# ------------------------------------------------------------------- B, C, D

@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    monkeypatch.setenv("ASTRODECK_SIM_LEGACY_GUIDER", "1")
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


class _Capped(Exception):
    pass


def _target() -> Target:
    return Target(name="NGC 7331", ra_hours=1.0, dec_deg=40.0, center=False,
                  autofocus_first=False,
                  steps=[ExposureStep(filter="L", exposure_s=0.01, count=1)])


def _rig(sim_hub, monkeypatch, *, recover=True, stops_on_dither=(1,),
         max_guide_rms=None):
    """An engine on the sim hub whose guider stops itself during the dithers
    numbered in ``stops_on_dither`` (1-based; "all" for every one)."""
    events: list[str] = []
    state = {"active": True, "dithers": 0, "iter": 0}
    g = sim_hub.guider

    async def is_active():
        return state["active"]

    async def start_guiding():
        events.append("start")
        state["active"] = True

    async def stop_guiding():
        state["active"] = False

    async def dither(pixels=3.0, settle=None):
        if not state["active"]:
            raise DeviceError("native guider: cannot dither when not guiding")
        state["dithers"] += 1
        events.append("dither")
        if stops_on_dither == "all" or state["dithers"] in stops_on_dither:
            state["active"] = False
            raise DeviceError(SELF_STOP)

    monkeypatch.setattr(g, "is_active", is_active)
    monkeypatch.setattr(g, "start_guiding", start_guiding)
    monkeypatch.setattr(g, "stop_guiding", stop_guiding)
    monkeypatch.setattr(g, "dither", dither)

    def stats():
        now = time.time()
        return GuideStats(
            guiding=state["active"], phase="guiding" if state["active"] else "idle",
            is_arcsec=True,
            recent=[{"t": now - k, "ra": 0.1, "dec": 0.0} for k in range(4)])

    monkeypatch.setattr(g, "stats", stats)

    e = SequenceEngine(sim_hub)
    e.plan = SequencePlan(guide=True, recover_guiding=recover, dither_every=1,
                          max_guide_rms=max_guide_rms)
    cfg = AppConfig()
    cfg.guide.dither_settle_fail_limit = 0     # the walking-field hold off
    e._cfg = cfg
    e._done = {}
    e._frames_done = 0
    e._frames_since_dither = 1                 # a dither is due on frame 1

    async def _noop(*a, **k):
        return None

    for name in ("_safety_gate", "_enforce_altitude_floor",
                 "_maybe_meridian_flip", "_enforce_flip_owed"):
        monkeypatch.setattr(e, name, _noop)
    monkeypatch.setattr(e, "_enforce_stop_boundary", lambda target: None)

    real_checkpoint = e._checkpoint

    async def checkpoint():
        state["iter"] += 1
        events.append(f"iter{state['iter']}")
        if state["iter"] > ITERATION_CAP:
            raise _Capped("the frame loop never reached the shutter")
        await real_checkpoint()
    monkeypatch.setattr(e, "_checkpoint", checkpoint)

    real_begin = e._begin_frame

    def begin(ti, si, exposure_s):
        events.append("capture")
        return real_begin(ti, si, exposure_s)
    monkeypatch.setattr(e, "_begin_frame", begin)
    return e, events, state


def _stale(e: SequenceEngine) -> None:
    """A frame clock that a real stall has left 10,000 s old, with frames
    expected: the silent rule fires on it."""
    e._progress_expected = True
    e._last_frame_at = time.time() - STALE_S
    assert e._camera_is_silent() is True, (
        "premise: a real stall trips the rule")
    e._last_frame_at = time.time() - STALE_S      # the premise re-stamped it


def _the_waits_cost_no_time(e: SequenceEngine, monkeypatch) -> None:
    """Stub what the guiding waits call, so a case drives only the wait."""
    async def _noop(*a, **k):
        return None

    async def ticks(target, span):
        await engine_mod.asyncio.sleep(min(span, 0.01))

    for name in ("_checkpoint", "_safety_gate", "_frame_alerts_tick"):
        monkeypatch.setattr(e, name, _noop)
    monkeypatch.setattr(e, "_enforce_stop_boundary", lambda target: None)
    monkeypatch.setattr(e, "_hold_watch_ticks", ticks)


async def _bare_wait(e, t):
    await e._guide_retry_wait(t, 0.05)


async def _hold_for_guiding(e, t):
    e._guiding_recoveries = 0
    await e._hold_for_guiding(t)


async def _hold_for_unfit_guiding(e, t):
    answers = iter([True, True, False])
    e._guide_unfit_now = lambda calibration=False: next(answers)
    await e._hold_for_unfit_guiding(t)


@pytest.mark.parametrize("hold", [_bare_wait, _hold_for_guiding,
                                  _hold_for_unfit_guiding],
                         ids=["bare_wait", "hold_for_guiding",
                              "hold_for_unfit_guiding"])
async def test_a_guiding_hold_leaves_the_clock_fresh(
        hold, sim_hub, monkeypatch):
    """Each wait the guiding holds are made of ends with the frame clock
    restarted. The waits are 0.05 s and 0.01 s, so only the stamp can make the
    age under 5 s against a clock 10,000 s stale."""
    if hold is _hold_for_guiding:
        # Only this hold waits GUIDE_RETRY_GAP_S itself. The bare wait keeps
        # the production gap so a stamp made only for a long wait is seen.
        monkeypatch.setattr(engine_mod, "GUIDE_RETRY_GAP_S", 0.05)
    monkeypatch.setattr(engine_mod, "GUIDE_SETTLE_POLL_S", 0.01)
    e, _events, _state = _rig(sim_hub, monkeypatch, stops_on_dither=())
    _the_waits_cost_no_time(e, monkeypatch)
    _stale(e)

    await hold(e, _target())

    assert time.time() - e._last_frame_at < FRESH_S, (
        "the guiding wait left the frame clock holding the whole wait")
    assert e._camera_is_silent() is False


# ------------------------------------------------------------------------ C

async def test_the_skip_gate_leaves_the_clock_fresh(sim_hub, monkeypatch):
    """The pass that dithers, finds the guider stopped and skips the shutter
    did work with no frame behind it. The gate on the next pass must find the
    clock restarted, not 10,000 s old."""
    e, events, state = _rig(sim_hub, monkeypatch)
    _stale(e)
    real_gate = e._reconnect_gate
    seen: list[tuple[int, float]] = []

    async def gate():
        seen.append((state["iter"], time.time() - e._last_frame_at))
        return await real_gate()

    monkeypatch.setattr(e, "_reconnect_gate", gate)
    t = _target()
    await e._run_step(0, 0, t, t.steps[0])

    assert "capture" in events, events
    assert len(seen) >= 2, seen
    assert seen[0][1] > STALE_S - FRESH_S, (
        f"premise: the first pass sees the stale clock: {seen}")
    assert seen[1][0] == 2, f"premise: the second gate is on pass 2: {seen}"
    assert seen[1][1] < FRESH_S, (
        f"the pass after the post-dither skip saw a stale frame clock: {seen}")


# ------------------------------------------------------------------------ D

async def test_a_hold_for_clear_instruction_on_a_calibration_target_leaves_the_clock_fresh(
        sim_hub, monkeypatch):
    """CONTROL, green before the change and after: the `hold_for_clear`
    instruction on a calibration target goes through the one `_hold_for_clear`,
    whose release restarts the frame clock. It is red only if that stamp goes."""
    e, _events, _state = _rig(sim_hub, monkeypatch, stops_on_dither=())
    _the_waits_cost_no_time(e, monkeypatch)

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(e, "_cooler_gate", _noop)
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.01)
    looks = {"n": 0}

    async def probe(target):
        looks["n"] += 1
        return looks["n"] <= 2                      # True = cloudy

    monkeypatch.setattr(e, "_cloud_probe", probe)
    dark = Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
                  autofocus_first=False,
                  steps=[ExposureStep(exposure_s=0.01, count=1,
                                      frame_type="Dark")])
    _stale(e)

    await e._dispatch_actions(
        [FiredAction("i1", "hold_for_clear", "clouds", "info")], dark, None)

    assert looks["n"] > 2, "premise: the hold waited out the cloud"
    assert time.time() - e._last_frame_at < FRESH_S, (
        "the instruction's hold left the frame clock holding the whole hold")
