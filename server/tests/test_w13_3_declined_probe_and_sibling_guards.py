# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 13.3 (#1321, #1307): a declined focus probe reads declined, and the guards
one focus path has are on its siblings.

#1321, found in review of #1231 (lane nodes named in live stage status):

  1. ``_autofocus_sweep`` answered False both for a sweep that tried and found
     no focus and for an owed re-sweep whose probe was declined (the field too
     thin to try: a decision not to sweep). ``_autofocus`` read False as
     ``failed``, so the AUTOFOCUS node showed FAILED beside a night log that
     said the probe was declined. A declined probe now reads ``done``, as every
     other sweep that did not run (the no-light and trailing-field vetoes) does.
  2. The TARGET block was named from its first step, so SLEW, AUTOFOCUS and
     GUIDE showed a word during the target's setup before their block did. It is
     now named ``running`` at setup start.

#1307, the class "a guard added on one path and not on its siblings":

  3. ``_autofocus_for_hop`` answered True after a sweep the trailing-field veto
     declined, so the hop's first acquisition was not given back (the no-light
     veto already gave it back).
  4. ``resume_arm._autofocus`` ran the native sweep with no tracking probe and
     no exposure guard, so a resume sweep was not protected against a stopped
     mount the way the run's own sweeps are.
  5. A solve that succeeded did not clear the no-light verdict, so a sweep could
     be skipped under a sky that had just solved.

Each case goes through the real caller: the engine's frame loop and setup on a
clocked flow night for 1 to 3 (``tests/_flow_night.py``), the resume arm's tick
for 4, and the hub's ``solve_and_sync`` for 5. Nothing reads the wall clock, a
site or the Sun: the nights are clocked, the verdict memory reads a fake clock
(``test_w9_1c_no_sweep_after_no_light``), and the sites are made up.

MUTANTS, each from a byte backup of the file named:

  M1  ``engine.py``: ``_autofocus`` maps the declined answer back to ``failed``
      (the lane word is ``failed`` for a declined probe again): the declined
      case of ``test_a_declined_probe_reads_done_a_failed_sweep_reads_failed``
      goes red.
  M2  ``engine.py``: ``_autofocus_for_hop`` answers True after the sweep
      declined (the trailing-field veto charges the hop again):
      ``test_a_trailing_field_veto_gives_the_hops_acquisition_back`` goes red.
"""
from __future__ import annotations

import pytest

import astrodeck.focus.native as native_mod
import astrodeck.sequence.engine as engine_mod
from _flow_night import FlowRig, flow_rig  # noqa: F401
from _group_harness import group_store  # noqa: F401
from astrodeck.devices import fingerprint as fp_mod
from astrodeck.focus.autofocus import AutofocusResult, assert_tracking
from astrodeck.sequence import SequenceEngine
from astrodeck.sequence.resume_arm import RECOVERY_AF_BINNING, ResumeArm
from astrodeck.solve import light
from astrodeck.solve.base import SolveResult

from test_s7_recovery_vouch_on_success import (  # noqa: F401
    FORGOT_AT, SWEEP_POSITION, _dormant_armed, _refused_at_the_solve, rig)
from test_w10_1_lane_nodes import (FOCUS, SLEW, lane_flow, night_of,
                                   order_of, words_of)
from test_w4_2_stage_status import stage_events, transitions
from test_w9_1c_no_sweep_after_no_light import (  # noqa: F401
    _clean_verdict_memory, _engine, _fail_with, _recorder, _run, clock,
    sim_hub)


# ------------------------------------------- 1. declined is not failed (#1321)

def _sparse(message: str) -> AutofocusResult:
    """A sweep that tried at the start position and found a sparse field."""
    return AutofocusResult(False, 30000, None, [], message,
                           sparse_field=True, start_stars=5)


async def _night_with_an_owed_resweep(flow_rig: FlowRig, *, declined: bool):
    """``lane_flow()`` on a clocked night whose setup sweep fails on a sparse
    field at both exposures (so a re-sweep is owed), and whose owed re-sweep,
    due at the first frame boundary, is DECLINED by its probe (``declined``) or
    runs and finds no focus. Returns the night and the sweep calls' keywords."""
    calls: list[dict] = []

    def patch(rig: FlowRig, night) -> None:
        rig.mp.setattr(engine_mod, "SPARSE_RESWEEP_EVERY_S", 0.0)

        async def run_autofocus(cam, foc, **kw):
            calls.append(kw)
            if "min_probe_stars" not in kw:
                return _sparse("r_squared_below_threshold")
            if declined:
                return AutofocusResult(False, 30000, None, [],
                                       "the probe counted too few stars",
                                       sparse_field=True, start_stars=8,
                                       gated=True)
            return AutofocusResult(False, 30000, None, [], "no focus found")

        rig.mp.setattr(engine_mod, "run_autofocus", run_autofocus)

    night, _sweeps = await night_of(flow_rig, lane_flow(), patch=patch)
    return night, calls


