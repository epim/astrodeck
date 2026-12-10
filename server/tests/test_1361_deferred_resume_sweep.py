# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The resume ladder sweeps a lost focuser after the mount tracks (#1361).

The ladder used to focus first (step 1), before it slewed and set tracking
(step 3). Since the sweep carries the engine's tracking probe (#1307), a mount
standing at park (the engine's cloud park or dawn park, then a restart) had the
sweep refused before its first frame, and a flow with no AUTOFOCUS node imaged
the night on the drawtube's forgotten position with one warning.

NOW, when the focuser is untrusted and the mount says it is NOT tracking, step 1
only notes that a sweep is owed and step 3 takes it once the goto has set
tracking on the first target. A mount that is tracking (a restart mid-run), or
whose tracking cannot be read, is swept at step 1 as before. A ladder that holds
before the sweep takes none and vouches for nothing: the fingerprint, which
stays untrusted until a sweep vouches, is the record, so the next tick derives
the debt again.

THE HARNESS is the real ``ResumeArm`` ladder, the real ``SequenceEngine`` (its
tracking read and its fenced park) and the real ``Hub.goto_and_center`` on the
sim rig, with the REAL fingerprint on a file under ``tmp_path``. The solve is
scripted by where the mount is in the story (the park view, then the target's
view) and the sweep is faked at its one seam, ``run_native_autofocus``, but for
the probe: the fake awaits the probe it was handed through the real
``assert_tracking``. One ``events`` list records every mount command and the
sweep, in order. The clock is the arm's own, pinned at ``T0``, and the target
is the sun-proof one, so nothing here reads the wall clock or the Sun.

MUTANTS (each applied by ``plan4/tools/run_mutants.py`` to ``resume_arm.py``):

- M1 "never defer" (``if tracking is False:`` made ``if False:``) ->
  test_a_parked_mount_is_swept_after_the_recentre_not_before.
- M2 "always defer" (``if True:``) ->
  test_a_tracking_mount_is_still_swept_at_step_1.
- M3 "unknown reads as stopped" (``if tracking is not True:``) ->
  test_an_unreadable_tracking_state_sweeps_at_step_1.
- M4 "the failed deferred sweep returns the bare reason" (no park again) ->
  test_a_deferred_sweep_that_raises_holds_and_parks_again.
- M5 "no stop check before the deferred sweep" ->
  test_a_stop_between_the_goto_and_the_sweep_takes_no_sweep.
- M6 "sweep before the step-3 holds" ->
  test_a_ladder_that_holds_at_the_target_takes_no_sweep_and_vouches_nothing.
- M7 "vouch at deferral" -> the same test.
- M8 "the probe's refusal is raised, not converted" (``_autofocus`` no longer
  catches ``TrackingLost``) ->
  test_a_sweep_that_loses_tracking_is_a_sweep_that_found_no_focus.
"""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import pytest

import astrodeck.focus.native as native_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from _deadline import wait_until
from _simhub import SUN_PROOF_TARGET, sim_hub  # noqa: F401 (fixture import)
from astrodeck.config import config_store
from astrodeck.devices import fingerprint as fp_mod
from astrodeck.focus.autofocus import AutofocusResult, assert_tracking
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.models import ExposureStep, Target
from astrodeck.sequence.resume_arm import (RECENTRE_SOLVE_FAILED_WORDS,
                                           RETRY_INTERVAL_S, ResumeArm)
from astrodeck.sequence.session import Session, session_store
from astrodeck.solve import light

T0 = 1_700_000_000.0
RA, DEC = SUN_PROOF_TARGET
#: Where the fingerprint last saw the focuser, before the "restart".
RECORDED_AT = 9935
#: What the focuser reads after the cut: an EAF that forgot its count reads 0.
FORGOT_AT = 0
#: Where a sweep that finds focus leaves the drawtube.
SWEEP_POSITION = 11022
NO_FOCUS = "only 3 stars at the current focus"

_DEFERRED = "so the autofocus waits until the mount has been re-centred"
_NO_TARGET = "no target to re-centre on"
_ABANDONED = "the re-centre was abandoned"


def _plan() -> SequencePlan:
    return SequencePlan(name="park", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[Target(
                            name="NEP", ra_hours=RA, dec_deg=DEC,
                            center=False, autofocus_first=False,
                            steps=[ExposureStep(filter="L", exposure_s=0.05,
                                                count=3)])])


def _arm_session() -> Session:
    s = Session(name="park", status="dormant", plan=_plan(), auto_resume=True)
    session_store.save(s)
    return s


def _lit_error() -> light.FailedSolveError:
    """A starless frame that shows light: what a failed solve at the target
    reads when a cloud deck is lit."""
    import numpy as np
    rng = np.random.default_rng(252)
    frame = np.clip(np.rint(rng.normal(290.0, 11.0, (200, 300))), 0,
                    65535).astype(np.uint16)
    v = light.classify(frame, light.Reference(level=250.0))
    assert v.kind == light.CLOUD, v
    return light.error_for(v, "Not enough stars.", "plate solve failed")


@pytest.fixture
def untrusted_focus(tmp_path, monkeypatch):
    """The real fingerprint on a file under ``tmp_path``, holding a record from
    before the restart at a position the focuser no longer reads."""
    monkeypatch.setattr(fp_mod, "_PATH", tmp_path / "fingerprint.json")
    fp_mod.reset_for_tests()
    fp_mod.record(focuser_position=RECORDED_AT, filter_slot=0, ra_hours=1.0,
                  dec_deg=2.0, parked=False, tracking=True)
    fp_mod.reset_for_tests()                # the restart
    yield
    fp_mod.reset_for_tests()


def _trusts(position: int) -> bool:
    return fp_mod.verdict(focuser_position=position).focus_trusted


class _Rig:
    """``target_view`` is what a solve returns once the mount has been sent to
    the target: ``"solved"``, ``"lit"``. The park view always solves. ``outcome``
    is what the sweep does: ``"found"``, ``"no focus"``, ``"raises"`` or
    ``"wait"`` (parks until the test cancels it)."""

    def __init__(self, hub, monkeypatch, *, target_view="solved",
                 outcome="found"):
        self.hub = hub
        self.tel = hub.devices["telescope"]
        self.events: list[str] = []
        self.starts: list[dict] = []
        self.sweep_calls = 0
        self.tracking_seen: list[bool] = []
        self.entered = asyncio.Event()
        self.views = {"park": "solved", "target": target_view}
        self.went = False
        self.outcome = outcome
        self.after_goto = None
        self.goto_result = None
        hub.devices["focuser"].rig.focuser_pos = FORGOT_AT
        monkeypatch.setattr(engine_mod, "TRACKING_CONFIRM_S", 0.0)
        self.engine = SequenceEngine(hub)

        async def limits(target, *, cfg=None, plan=None, projected=True):
            return None
        monkeypatch.setattr(self.engine, "check_slew_limits", limits)
        monkeypatch.setattr(self.engine, "start",
                            lambda plan, **kw: self.starts.append(kw))

        real_goto = hub.goto_and_center

        async def goto(ra, dec, *a, **kw):
            self.events.append("goto")
            self.went = True
            if self.goto_result is not None:
                return self.goto_result
            try:
                return await real_goto(ra, dec, *a, **kw)
            finally:
                if self.after_goto is not None:
                    self.after_goto()
        monkeypatch.setattr(hub, "goto_and_center", goto)

        real_park = self.tel.park

        async def park():
            self.events.append("park")
            return await real_park()
        monkeypatch.setattr(self.tel, "park", park)

        async def solve(*a, **kw):
            where = "target" if self.went else "park"
            self.events.append(f"solve@{where}")
            if self.views[where] == "lit":
                raise _lit_error()
            if self.views[where] == "fail":
                raise RuntimeError("the test's solver failed")
            return {"ra_hours": RA, "dec_deg": DEC}
        monkeypatch.setattr(hub, "solve_and_sync", solve)

        foc = hub.devices["focuser"]

        async def sweep(camera, focuser, **kw):
            self.sweep_calls += 1
            await assert_tracking(kw.get("tracking_check"), "before the sweep")
            self.events.append("sweep")
            self.tracking_seen.append(await self.tel.get_tracking())
            start = int(await focuser.get_position())
            if self.outcome == "raises":
                raise RuntimeError("the test's sweep broke")
            if self.outcome == "loses tracking":
                async def stopped():
                    return False
                monkeypatch.setattr(self.tel, "get_tracking", stopped)
                await assert_tracking(kw.get("tracking_check"), "mid-sweep")
            if self.outcome == "wait":
                self.entered.set()
                await asyncio.Event().wait()
            if self.outcome == "no focus":
                return AutofocusResult(False, start, None, [], NO_FOCUS)
            foc.rig.focuser_pos = SWEEP_POSITION
            return AutofocusResult(True, SWEEP_POSITION, 2.12, [])
        monkeypatch.setattr(native_mod, "run_native_autofocus", sweep)

        self.now = {"t": T0}
        monkeypatch.setattr(ResumeArm, "_window_open", lambda arm, s, t: True)
        monkeypatch.setattr(ResumeArm, "_can_solve", lambda arm: True)
        monkeypatch.setattr(ResumeArm, "_can_autofocus", lambda arm: True)
        self.arm = ResumeArm(self.engine, hub, clock=lambda: self.now["t"])

    async def tick_at(self, t: float) -> None:
        self.now["t"] = t
        await self.arm.tick()

    async def parked(self) -> bool:
        return await self.tel.is_parked()


async def _parked_rig(hub, monkeypatch, **kw) -> _Rig:
    rig = _Rig(hub, monkeypatch, **kw)
    await rig.tel.park()
    rig.events.clear()
    assert await rig.parked(), "premise: the mount stands parked"
    assert rig.tel.position_known, "premise: the driver vouches for it"
    assert not _trusts(FORGOT_AT), "premise: the focuser is untrusted"
    return rig


def _info(lines, fragment: str) -> list[str]:
    return [m for lv, m, _s in lines if lv == "info" and fragment in m]


def _no_digit(line: str) -> None:
    assert re.search(r"\d", line) is None, line


async def test_a_parked_mount_is_swept_after_the_recentre_not_before(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """Parked, untrusted focus, the target solves: the sweep comes after the
    goto and the solve, sees a tracking mount, is vouched for, and is handed to
    the run's start.

    RED before the change: the sweep ran at step 1 on a parked mount and its
    probe refused it, so no sweep took a frame and no ``focus_sweep`` was
    handed. RED under M1.
    """
    s = _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch)

    await rig.tick_at(T0)

    assert rig.events == ["goto", "solve@target", "sweep"], rig.events
    assert rig.tracking_seen == [True], "the sweep saw a mount not tracking"
    assert _trusts(SWEEP_POSITION), "the sweep was not vouched for"
    assert len(rig.starts) == 1 and rig.starts[0]["session"].id == s.id, (
        rig.arm.hold)
    assert rig.starts[0]["focus_sweep"].position == SWEEP_POSITION
    assert rig.arm.hold is None
    waits = _info(bus_lines, _DEFERRED)
    assert len(waits) == 1, bus_lines
    _no_digit(waits[0])


async def test_a_tracking_mount_is_still_swept_at_step_1(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """Not parked, so the sim mount is tracking (a restart mid-run): the sweep
    is the first thing the ladder does, ahead of every solve and slew.

    Green before and after the change. RED under M2 (always defer).
    """
    _arm_session()
    rig = _Rig(sim_hub, monkeypatch)
    assert await rig.tel.get_tracking(), "premise: the mount is tracking"
    assert not _trusts(FORGOT_AT), "premise: the focuser is untrusted"

    await rig.tick_at(T0)

    assert rig.events[0] == "sweep", rig.events
    assert rig.tracking_seen == [True]
    assert not _info(bus_lines, _DEFERRED), "a tracking mount deferred"
    assert len(rig.starts) == 1, rig.arm.hold


async def test_an_unreadable_tracking_state_sweeps_at_step_1(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """The mount cannot say whether it tracks (``get_tracking`` raises): that
    is not "not tracking", so the sweep is taken at step 1 as before.

    Green before the change. RED under M3 (unknown read as stopped).
    """
    _arm_session()
    rig = _Rig(sim_hub, monkeypatch)

    async def cannot_say():
        raise RuntimeError("the mount did not answer")
    monkeypatch.setattr(rig.tel, "get_tracking", cannot_say)
    assert not _trusts(FORGOT_AT), "premise: the focuser is untrusted"

    await rig.tick_at(T0)

    assert rig.events[0] == "sweep", rig.events
    assert not _info(bus_lines, _DEFERRED)


async def test_a_ladder_that_holds_at_the_target_takes_no_sweep_and_vouches_nothing(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """Parked, untrusted, the solve at the target fails: a hold, the mount
    parked again, no sweep and no vouch (a ladder that holds at step 3 must
    not vouch for the focus). The debt is not stored: the next tick derives it
    from the fingerprint, and once the target solves it takes the sweep.

    RED before the change on the second tick (no sweep was ever taken). RED
    under M6 (the sweep taken before the step-3 holds) and M7 (the position
    vouched when the sweep is deferred), both on the first tick.
    """
    s = _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch, target_view="lit")

    await rig.tick_at(T0)

    assert rig.sweep_calls == 0 and "sweep" not in rig.events, rig.events
    assert not _trusts(FORGOT_AT), "a hold vouched for the focus"
    assert not rig.starts
    reason = rig.arm.hold["reason"]
    assert reason.startswith(RECENTRE_SOLVE_FAILED_WORDS), reason
    assert rig.events == ["goto", "solve@target", "park"], rig.events
    assert await rig.parked(), "the mount was left off the park position"

    rig.views["target"] = "solved"
    await rig.tick_at(T0 + RETRY_INTERVAL_S)

    assert rig.events[3:] == ["goto", "solve@target", "sweep"], rig.events
    assert rig.events.count("park") == 1 and rig.events.count("goto") == 2
    assert _trusts(SWEEP_POSITION)
    assert len(rig.starts) == 1 and rig.starts[0]["session"].id == s.id
    assert rig.arm.hold is None


async def test_a_deferred_sweep_that_finds_no_focus_goes_on_unvouched(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """The deferred sweep finds no focus: one warning (the one a failed sweep
    always logged), no vouch, and the run starts with no sweep handed to it,
    so its own first autofocus (if any) measures."""
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch, outcome="no focus")

    await rig.tick_at(T0)

    assert rig.events == ["goto", "solve@target", "sweep"], rig.events
    said = [m for lv, m, _s in bus_lines
            if lv == "warning" and "did not find focus" in m]
    assert len(said) == 1 and NO_FOCUS in said[0], said
    assert not _trusts(FORGOT_AT) and not _trusts(SWEEP_POSITION)
    assert len(rig.starts) == 1 and "focus_sweep" not in rig.starts[0], (
        rig.starts)
    assert rig.arm.hold is None


async def test_a_sweep_that_loses_tracking_is_a_sweep_that_found_no_focus(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """The mount stops tracking while the sweep runs: the probe's refusal is
    converted to a sweep that found no focus (a warning, no vouch, the ladder
    goes on), not raised into a hold that a parked mount could never leave.

    Green before the change. RED under M8 (the conversion removed).
    """
    _arm_session()
    rig = _Rig(sim_hub, monkeypatch, outcome="loses tracking")

    await rig.tick_at(T0)

    said = [m for lv, m, _s in bus_lines
            if lv == "warning" and "did not find focus" in m]
    assert len(said) == 1 and "not tracking" in said[0], said
    assert rig.arm.hold is None, rig.arm.hold
    assert not _trusts(FORGOT_AT) and not _trusts(SWEEP_POSITION)
    assert len(rig.starts) == 1 and "focus_sweep" not in rig.starts[0]


async def test_a_deferred_sweep_that_raises_holds_and_parks_again(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """The deferred sweep raises: the hold is today's words, and the mount the
    ladder took off park is parked again (the sweep failed after the goto, so
    this is a step-3 hold). Nothing is handed to a start, and ``_recentred`` is
    not set: the mount is not tracking the target any more.

    RED under M4 (the bare reason returned, the mount left tracking).
    """
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch, outcome="raises")

    await rig.tick_at(T0)

    reason = rig.arm.hold["reason"]
    assert reason.startswith("autofocus after restart failed"), reason
    assert await rig.parked(), "the mount was left tracking off its park"
    assert rig.arm._recentred is None
    assert not rig.starts
    assert rig.events.count("goto") == 1 and rig.events.count("park") == 1, (
        rig.events)
    assert not _trusts(FORGOT_AT)


async def test_an_abort_during_the_deferred_sweep_stands_down_without_parking(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """An operator Abort while the deferred sweep runs: the ladder reports the
    step as "autofocus" while it is in the sweep, then ends with no start, no
    park and nothing vouched (the mount is the operator's)."""
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch, outcome="wait")

    task = asyncio.ensure_future(rig.tick_at(T0))
    await asyncio.wait_for(rig.entered.wait(), timeout=30.0)
    assert rig.arm.recovery["step"] == "autofocus", rig.arm.recovery
    assert rig.arm.stop_recovery("test") is not None
    await asyncio.wait_for(task, timeout=30.0)

    assert not rig.starts
    assert rig.events == ["goto", "solve@target", "sweep"], rig.events
    assert not _trusts(FORGOT_AT) and not _trusts(SWEEP_POSITION)
    assert rig.arm.recovery is None
    assert rig.arm._recentred is None


async def test_a_stop_between_the_goto_and_the_sweep_takes_no_sweep(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """An operator stop that lands after the goto and before the sweep: the
    sweep is never begun and nothing parks the mount.

    RED under M5 (no stop check before the deferred sweep).
    """
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch)
    rig.after_goto = lambda: rig.arm.stop_recovery("test")

    await rig.tick_at(T0)

    assert rig.sweep_calls == 0, "a sweep began after the stop"
    assert rig.events == ["goto", "solve@target"], rig.events
    assert not rig.starts
    assert not _trusts(FORGOT_AT) and not _trusts(SWEEP_POSITION)


async def test_no_candidate_drops_the_owed_sweep_with_one_line(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """Calibration-only work has no target to slew to, so the mount never
    tracks: the owed sweep is dropped with one INFO line, no sweep is
    attempted, nothing is vouched and the run starts."""
    s = Session(name="cal", status="dormant", auto_resume=True,
                plan=SequencePlan(name="cal", targets=[Target(
                    name="darks", ra_hours=0.0, dec_deg=0.0, calibration=True,
                    steps=[ExposureStep(frame_type="Dark", exposure_s=0.05,
                                        count=2)])]))
    session_store.save(s)
    rig = await _parked_rig(sim_hub, monkeypatch)

    await rig.tick_at(T0)

    assert rig.events == [] and rig.sweep_calls == 0, rig.events
    said = _info(bus_lines, _NO_TARGET)
    assert len(said) == 1, bus_lines
    _no_digit(said[0])
    assert not _trusts(FORGOT_AT)
    assert len(rig.starts) == 1 and "focus_sweep" not in rig.starts[0]


async def test_an_abandoned_recentre_takes_no_sweep(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """A goto that was abandoned (the hub's aborted shape, with no operator
    halt under it) leaves no tracking mount: the owed sweep is dropped with one
    INFO line and the run starts as it did."""
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch)
    rig.goto_result = {"aborted": True}

    await rig.tick_at(T0)

    assert rig.events == ["goto"] and rig.sweep_calls == 0, rig.events
    said = _info(bus_lines, _ABANDONED)
    assert len(said) == 1, bus_lines
    _no_digit(said[0])
    assert not _trusts(FORGOT_AT)
    assert len(rig.starts) == 1 and "focus_sweep" not in rig.starts[0]


async def test_an_unsafe_monitor_stops_the_ladder_before_any_deferred_sweep(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """The safety read (step 0) still comes first: a monitor that says unsafe
    holds the ladder before the tracking read, the sweep, the goto or a park.
    """
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch)
    assert sim_hub.devices.get("safety") is not None, "premise: a monitor"

    async def unsafe():
        return SimpleNamespace(stale=False, is_safe=False, reason="rain")
    monkeypatch.setattr(rig.engine, "current_safety", unsafe)
    asked: list[str] = []
    real = rig.engine._tracking_now

    async def spy():
        asked.append("tracking")
        return await real()
    monkeypatch.setattr(rig.engine, "_tracking_now", spy)

    await rig.tick_at(T0)

    assert "not safe to observe" in rig.arm.hold["reason"], rig.arm.hold
    assert asked == [] and rig.sweep_calls == 0 and rig.events == [], (
        asked, rig.events)
    assert not rig.starts


async def test_unknown_position_never_reaches_the_deferred_sweep(
        sim_hub, untrusted_focus, monkeypatch, bus_lines):
    """The driver does not vouch for the mount's position (an AM5 that read its
    home pole): the ladder solves in place, holds in today's words, and neither
    slews nor sweeps nor vouches."""
    _arm_session()
    # These cases are about the OLD hold (solve in place, no slew). The
    # automatic go-home (#1464, item 5; default on) would send this sim mount
    # home first, so it is switched off here: tests/test_w18_6_auto_home.py
    # covers it on.
    monkeypatch.setattr(config_store.cfg().safety,
                        "auto_home_when_position_unknown", False)
    rig = await _parked_rig(sim_hub, monkeypatch)
    rig.views["park"] = "fail"
    rig.tel.position_known = False

    await rig.tick_at(T0)

    assert "goto" not in rig.events and rig.sweep_calls == 0, rig.events
    assert rig.events == ["solve@park"], rig.events
    reason = rig.arm.hold["reason"]
    assert reason.endswith("refusing to slew a mount whose true position is "
                           "unknown"), reason
    assert not _trusts(FORGOT_AT)
    assert not rig.starts


@pytest.mark.parametrize("tracking, sweep_first", [(None, False), (True, True)],
                         ids=["deferred", "tracking_at_step_1"])
async def test_the_deferred_sweep_adds_no_mount_command(
        sim_hub, untrusted_focus, monkeypatch, bus_lines, tracking,
        sweep_first):
    """The same scripted night with the sweep deferred (the parked mount says
    it is not tracking) and with the sweep at step 1 (the mount says it
    tracks): the mount commands are the same two, in the same order, and the
    sweep moves only its own marker. May sweep later, never slew more."""
    _arm_session()
    rig = await _parked_rig(sim_hub, monkeypatch)
    if tracking is not None:
        async def says_tracking():
            return tracking
        monkeypatch.setattr(rig.tel, "get_tracking", says_tracking)

    await rig.tick_at(T0)

    commands = [e for e in rig.events if e != "sweep"]
    assert commands == ["goto", "solve@target"], rig.events
    assert rig.events.count("sweep") == 1
    assert (rig.events[0] == "sweep") is sweep_first, rig.events
    assert rig.events.count("park") == 0
    assert len(rig.starts) == 1, rig.arm.hold


# --------------------- the run reuses the deferred sweep: one sweep in all

@pytest.fixture
async def real_run_rig(tmp_path, monkeypatch):
    """The simulator rig for a real resumed run: captures and sessions under
    ``tmp_path``, the solar cone off, the focuser untrusted (the verdict is
    patched so the vouch need not be), autofocus available, no plate solver."""
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store, "_path",
                        tmp_path / "astrodeck.json")
    monkeypatch.setattr(hub_module.config_store, "_cfg", None)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    site = dict(h.site, name="Test", latitude=40.0, longitude=-74.0,
                is_default=False)
    monkeypatch.setattr(type(h), "site", property(lambda self: site))
    monkeypatch.setattr(fp_mod, "verdict",
                        lambda **kw: fp_mod.Verdict(focus_trusted=False))
    monkeypatch.setattr(fp_mod, "vouch", lambda **kw: None)
    monkeypatch.setattr(ResumeArm, "_window_open", lambda self, s, t: True)
    monkeypatch.setattr(ResumeArm, "_can_autofocus", lambda self: True)
    monkeypatch.setattr(ResumeArm, "_can_solve", lambda self: False)
    monkeypatch.setattr(engine_mod, "TRACKING_CONFIRM_S", 0.0)
    yield h
    await h.disconnect_all()


async def test_the_deferred_sweep_is_the_runs_only_sweep(
        real_run_rig, monkeypatch, bus_lines):
    """A flow whose target sweeps at its setup (``autofocus_first``), resumed
    with the mount parked and the focuser untrusted: the ladder's sweep is
    taken after the re-centre, on a mount that tracks, and the run reuses it
    instead of sweeping again. The ladder's fake sweep awaits the real probe,
    as the native one does, so a sweep on the parked mount is refused.

    RED before the change: the sweep at step 1 was refused (the mount was
    parked), the run swept at its setup, and the labelled sweeps were
    ``['initial autofocus']``.
    """
    hub = real_run_rig
    foc = hub.devices["focuser"]
    ladder: list[dict] = []
    labels: list[str] = []
    real_autofocus = SequenceEngine._autofocus

    async def labelled(engine, label, **kw):
        labels.append(label)
        return await real_autofocus(engine, label, **kw)
    monkeypatch.setattr(SequenceEngine, "_autofocus", labelled)

    async def ladder_sweep(camera, focuser, **kw):
        await assert_tracking(kw.get("tracking_check"), "before the sweep")
        ladder.append(dict(kw))
        foc.rig.focuser_pos = SWEEP_POSITION
        return AutofocusResult(True, SWEEP_POSITION, 2.12, [])

    async def run_sweep(cam, focuser, **kw):
        return AutofocusResult(True, int(await focuser.get_position()), 2.0, [])
    monkeypatch.setattr(native_mod, "run_native_autofocus", ladder_sweep)
    monkeypatch.setattr(engine_mod, "run_autofocus", run_sweep)

    plan = SequencePlan(name="resume", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        targets=[Target(
                            name="M42", ra_hours=5.5881, dec_deg=-5.3911,
                            center=False, autofocus_first=True,
                            steps=[ExposureStep(filter="L", exposure_s=0.05,
                                                count=2)])])
    s = Session(name="resume", status="dormant", plan=plan, auto_resume=True)
    session_store.save(s)
    await hub.devices["telescope"].park()
    assert await hub.devices["telescope"].is_parked(), "premise: parked"

    engine = SequenceEngine(hub)
    arm = ResumeArm(engine, hub)
    await arm.tick()
    assert arm._retry_at == 0.0, (
        "premise: the tick resumed. Every bus line it emitted:\n"
        + "\n".join(f"  [{lv}] {m}" for lv, m, _s in bus_lines))
    ok = await wait_until(lambda: engine.state.get("state") == "complete",
                          timeout_s=30.0, interval_s=0.05)
    assert ok, (f"the run never reached 'complete': {engine.state}; ladder "
                f"sweeps {len(ladder)}, labels {labels}")

    assert len(ladder) == 1, "the ladder never swept a mount that tracks"
    assert labels == [], f"the run swept again after the ladder's: {labels}"
    reused = [m for _lv, m, _s in bus_lines if "focus reused" in m]
    assert len(reused) == 1 and "the recovery ladder's sweep" in reused[0], (
        reused)
