# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 12.5 (#1093): a mosaic pass held behind an obstruction is named as one
and carries the horizon hint the single-target hold carries.

WP 2.2 made the whole-pass centring hold name the cause the solve frames
showed (``frame_cause``); WP 3.5 put the horizon hint on the single-target hold
lines (``SequenceEngine._horizon_hint``). The mosaic sentence had the first and
not the second. Now ``_close_group_pass`` appends the same helper's hint when
the pass is blamed on an obstruction, and only then: a hint about drawing a
horizon under a cloud bank is noise.

The held-pass streak (D-03) is followed to its end. Before this package the
alert at ``HELD_PASS_ALERT_AT`` and the set-aside at the sixth held pass said
"no panel struck and no progress made" and never what the frames had shown on
every one of those passes. ``GroupRun`` now keeps the cause the streak's passes
agreed on (None the moment two of them differ) and the set-aside sentence and
the alert name it.

The frames are the seeded synthetic ones of ``test_w2_frame_class.py``; the
site is made up.

MUTANT RUN, from a byte backup of ``astrodeck/sequence/group_rules.py``,
restored and sha256-verified: ``frame_cause`` ignored in ``_decide_pass_end``
(every centring hold blames "the sky or the geometry" again). Four engine
tests fail, the first of them with

    AssertionError: assert 'an obstruction in the foreground is to blame' in
    'M31: centring failed on every one of the 4 panels tried in pass 1: the
    sky or the geometry is to blame, not a panel, ...'
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from _group_harness import (GROUP_NAME, T0, Night, grid_plan,  # noqa: F401
                            group_hub, group_store)
from astrodeck import site_horizon
from astrodeck.imaging.frame_class import FrameClass, classify
from astrodeck.sequence import engine as engine_mod
from astrodeck.sequence.group_rules import (CENTRING, GENERIC_SOLVE_FAILURE,
                                            HELD_PASS_ALERT_AT,
                                            HELD_PASS_SET_ASIDE_AT, GroupRun,
                                            PanelDeferred)

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "frame_class"
if str(_FIXTURES) not in sys.path:
    sys.path.append(str(_FIXTURES))
import synth_frames as synth  # noqa: E402

OBSTRUCTION = "an obstruction in the foreground"
DRAWN = [(0.0, 5.0), (180.0, 5.0)]


@pytest.fixture(autouse=True)
def _clean_learner():
    site_horizon.LEARNER.clear()
    yield
    site_horizon.LEARNER.clear()


def _failed_on(frame) -> dict:
    """What the hub returns for a centring that found nothing, carrying the
    class of the frame the solve ran on (#1182)."""
    return {"centered": False, "error_arcmin": None, "attempts": 1,
            "solve_failed": True,
            "solve_frame_class": classify(frame).value}


def _night(group_hub, monkeypatch, frame, horizon):
    monkeypatch.setattr(engine_mod.config_store.cfg().safety, "horizon",
                        horizon)
    failed = _failed_on(frame)
    return Night(group_hub, monkeypatch,
                 goto=lambda who, n, result: {**result, **failed})


async def _first_hold_line(night: Night) -> str:
    try:
        night.arm()
        night.engine.start(grid_plan(rows=2, cols=2))
        assert await night.until(T0 + 5.0), "the run ended early"
        await night.finish()
    finally:
        await night.close()
    holds = night.said("centring failed on every one of the 4 panels")
    assert holds, "the pass closed in no centring hold"
    return holds[0]


# --------------------------------------------------------- the pass sentence

async def test_an_obstructed_pass_with_no_horizon_says_what_to_do(
        group_hub, monkeypatch):
    night = _night(group_hub, monkeypatch, synth.obstructed_frame(), None)

    line = await _first_hold_line(night)

    assert f"{OBSTRUCTION} is to blame" in line, line
    assert "no horizon is drawn" in line and "Site page" in line, line


async def test_an_obstructed_pass_with_a_horizon_drawn_adds_nothing(
        group_hub, monkeypatch):
    night = _night(group_hub, monkeypatch, synth.obstructed_frame(), DRAWN)

    line = await _first_hold_line(night)

    assert f"{OBSTRUCTION} is to blame" in line, line
    assert "horizon" not in line, line


async def test_an_obstructed_pass_names_a_waiting_suggestion(
        group_hub, monkeypatch):
    night = _night(group_hub, monkeypatch, synth.obstructed_frame(), DRAWN)
    for az in (121.0, 126.0, 131.0, 136.0, 141.0, 146.0):
        site_horizon.LEARNER.note(FrameClass.OBSTRUCTED, 37.0, az, time.time())

    line = await _first_hold_line(night)

    assert f"{OBSTRUCTION} is to blame" in line, line
    assert "suggestion" in line and "no horizon is drawn" not in line, line


async def test_a_cloud_pass_carries_no_horizon_hint(group_hub, monkeypatch):
    night = _night(group_hub, monkeypatch, synth.cloud_frame(), None)

    line = await _first_hold_line(night)

    assert "cloud is to blame" in line, line
    assert "horizon" not in line, line