@pytest.mark.parametrize("declined, last_word", [(True, "done"),
                                                 (False, "failed")],
                         ids=["declined", "tried_and_failed"])
async def test_a_declined_probe_reads_done_a_failed_sweep_reads_failed(
        flow_rig, declined, last_word):
    """The AUTOFOCUS node's word after the owed re-sweep: ``done`` when its
    probe was declined (nothing was swept, nothing failed), ``failed`` when it
    ran and found no focus. The setup's own sparse failure reads ``failed`` in
    both nights, so the last word is the re-sweep's.

    RED on the unchanged engine, observed (the declined night):

        AssertionError: the AUTOFOCUS node after a declined probe:
        ['running', 'failed', 'running', 'failed'], expected the re-sweep to
        read done

    The tried-and-failed night is the control: it passes before and after.
    """
    night, calls = await _night_with_an_owed_resweep(flow_rig,
                                                     declined=declined)
    gated = [kw for kw in calls if "min_probe_stars" in kw]
    assert len(gated) == 1 and len(calls) == 3, (
        f"premise: two setup sweeps (the retry at twice the exposure) and one "
        f"gated re-sweep: {len(calls)} calls, {len(gated)} gated")
    words = words_of(night, FOCUS)
    assert words[:2] == ["running", "failed"], (
        f"premise: the setup sweep failed on a sparse field: {words}")
    assert words[-2:] == ["running", last_word], (
        f"the AUTOFOCUS node after a "
        f"{'declined probe' if declined else 'sweep that tried and failed'}: "
        f"{words}, expected the re-sweep to read {last_word}")


# ------------------------- 2. the TARGET block is named at setup start (#1321)

async def test_the_target_block_is_running_before_its_lane_nodes(flow_rig):
    """SLEW, AUTOFOCUS and GUIDE no longer read a word before their block does:
    the TARGET block ``n2`` is the first node the run names, ahead of SLEW.

    RED on the unchanged engine, observed:

        AssertionError: the first node the run names is not its TARGET block:
        [('n3', 'running'), ('n3', 'done'), ('n4', 'running'), ...]
    """
    night, _sweeps = await night_of(flow_rig, lane_flow())
    moves = transitions(stage_events(night))
    assert moves[0] == ("n2", "running"), (
        f"the first node the run names is not its TARGET block: {moves}")
    order_of(moves, ("n2", "running"), (SLEW, "running"))
    assert words_of(night, "n2") == ["running", "done"], (
        "the block still reads running through the run and done at its end")


# --------------------- 3. a trailing-field veto gives the acquisition back (#1307)

