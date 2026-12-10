# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The engine's reaction to a camera that turns with no rotator command, and
the same engine's locked-angle gate (#1333, WP 14.1).

Every case runs the REAL engine on the clocked simulator
(tests/_group_harness.py): `start`, `_run_scheduled`, `_setup_target`,
`_run_step` with its whole gate stack, the ledger, the report and the session.
The harness scripts the goto, the sky angle each centring solve measured
(``sky``) and each saved frame's WCS solve (``frame_sky``). Those scripted
records bypass `sky_angle.note_solved_rotation`, so ``_fed`` wraps
``Night._write_sky`` to hand each one to the REAL ``Hub.note_sky_angle`` as
well, with the target's field centre: the REAL watch and the REAL engine
reaction run on them. (``tests/test_w14_1_hub_watch.py`` runs the real
recorder.)

The camera walk is the issue's table scaled onto the night's 30 s frames; the
rotator's mechanical angle is 61.4 throughout, as on 2026-11-11.

Each case names the mutation it is red under; the report holds the observed
failures.
"""
from __future__ import annotations

import pytest

import astrodeck.sequence.engine as engine_mod
from _group_harness import (T0, Night, grid_plan, group_hub,  # noqa: F401
                            group_store, ra_at, sky_record)
from astrodeck import rotator_watch as rw
from astrodeck.events import night_key
from astrodeck.sequence.models import ExposureStep, SequencePlan, Target
from astrodeck.sequence.session import session_store

SWEEP = {"guide": False, "dither_every": 0, "autofocus_every": 0,
         "meridian_flip": False, "park_when_done": False,
         "warm_cooler_when_done": False, "recover_guiding": False}
MECH = 61.4
DEC = 30.0


def target(name: str, tid: str, count: int, *, ra=None, center=True,
           **kw) -> Target:
    return Target(id=tid, name=name, ra_hours=ra if ra is not None else ra_at(-2.5),
                  dec_deg=DEC, center=center, autofocus_first=False,
                  steps=[ExposureStep(id=f"{tid}-L", filter="L",
                                      exposure_s=30.0, count=count)], **kw)


def plan_of(*targets, **kw) -> SequencePlan:
    return SequencePlan(name="turn", targets=list(targets), **{**SWEEP, **kw})


def rec(pa: float, **kw) -> dict:
    return {"pa_deg": pa, "mechanical_deg": MECH, "pier_side": "west",
            "calibrated": True, **kw}


def _fed(monkeypatch, target_ra=None, dec=DEC):
    """Hand every scripted record to the real hub watch, with the field
    centre (RA hours, Dec degrees) of the target being shot."""
    real = Night._write_sky
    ra_h = ra_at(-2.5) if target_ra is None else target_ra

    def write(self, what, exposed_at):
        real(self, what, exposed_at)
        if what is not None and self.hub.last_sky_angle is not None:
            self.hub.note_sky_angle(dict(self.hub.last_sky_angle),
                                    ra_hours=ra_h, dec_deg=dec)

    monkeypatch.setattr(Night, "_write_sky", write)


async def _run(hub, monkeypatch, plan, *, session=None, t0=T0, **kw) -> Night:
    night = Night(hub, monkeypatch, t0=t0, **kw)
    start_kw = {"session": session} if session is not None else {}
    try:
        night.done = await night.run(plan, **start_kw)
    finally:
        await night.close()
    night.stored = session_store.load(night.session_id)
    return night


def _rotator_lines(night, level=None) -> list[str]:
    return [e["data"].get("message", "") for e in night.events
            if e["type"] == "log" and e["data"].get("source") == "rotator"
            and (level is None or e["data"].get("level") == level)]


# The walk, one solve per 30 s frame after the setup's centring solve (PA 40.2,
# the lock): drift from the lock 0.3, 1.3 (WARN), 3.2, 4.2 (two over 3.0: STOP).
WALK = {1: 39.9, 2: 38.9, 3: 37.0, 4: 36.0, 5: 30.0, 6: 20.0}


def _walk_script(who, filt, k):
    return rec(WALK.get(k, 10.0))


async def test_a_confirmed_turn_stops_imaging_before_the_next_light(
        group_hub, monkeypatch):
    """The 2026-11-11 walk through the real engine: warn on the third solve's
    predecessor, stop when two solves are over 3.0 deg, and NO further light
    is exposed. The target is skipped with fixed words, recorded for tonight,
    the run ends `incomplete` and says why, ONE error line pages, and the
    engine adds one mount action, the owner's ruling of 2026-12-10 (#1333):
    a stop also stops tracking. No slew and no park after the last frame.

    MUTATION M3 (``Hub.note_sky_angle`` returns at once): all 30 frames are
    shot and nothing is said. MUTATION M2 (the anchor moves on every solve):
    the same, since each step is under 3 deg. MUTATION M4' (the gate removed
    from the frame loop): the 5th light is exposed."""
    _fed(monkeypatch)
    park_calls = []
    tel = group_hub.devices["telescope"]
    real_park = tel.park

    async def park():
        park_calls.append(1)
        return await real_park()

    monkeypatch.setattr(tel, "park", park)
    plan = plan_of(target("M33", "m33", 30))
    night = await _run(group_hub, monkeypatch, plan,
                       sky=lambda who, n: rec(40.2), frame_sky=_walk_script)
    assert night.done, night.trace[-3:]
    lights = [c for c in night.captures if c["target"] == "M33"]
    assert len(lights) == 4, [c["t"] - night.t0 for c in lights]
    assert len(_rotator_lines(night, "warning")) == 1
    errors = _rotator_lines(night, "error")
    assert len(errors) == 1 and "Imaging is stopped for tonight" in errors[0]
    skipped = night.said("skipped")
    assert any("the camera turned without a rotator command" in m
               for m in skipped), night.lines[-6:]
    state = night.engine.state
    assert state["end_reason"] == "incomplete"
    assert state["end_cause"] == engine_mod._CAUSE_TRAIN_TURNED
    stored = night.stored
    recs = [r for r in stored.set_aside if r["target_id"] == "m33"]
    assert recs and recs[0]["kind"] == "angle", stored.set_aside
    assert recs[0]["night"] == night_key(T0)
    # the mount action of this package: after the last light the mount's
    # tracking was stopped, once, and nothing slewed or parked
    last = max(i for i, e in enumerate(night.trace) if e[1] == "capture")
    after = night.trace[last + 1:]
    assert not [e for e in after if e[1] == "slew"], after
    assert [e[2] for e in after if e[1] == "tracking"] == [False], after
    assert park_calls == []
    # the report carries the stop and the warning
    safety = night.engine.reporter._safety
    ours = [r for r in safety if r["action"] in ("warn", "stop_target")]
    assert [r["action"] for r in ours] == ["warn", "stop_target"], safety
    assert "Imaging is stopped for tonight" in ours[-1]["reason"]


async def test_the_stop_is_for_the_night_and_the_next_target_never_slews(
        group_hub, monkeypatch):
    """A STOP ends imaging for the NIGHT: the second target's setup raises at
    its top, before any slew, rotation or frame, and is recorded too.

    MUTATION (the gate at the top of `_setup_target` removed): the second
    target is slewed to and shot."""
    _fed(monkeypatch)
    plan = plan_of(target("M33", "m33", 30),
                   target("M31", "m31", 3, ra=ra_at(-2.0)))
    night = await _run(group_hub, monkeypatch, plan,
                       sky=lambda who, n: rec(40.2), frame_sky=_walk_script)
    assert night.done
    assert [c["target"] for c in night.captures].count("M31") == 0
    assert [w for _t, w in night.gotos] == ["M33"], night.gotos
    ids = {r["target_id"] for r in night.stored.set_aside}
    assert ids == {"m33", "m31"}, night.stored.set_aside
    assert night.engine.state["end_cause"] == engine_mod._CAUSE_TRAIN_TURNED
    assert len(_rotator_lines(night, "error")) == 1, "one page for the episode"


async def test_a_restart_tonight_does_not_retake_the_target(group_hub,
                                                            monkeypatch):
    """The stop is recorded for tonight, so a restart tonight (and the resume
    arm, which reads the same record) does not take the target up and spin
    anything: shown with the hub's watch REBASED, so it is the record and not
    the latch that holds the target back.

    MUTATION M7 (the `_persist_set_aside` extension removed): the restart
    shoots the target again."""
    _fed(monkeypatch)
    plan = plan_of(target("M33", "m33", 30))
    first = await _run(group_hub, monkeypatch, plan,
                       sky=lambda who, n: rec(40.2), frame_sky=_walk_script)
    assert len([c for c in first.captures if c["target"] == "M33"]) == 4
    group_hub.rotator_watch.rebase("the operator fixed it")
    again = await _run(group_hub, monkeypatch, plan, session=first.stored,
                       t0=T0 + 1800.0, sky=lambda who, n: rec(40.2),
                       frame_sky=lambda who, f, k: rec(40.2))
    assert again.done
    assert again.captures == [], again.captures


async def test_a_mosaic_is_set_aside_for_tonight_when_the_camera_has_turned(
        group_hub, monkeypatch):
    """A latched stop reaches a mosaic's first visit as a `GroupSetAside`: the
    whole group is set aside for tonight and nothing is shot."""
    # latch a stop on the hub the way two over-limit solves do
    w = group_hub.rotator_watch
    night_now = group_hub._observing_night()
    rot_id = id(group_hub.devices["rotator"])

    def seen(t, pa):
        return rw.Observation(
            exposed_at=T0 + t, pa_deg=pa, mechanical_deg=MECH, pier_side="west",
            rotator_id=rot_id, source="saved-frame WCS", ra_deg=10.0,
            dec_deg=DEC, night=night_now)
    for t, pa in ((0, 40.0), (30, 30.0), (60, 20.0)):
        w.observe(seen(t, pa))
    assert w.verdict(night_now).kind == "stop"
    plan = grid_plan(1, 2, group_kw={"pa_deg": 30.0, "angle_tolerance_deg": 6.0})
    night = await _run(group_hub, monkeypatch, plan)
    assert night.done
    assert night.captures == [], night.captures
    assert night.said("set aside for tonight"), night.lines[-8:]
    assert night.engine.state["end_cause"] == engine_mod._CAUSE_TRAIN_TURNED


async def test_a_calibration_target_is_never_stopped_by_the_watch(
        group_hub, monkeypatch):
    w = group_hub.rotator_watch
    night_now = group_hub._observing_night()
    rot_id = id(group_hub.devices["rotator"])
    for t, pa in ((0, 40.0), (30, 30.0), (60, 20.0)):
        w.observe(rw.Observation(
            exposed_at=T0 + t, pa_deg=pa, mechanical_deg=MECH,
            pier_side="west", rotator_id=rot_id, source="x", ra_deg=10.0,
            dec_deg=DEC, night=night_now))
    eng = engine_mod.SequenceEngine(group_hub)
    await eng._enforce_train_not_turned(
        Target(id="d", name="darks", ra_hours=0.0, dec_deg=0.0,
               calibration=True, steps=[]), frame=False)


async def test_the_watch_says_once_when_it_watches_the_solved_angle_alone(
        group_hub, monkeypatch):
    """No rotator (#1387): one info line, per run, source rotator, saying the
    camera's angle is watched by its solved sky angle alone (it used to say
    the angle was not watched at all)."""
    group_hub.devices.pop("rotator")
    _stamping_on(monkeypatch)
    plan = plan_of(target("M33", "m33", 3))
    night = await _run(group_hub, monkeypatch, plan)
    said = [m for m in _rotator_lines(night, "info")
            if "no rotator is connected" in m]
    assert len(said) == 1 and "solved sky angle alone" in said[0], said
    assert not [m for m in _rotator_lines(night, "info")
                if "not watched" in m]


async def test_with_no_rotator_and_no_frame_solves_the_line_says_both(
        group_hub, monkeypatch):
    """No rotator and saved frames not solved (the harness default): one line
    that says the angle is checked only at setup and re-centres."""
    group_hub.devices.pop("rotator")
    plan = plan_of(target("M33", "m33", 3))
    night = await _run(group_hub, monkeypatch, plan)
    said = [m for m in _rotator_lines(night, "info")
            if "no rotator is connected" in m]
    assert len(said) == 1 and "saved frames are not solved" in said[0], said


def _stamping_on(monkeypatch):
    from astrodeck.config import config_store
    cfg = config_store.cfg()
    monkeypatch.setattr(cfg, "solve_saved_lights", True)
    monkeypatch.setattr(cfg, "solve_saved_lights_by_hand", True)


def _stale(night) -> list[str]:
    return [m for m in _rotator_lines(night, "warning")
            if "has not been measured" in m]


def _long_target(count: int, exposure_s: float) -> Target:
    return Target(id="m33", name="M33", ra_hours=ra_at(-2.5), dec_deg=DEC,
                  center=True, autofocus_first=False,
                  steps=[ExposureStep(id="m33-L", filter="L",
                                      exposure_s=exposure_s, count=count)])


async def test_frames_whose_solves_never_land_are_said_once(group_hub,
                                                            monkeypatch):
    """(c) Saved-frame solving on, but no solve ever lands: after three saved
    lights AND `STALE_OBSERVATION_S`, the run says the camera's angle is not
    being measured, once.

    MUTATION (`_say_if_stale` removed): nothing is said."""
    _stamping_on(monkeypatch)
    _fed(monkeypatch)
    plan = plan_of(_long_target(5, 600.0))        # 3 frames after the setup
    night = await _run(group_hub, monkeypatch, plan,
                       sky=lambda who, n: rec(40.2))
    assert len(_stale(night)) == 1, _rotator_lines(night)
    assert night.engine.state["end_reason"] == "complete"


async def test_a_long_hold_between_solved_frames_says_nothing(group_hub,
                                                              monkeypatch):
    """(a) A 45 minute stretch with no light frame (a cloud hold, a pause, an
    autofocus and a recalibration) between two solved frames: the first frame
    boundary after it is more than 900 s from the last solve, and nothing was
    there to solve.

    MUTATION (the frame count ignored, wall time only): this is red."""
    _stamping_on(monkeypatch)
    _fed(monkeypatch)
    night = Night(group_hub, monkeypatch, sky=lambda who, n: rec(40.2),
                  frame_sky=lambda who, f, k: rec(40.2))
    real_gate = night.engine._safety_gate
    held = []

    async def gate(*a, **kw):
        # the 45 minutes pass before the third frame's gates, as a hold would
        if (kw.get("context") == "frame" and not held
                and len([c for c in night.captures
                         if c["target"] == "M33"]) == 2):
            held.append(1)
            night.clock.t += 45 * 60.0
        return await real_gate(*a, **kw)

    monkeypatch.setattr(night.engine, "_safety_gate", gate)
    try:
        night.done = await night.run(plan_of(_long_target(6, 60.0)))
    finally:
        await night.close()
    assert night.done
    assert len([c for c in night.captures if c["target"] == "M33"]) == 6
    assert _stale(night) == [], _rotator_lines(night)


async def test_long_subs_with_every_solve_landing_say_nothing(group_hub,
                                                              monkeypatch):
    """(b) Six frames of 1200 s, every saved-frame solve landing: a frame's
    solve lands during the next exposure, so the newest observation at a
    boundary is more than 900 s old on every frame, yet no solve is missing.
    (1200 s, not 600: the harness lands each solve at its frame's start with
    no overhead, so 600 s would never cross 900 s; the plan model allows 3600.)

    MUTATION (the frame count ignored): every frame warns."""
    _stamping_on(monkeypatch)
    _fed(monkeypatch)
    night = await _run(group_hub, monkeypatch,
                       plan_of(_long_target(6, 1200.0)),
                       sky=lambda who, n: rec(40.2),
                       frame_sky=lambda who, f, k: rec(40.2))
    assert len([c for c in night.captures if c["target"] == "M33"]) == 6
    assert _stale(night) == [], _rotator_lines(night)