async def test_an_unnamed_pass_carries_no_horizon_hint(group_hub, monkeypatch):
    """No frame to read: the generic words stay, and they are not an
    obstruction, so no hint about a horizon."""
    monkeypatch.setattr(engine_mod.config_store.cfg().safety, "horizon", None)
    night = Night(group_hub, monkeypatch,
                  goto=lambda who, n, result: {
                      **result, "centered": False, "error_arcmin": None})

    line = await _first_hold_line(night)

    assert "the sky or the geometry is to blame" in line, line
    assert "horizon" not in line, line


# ------------------------------------------------------------- the streak

async def test_a_streak_of_obstructed_passes_names_the_obstruction_to_its_end(
        group_hub, monkeypatch):
    """Six held passes, every panel's frame obstructed on every one: the alert
    at the third and the set-aside at the sixth both name the obstruction, not
    just a stretch of passes with no progress."""
    night = _night(group_hub, monkeypatch, synth.obstructed_frame(), DRAWN)
    try:
        night.done = await night.run(grid_plan(rows=2, cols=2))
    finally:
        await night.close()

    assert night.done, night.lines[-5:]
    alerts = [m for _t, lvl, m in night.lines
              if lvl == "warning" and m.startswith(f"{GROUP_NAME}: held for")]
    assert len(alerts) == 1, alerts
    assert f"held for {HELD_PASS_ALERT_AT} passes in a row" in alerts[0]
    assert OBSTRUCTION in alerts[0], alerts[0]
    stops = night.said("the mosaic has been held for")
    assert len(stops) == 1, stops
    assert f"{HELD_PASS_SET_ASIDE_AT} passes in a row" in stops[0]
    assert OBSTRUCTION in stops[0], stops[0]


async def test_a_streak_of_unnamed_passes_still_blames_nothing(
        group_hub, monkeypatch):
    """Control: with no frame named, the streak's sentences are as they were."""
    monkeypatch.setattr(engine_mod.config_store.cfg().safety, "horizon", DRAWN)
    night = Night(group_hub, monkeypatch,
                  goto=lambda who, n, result: {
                      **result, "centered": False, "error_arcmin": None})
    try:
        night.done = await night.run(grid_plan(rows=2, cols=2))
    finally:
        await night.close()

    assert night.done, night.lines[-5:]
    alerts = [m for _t, lvl, m in night.lines
              if lvl == "warning" and m.startswith(f"{GROUP_NAME}: held for")]
    assert len(alerts) == 1, alerts
    assert "obstruction" not in alerts[0], alerts[0]
    stops = night.said("the mosaic has been held for")
    assert len(stops) == 1 and "obstruction" not in stops[0], stops


def _held_pass(run: GroupRun, cause: str | None):
    for p in run.members:
        run.visit_outcome(
            p, complete=False, exposures=0, accepted=0,
            deferred=PanelDeferred("centring failed", kind=CENTRING,
                                   last_error=GENERIC_SOLVE_FAILURE))
    end = run.close_pass(frame_cause=cause)
    run.start_pass()
    return end


def _run4() -> GroupRun:
    return GroupRun({f"p{i}": lab for i, lab in
                     enumerate(["1-1", "1-2", "2-2", "2-1"])},
                    max_failed_visits=3)


def test_the_streak_cause_is_what_every_pass_agreed_on():
    run = _run4()
    ends = [_held_pass(run, OBSTRUCTION) for _ in range(HELD_PASS_SET_ASIDE_AT)]

    assert ends[HELD_PASS_ALERT_AT - 1].held_streak_cause == OBSTRUCTION
    assert ends[-1].boundary == "set_aside_all"
    assert OBSTRUCTION in ends[-1].reason, ends[-1].reason


def test_one_differing_pass_leaves_the_streak_unnamed():
    run = _run4()
    causes = [OBSTRUCTION, OBSTRUCTION, "cloud", OBSTRUCTION, OBSTRUCTION,
              OBSTRUCTION]
    ends = [_held_pass(run, c) for c in causes]

    assert ends[HELD_PASS_ALERT_AT - 1].held_streak_cause is None
    assert ends[-1].boundary == "set_aside_all"
    assert "obstruction" not in ends[-1].reason, ends[-1].reason
    assert "cloud" not in ends[-1].reason, ends[-1].reason


def test_a_pass_that_is_not_held_ends_the_streak_cause():
    run = _run4()
    _held_pass(run, OBSTRUCTION)
    _held_pass(run, OBSTRUCTION)
    # A pass in which a panel shot a frame breaks the streak.
    run.visit_outcome("p0", complete=False, exposures=3, accepted=3)
    for p in ("p1", "p2", "p3"):
        run.visit_outcome(p, complete=False, exposures=3, accepted=3)
    run.close_pass()
    run.start_pass()
    ends = [_held_pass(run, "cloud") for _ in range(HELD_PASS_ALERT_AT)]

    assert ends[-1].held_streak_cause == "cloud"