async def test_a_trailing_field_veto_gives_the_hops_acquisition_back(
        flow_rig):
    """A setup whose sweep the trailing-field veto declines swept nothing, so
    the hop is not charged: the group's first acquisition is given back, and the
    next hop owes the sweep (as the no-light veto already did).

    RED on the unchanged engine, observed:

        AssertionError: the hop's first acquisition was not given back after a
        sweep the trailing-field veto declined: []
    """
    gave_back: list[bool] = []

    def patch(rig: FlowRig, night) -> None:
        eng = night.engine
        rig.mp.setattr(eng, "_field_trailing_now",
                       lambda **kw: (9.0, 5.0, 5.0, True))
        real = eng._give_back_first_acquisition

        def spy(target, first_here):
            gave_back.append(first_here)
            real(target, first_here)

        rig.mp.setattr(eng, "_give_back_first_acquisition", spy)

    night, sweeps = await night_of(flow_rig, lane_flow(), patch=patch)
    assert not sweeps, f"premise: the veto declined every sweep: {sweeps}"
    assert True in gave_back, (
        f"the hop's first acquisition was not given back after a sweep the "
        f"trailing-field veto declined: {gave_back}")
    assert words_of(night, FOCUS)[-1] == "done", (
        "a vetoed sweep is a sweep that did not run, not a failed one")


# ------------------------------- 4. the resume sweep is guarded like the run's

def _sweep_that_asks(hub, began: list, seen: list):
    """The ladder's native sweep, faked at its seam but for the guard: it
    awaits the tracking probe it was handed through the real
    ``assert_tracking``, as ``run_native_autofocus`` does before its first
    frame, then 'finds focus' at ``SWEEP_POSITION``."""
    foc = hub.devices["focuser"]

    async def sweep(camera, focuser, **kw):
        seen.append(kw)
        await assert_tracking(kw.get("tracking_check"), "before the sweep")
        began.append(int(await focuser.get_position()))
        foc.rig.focuser_pos = SWEEP_POSITION
        return AutofocusResult(True, SWEEP_POSITION, 2.12, [])

    return sweep


async def test_the_resume_sweep_gets_the_engines_probe_and_exposure_guard(
        rig, monkeypatch, bus_lines):
    """The ladder's sweep is handed the engine's own per-point probe
    (``_sweep_probe``: tracking, then a trailing field) and the hub's exposure
    guard, the two arguments every sweep the engine runs carries, beside the
    binning it already passed.

    RED on the unchanged arm, observed:

        AssertionError: the resume sweep was not guarded: {'binning': 2}
    """
    began: list[int] = []
    seen: list[dict] = []
    monkeypatch.setattr(native_mod, "run_native_autofocus",
                        _sweep_that_asks(rig, began, seen))
    _dormant_armed()
    arm = ResumeArm(SequenceEngine(rig), rig)
    await arm.tick()
    assert began == [FORGOT_AT], f"premise: the ladder swept: {began}"
    (kw,) = seen
    assert kw.get("tracking_check") == arm.engine._sweep_probe, (
        f"the resume sweep was not guarded: {kw}")
    assert kw.get("expose_guard") == rig.exposure_guard, (
        f"the resume sweep took no exposure guard: {kw}")
    assert kw.get("binning") == RECOVERY_AF_BINNING, kw
    _refused_at_the_solve(bus_lines, arm)


