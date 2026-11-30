# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The locked-angle gate (#1333, WP 14.1, rulings R3 and Q3 to Q5).

When a target has an intended angle (its ruling-9 lock, or its planned
``rotation_deg``), the rotation could not be made, and the centring's own solve
measured the camera beyond the gate's bound, no light is shot at that angle:
the target is set aside for tonight. The bound is
``max(5.0, rotator tolerance) + 2 * 0.25 / cos(dec)`` (5.58 deg at the dec
+30 fixture), not the rotator's 1 degree convergence tolerance.

The 2026-11-11 case: locked at PA 40.2, a re-centre whose rotation "skipped:
the goto did not arrive", the centring solve measured PA 314, 86 degrees away,
and the run went on shooting.

Every case is the REAL engine on the clocked simulator
(tests/_group_harness.py); the goto answers by script, and the second
acquisition of a session locked by the first is what commands the lock.
Controls come first in the sense the brief asks for: each "nothing happens"
case sits beside the case that fires.
"""
from __future__ import annotations

import pytest

import astrodeck.sequence.engine as engine_mod
from _group_harness import (T0, Night, grid_plan, group_hub,  # noqa: F401
                            group_store, ra_at)
from astrodeck import rotator_watch as rw
from astrodeck.sequence.models import ExposureStep, SequencePlan, Target
from astrodeck.sequence.session import session_store

SWEEP = {"guide": False, "dither_every": 0, "autofocus_every": 0,
         "meridian_flip": False, "park_when_done": False,
         "warm_cooler_when_done": False, "recover_guiding": False}
LOCK = 40.2
WORDS = "the rotator did not turn the camera to the angle this target is locked to"


def m33(count: int, **kw) -> Target:
    return Target(id="m33", name="M33", ra_hours=ra_at(-2.5), dec_deg=30.0,
                  center=True, autofocus_first=False,
                  steps=[ExposureStep(id="m33-L", filter="L", exposure_s=30.0,
                                      count=count)], **kw)


def plan_of(*targets) -> SequencePlan:
    return SequencePlan(name="gate", targets=list(targets), **SWEEP)


def skipped(who, n, result):
    return {**result, "rotation_skipped": True}


def made(who, n, result):
    return {**result, "rotation": {"rotated": True, "pa_deg": LOCK}}


async def _run(hub, monkeypatch, plan, *, session=None, t0=T0, **kw) -> Night:
    night = Night(hub, monkeypatch, t0=t0, **kw)
    start_kw = {"session": session} if session is not None else {}
    try:
        night.done = await night.run(plan, **start_kw)
    finally:
        await night.close()
    night.stored = session_store.load(night.session_id)
    return night


async def _locked_session(hub, monkeypatch):
    """A first night that locks M33 at PA 40.2 and shoots one frame."""
    first = await _run(hub, monkeypatch, plan_of(m33(1)),
                       sky=lambda who, n: LOCK)
    assert first.done and first.stored.locked_angles["m33"]["pa_deg"] == LOCK
    return first


def lights(night) -> int:
    return len([c for c in night.captures if c["target"] == "M33"])


async def _second(hub, monkeypatch, first, measured, goto=skipped, **kw):
    return await _run(hub, monkeypatch, plan_of(m33(3)), session=first.stored,
                      t0=T0 + 1800.0, goto=goto,
                      sky=lambda who, n: measured, **kw)


# ----------------------------------------------------------------- fires

@pytest.mark.parametrize("measured", [314.1, LOCK + 6.0])
async def test_a_skipped_rotation_with_the_camera_far_off_shoots_nothing(
        group_hub, monkeypatch, measured):
    """86 deg off (the 11-11 case) and 6 deg off (just past the 5.58 deg bound
    at dec +30) both fire. The target is set aside for tonight, recorded, the
    run ends `incomplete` with the gate's own words, and the rotator is never
    turned by the engine.

    MUTATION M4 (``_stop_if_angle_not_reached`` returns at once): the three
    frames are shot at the wrong angle."""
    first = await _locked_session(group_hub, monkeypatch)
    night = await _second(group_hub, monkeypatch, first, measured)
    assert night.done
    assert lights(night) == 0, night.captures
    assert night.said(WORDS), night.lines[-6:]
    warn = night.said("beyond the")
    assert len(warn) == 1 and "no light is shot at this angle" in warn[0]
    # the session's frozen plan owed nothing more, so the run reads `complete`;
    # what an `incomplete` ending would say is the gate's own words
    assert night.engine._angle_not_reached_stop is True
    assert night.engine._ending_cause("incomplete") == (
        engine_mod._CAUSE_ANGLE_NOT_REACHED, None)
    recs = [r for r in night.stored.set_aside if r["target_id"] == "m33"]
    assert recs and recs[-1]["kind"] == "angle"


async def test_a_planned_angle_is_judged_like_a_lock(group_hub, monkeypatch):
    """Q3: a single target's planned ``rotation_deg`` is covered too."""
    plan = plan_of(m33(3, rotation_deg=55.0))
    night = await _run(group_hub, monkeypatch, plan, goto=skipped,
                       sky=lambda who, n: 140.0)
    assert night.done and lights(night) == 0
    assert night.said(WORDS)
    near = await _run(group_hub, monkeypatch, plan_of(m33(3, rotation_deg=55.0)),
                      t0=T0 + 7200.0, goto=skipped,
                      sky=lambda who, n: 58.0)
    assert lights(near) == 3


async def test_rotation_off_for_the_night_is_gated_too(group_hub, monkeypatch):
    """With the D-05 verdict failed the angle is withheld from the hub
    (`_commanded_rotation` None) and `_settle_locked_angle` skips the check
    because a rotator is connected: the hole the gate closes."""
    first = await _locked_session(group_hub, monkeypatch)
    group_hub._rotation_trusted = False
    night = await _second(group_hub, monkeypatch, first, 314.1,
                          goto=lambda who, n, r: r)
    assert lights(night) == 0 and night.said(WORDS)


# -------------------------------------------------------------- controls

async def test_three_degrees_off_with_a_skipped_rotation_still_shoots(
        group_hub, monkeypatch):
    """R3, control A: 3 deg is inside the 5.58 deg bound.

    MUTATION (the bound replaced by the rotator tolerance, 1 deg): this
    control is stopped."""
    first = await _locked_session(group_hub, monkeypatch)
    night = await _second(group_hub, monkeypatch, first, LOCK + 3.0)
    assert lights(night) == 2 and not night.said(WORDS)


async def test_a_rotation_that_was_made_is_not_judged(group_hub, monkeypatch):
    first = await _locked_session(group_hub, monkeypatch)
    night = await _second(group_hub, monkeypatch, first, 314.1, goto=made)
    assert lights(night) == 2 and not night.said(WORDS)


async def test_a_rig_with_no_rotator_keeps_the_existing_warning(
        group_hub, monkeypatch):
    first = await _locked_session(group_hub, monkeypatch)
    group_hub.devices.pop("rotator")
    night = await _second(group_hub, monkeypatch, first, 314.1,
                          goto=lambda who, n, r: r)
    assert lights(night) == 2 and not night.said(WORDS)
    assert night.said("There is no rotator to turn it back")


async def test_the_first_acquisition_has_no_angle_and_shoots(group_hub,
                                                             monkeypatch):
    """A run with no locked angle is unchanged: the first acquisition of an
    unframed target has no lock yet, so a skipped rotation and a far angle
    stop nothing (and lock what was measured)."""
    night = await _run(group_hub, monkeypatch, plan_of(m33(3)), goto=skipped,
                       sky=lambda who, n: 314.1)
    assert lights(night) == 3 and not night.said(WORDS)
    assert night.stored.locked_angles["m33"]["pa_deg"] == pytest.approx(314.1)


async def test_a_mosaic_panel_is_not_judged_by_the_gate(group_hub,
                                                        monkeypatch):
    """A panel's angle is `_group_angle_check`'s. The gate has no intended
    angle for a group member."""
    plan = grid_plan(1, 2, group_kw={"pa_deg": 30.0,
                                     "angle_tolerance_deg": 6.0})
    night = await _run(group_hub, monkeypatch, plan, goto=skipped,
                       sky=lambda who, n: 120.0)
    assert not night.said(WORDS)
    eng = night.engine
    member = plan.targets[0]
    assert eng._intended_angle(member) is None


async def test_a_target_with_no_finite_declination_is_not_judged(
        group_hub, monkeypatch):
    """Not judged, rather than judged by a bound nobody can compute."""
    assert rw.gate_bound_deg(float("nan"), 1.0) is None
    eng = engine_mod.SequenceEngine(group_hub)

    class T:
        dec_deg = None
        calibration = False
        rotation_deg = 55.0
        id = "x"
        name = "x"
    eng._stop_if_angle_not_reached({"rotation_skipped": True}, T(), "x",
                                   since=0.0, commanded=55.0)