async def test_a_resume_sweep_is_not_run_on_a_stopped_mount(
        rig, monkeypatch, bus_lines):
    """The mount reports not tracking for the whole ladder (it stands at park,
    or tracking was switched off): the sweep is not taken at the focus step,
    because its probe would refuse it before any frame. The ladder says the
    autofocus waits, goes on to the step that slews and sets tracking, and the
    s7 rig then holds at its plate solve, so the mount (still reporting not
    tracking) is never swept and the focuser is left where it was. It is not a
    refusal of the whole resume, and the old "did not find focus" warning is
    gone from this path.

    Since #1361 the sweep waits for the re-centre instead of being refused at
    step 1. The probe's refusal itself (converted to a sweep that found no
    focus, not raised) is pinned by test_1361_deferred_resume_sweep.py::
    test_a_sweep_that_loses_tracking_is_a_sweep_that_found_no_focus.

    RED on the unchanged arm: the sweep was tried at the focus step and
    refused, with the warning "the autofocus after the restart did not find
    focus (the mount is not tracking ...)".
    """
    async def stopped():
        return False

    monkeypatch.setattr(rig.devices["telescope"], "get_tracking", stopped)
    monkeypatch.setattr(engine_mod, "TRACKING_CONFIRM_S", 0.0)
    began: list[int] = []
    monkeypatch.setattr(native_mod, "run_native_autofocus",
                        _sweep_that_asks(rig, began, []))
    _dormant_armed()
    arm = ResumeArm(SequenceEngine(rig), rig)
    await arm.tick()
    assert began == [], (
        f"a sweep ran on a mount that is not tracking: sweeps began at {began}")
    assert await rig.devices["focuser"].get_position() == FORGOT_AT
    _refused_at_the_solve(bus_lines, arm)
    waits = [m for lv, m, _s in bus_lines
             if lv == "info" and "so the autofocus waits" in m]
    assert len(waits) == 1 and "the mount is not tracking" in waits[0], waits
    refused = [m for lv, m, _s in bus_lines
               if lv == "warning" and "did not find focus" in m]
    assert refused == [], (
        f"the deferred sweep was still tried at the focus step: {refused}")
    assert not fp_mod.verdict(focuser_position=FORGOT_AT).focus_trusted, (
        "the focus was vouched for without a sweep")


# ---------------------------- 5. a good solve clears the no-light verdict (#1307)

class _Solver:
    """The plate solver: fails like ASTAP under a capped optic until told to
    solve."""
    name = "scripted"

    def __init__(self) -> None:
        self.solves = False

    async def solve(self, path, **kw):
        if not self.solves:
            return SolveResult(False, message="Not enough stars.")
        return SolveResult(True, ra_hours=5.5, dec_deg=-5.0, rotation_deg=10.0,
                           pixel_scale_arcsec=1.5, message="ok")


async def test_a_solve_that_succeeds_clears_the_no_light_verdict(
        sim_hub, monkeypatch):
    """A failed solve says no light and a sweep is vetoed; a good solve inside
    the 300 s says the sky has light, and the sweep then runs. Through the real
    ``Hub.solve_and_sync``, the clock never moved.

    RED on the unchanged hub, observed:

        AssertionError: a sweep was skipped under a sky that had just solved:
        ok None, 0 sweep(s)
    """
    import astrodeck.providers as providers
    solver = _Solver()
    monkeypatch.setattr(providers, "pick_solver", lambda h: solver)
    monkeypatch.setattr(
        light, "_look",
        lambda frame, library, tol: (light.LightVerdict(light.NO_LIGHT),
                                     None, ""))
    eng = _engine(sim_hub, monkeypatch)
    calls: list = []
    monkeypatch.setattr(engine_mod, "run_autofocus", _recorder(calls))

    with pytest.raises(light.NoLightError):
        await sim_hub.solve_and_sync(0.05)
    ok, _ = await _run(eng._autofocus("triggered refocus"))
    assert ok is None and not calls, (
        f"premise: a failed solve's no-light verdict vetoes the sweep: "
        f"ok {ok}, {len(calls)} sweep(s)")

    solver.solves = True
    await sim_hub.solve_and_sync(0.05)
    ok, _ = await _run(eng._autofocus("triggered refocus"))
    assert ok is True and len(calls) == 1, (
        f"a sweep was skipped under a sky that had just solved: ok {ok}, "
        f"{len(calls)} sweep(s)")


async def test_a_good_solve_clears_only_its_own_hubs_verdict(monkeypatch):
    """The verdict is one rig's: a solve on another hub does not clear it, and
    clearing forgets nothing else (a cloud verdict is not touched)."""
    class _Rig:
        master_library = object()

    ours, other = _Rig(), _Rig()
    await _fail_with(monkeypatch, light.NO_LIGHT, ours)
    light.clear_no_light(other)
    assert light.no_light_just_now(ours) == light.NO_LIGHT_WORDS
    light.clear_no_light(ours)
    assert light.no_light_just_now(ours) is None
    light.clear_no_light(ours)              # nothing to clear: no error
