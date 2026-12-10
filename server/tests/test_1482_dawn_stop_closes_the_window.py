# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1482: a dawn stop was followed, 18 s later, by an auto-resume goto.

THE DEFECT, measured on the rig. A run stopped at dawn and parked the mount.
Eighteen seconds later auto-resume unparked it, slewed to the target and
exposed into a bright sky; the wind-down's cooler decision said "tonight's
window is still open" at the same moment. One question, "is the imaging window
open now?", had three askers and two answers.

THE CAUSE. ``resume_arm.window_open`` (the tick, the cooler and the pulse
probe all ask it) recomputes the window from ``now``. A target's dawn stop
resolves to the NEXT dawn at its own twilight angle, so once the stop has
passed it re-anchors to tomorrow and reads "open", and the only live guard is
``dark_enough`` at the RIG's angle. A target stopped at its own, darker angle
(``Schedule.twilight_deg``) stops while the Sun is still below the rig's angle,
so the two disagree for the whole interval between them.

THE FIX. The engine's finalize records ``Session.window_closed_until`` (the next
dusk at the rig's angle) when a dawn stop closed the last window, and
``window_open`` honours it, so the tick, the cooler and the probe read one
answer.

THE CLOCKS. Every clock on the path is pinned: the arm's, ``resume_arm.time``
and, for the one synchronous finalize call, ``time.time``. The site is made up.

MUTANTS (applied by the mutant tool to byte backups):

* ``window_open`` ignoring ``window_closed_until`` (the arm reads its own
  window again)
* the engine recording no not-before
"""
from __future__ import annotations

import time
import types

import pytest

import astrodeck.hub as hub_module
from astrodeck.config import Site, config_store
from astrodeck.hub import Hub
from astrodeck.sequence import resume_arm as resume_arm_mod
from astrodeck.sequence import schedule
from astrodeck.sequence.engine import SequenceEngine
from astrodeck.sequence.models import (ExposureStep, Schedule, SequencePlan,
                                       Target)
from astrodeck.sequence.resume_arm import ResumeArm, window_open
from astrodeck.sequence.session import Session, session_store

SITE = Site(name="test", latitude=40.0, longitude=-105.0, is_default=False)
SITE_DICT = {"latitude": 40.0, "longitude": -105.0, "is_default": False}
JUNE_NOON = 1_781_524_800.0        # 2026-06-15 12:00 UTC
RIG_ANGLE = -12.0
OWN_ANGLE = -18.0                  # the target's own, darker, twilight


def _plan(**schedule_kw) -> SequencePlan:
    return SequencePlan(name="NGC 7331", targets=[Target(
        name="NGC 7331", ra_hours=22.62, dec_deg=34.4, center=False,
        autofocus_first=False,
        schedule=Schedule(stop_mode="dawn", **schedule_kw),
        steps=[ExposureStep(filter="L", exposure_s=60, count=10)])])


def _times():
    """``(dusk, dawn, stop)``: the rig's night and the frozen stop of a target
    whose dawn stop uses its own angle, resolved in the middle of the night
    exactly as the engine freezes it at run start."""
    dusk, dawn = schedule.observing_night(SITE_DICT, RIG_ANGLE, JUNE_NOON)
    sched = _plan(twilight_deg=OWN_ANGLE).targets[0].schedule
    _start, stop = schedule.resolve_window(sched, SITE_DICT, RIG_ANGLE,
                                           (dusk + dawn) / 2)
    return dusk, dawn, stop


class _Mount:
    """A mount that records every call made to it."""
    connected = True

    def __init__(self):
        self.calls: list[str] = []

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        async def call(*a, **k):
            self.calls.append(name)
        return call


class _Cam:
    connected = True
    can_cool = True


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    cfg = config_store.cfg()
    before = cfg.site
    cfg.site = SITE
    clock = {"t": 0.0}
    monkeypatch.setattr(resume_arm_mod, "time",
                        types.SimpleNamespace(time=lambda: clock["t"]))
    # The tick's stale-arm check runs BEFORE the window check and would answer
    # for a June arm read by a December server, making every case below
    # vacuous. Born at the epoch, nothing is stale.
    monkeypatch.setattr(resume_arm_mod, "SERVER_STARTED", 0.0)
    h = Hub()
    h.devices["camera"] = _Cam()
    h.devices["telescope"] = _Mount()
    warms: list[dict] = []

    async def warm_camera(**kw):
        warms.append(kw)
        return {"active": True, "ramped": True, "start_c": -10.0,
                "ambient_c": 15.0, "rate_c_per_min": 2.0}

    monkeypatch.setattr(h, "warm_camera", warm_camera)
    try:
        yield h, warms, clock
    finally:
        cfg.site = before


def _dawn_stopped_session(h, clock, *, kind="dawn", reason="dawn_cutoff",
                          at=None, session=None) -> Session:
    """A session whose run just ended, finalized by the real engine at ``at``
    (default: five seconds after the frozen stop)."""
    _dusk, _dawn, stop = _times()
    s = session or Session(name="NGC 7331", created_ts=1.0, updated_ts=1.0,
                           status="active", auto_resume=True,
                           plan=_plan(twilight_deg=OWN_ANGLE))
    session_store.save(s)
    eng = SequenceEngine(h)
    eng._session = s
    eng.reporter = None
    eng._report_finalized = False
    eng._window_end = (stop, kind)
    eng._window_closed = True
    eng._dawn_cutoff = True
    t = stop + 5.0 if at is None else at
    clock["t"] = t
    real = time.time
    time.time = lambda: t
    try:
        eng._finalize_report(reason)
    finally:
        time.time = real
    return session_store.load(s.id)


# ------------------------------------------------------------ the disagreement

def test_premise_the_rig_angle_still_reads_dark_after_the_targets_own_stop():
    """The shape of the defect, without the fix's field: 18 s after a target
    stopped at its own darker angle, the Sun is still below the RIG's angle, and
    a window recomputed from the clock re-anchors to tomorrow's dawn. The
    session carries no record here, so the arm reads its own window."""
    _dusk, dawn, stop = _times()
    assert stop < dawn, "the target's own stop comes before the rig's dawn"
    s = Session(name="n", created_ts=1.0, status="dormant",
                plan=_plan(twilight_deg=OWN_ANGLE))
    assert schedule.dark_enough(SITE_DICT, RIG_ANGLE, stop + 18.0)
    assert window_open(s, SITE_DICT, RIG_ANGLE, stop + 18.0) is True


def test_control_a_plain_dawn_stop_at_the_rigs_angle_reads_closed():
    """CONTROL, the rig's own plan shape (``twilight_deg`` null, ``stop_mode``
    "dawn", nothing else): the frozen stop and ``dark_enough`` read ONE angle,
    the rig's, so the window is closed 18 s after the stop with or without the
    record. The rig incident therefore needed something that shape does not
    show (see the report); this pins that it is not the angle."""
    dusk, dawn = schedule.observing_night(SITE_DICT, RIG_ANGLE, JUNE_NOON)
    plan = _plan()
    assert plan.targets[0].schedule.twilight_deg is None
    _start, stop = schedule.resolve_window(plan.targets[0].schedule, SITE_DICT,
                                           RIG_ANGLE, (dusk + dawn) / 2)
    s = Session(name="n", created_ts=1.0, status="dormant", plan=plan)
    assert window_open(s, SITE_DICT, RIG_ANGLE, stop + 18.0) is False


# --------------------------------------------------------- the engine records it

def test_a_dawn_stop_records_the_next_dusk_on_the_session(rig):
    h, _warms, clock = rig
    saved = _dawn_stopped_session(h, clock)
    _dusk, _dawn, stop = _times()
    expected = schedule.next_dusk(SITE_DICT, RIG_ANGLE, stop + 5.0)
    assert expected is not None and expected > stop + 3600.0
    assert saved.window_closed_until == pytest.approx(expected, abs=1.0)
    assert saved.status == "dormant" and saved.auto_resume is True, \
        "the session stays armed (the promise the stop line makes)"


@pytest.mark.parametrize("kind, reason", [
    ("time", "dawn_cutoff"), ("max_run", "dawn_cutoff"),
    ("set", "dawn_cutoff"), ("dawn", "error"), ("dawn", "aborted"),
    ("dawn", "quality")])
def test_control_other_endings_record_no_not_before(rig, kind, reason):
    """CONTROL: only a dawn stop closes the window until dusk. A stop time, a
    run-length cap, a target that set, a crash, an abort or a quality stop
    leaves the arm where it was, so a same-night restart still resumes."""
    h, _warms, clock = rig
    saved = _dawn_stopped_session(h, clock, kind=kind, reason=reason)
    assert saved.window_closed_until is None


def test_control_a_later_ending_clears_an_earlier_dawn_record(rig):
    """CONTROL: the record is one run's. The next run's ending replaces it."""
    h, _warms, clock = rig
    first = _dawn_stopped_session(h, clock)
    assert first.window_closed_until is not None
    eng = SequenceEngine(h)
    eng._session = first
    eng.reporter = None
    eng._report_finalized = False
    eng._finalize_report("error")
    assert session_store.load(first.id).window_closed_until is None


# --------------------------------------------------------------- the arm tick

async def test_a_dawn_stop_then_an_arm_tick_commands_no_goto(rig):
    """The 2026-12-10 shape: the dawn stop parks, 18 s later the tick runs. It
    must not unpark, slew or start a run."""
    h, _warms, clock = rig
    _dusk, _dawn, stop = _times()
    _dawn_stopped_session(h, clock, at=stop + 5.0)
    started: list = []

    class _Engine:
        running = False
        paused = False

        def start(self, *a, **k):
            started.append(a)

    mount = h.devices["telescope"]
    arm = ResumeArm(_Engine(), h, clock=lambda: clock["t"])
    clock["t"] = stop + 18.0
    await arm.tick()
    # The tick reached the window check (it was not turned away earlier by an
    # unrelated hold) and held there.
    assert arm.hold is not None and "not dark enough" in arm.hold["reason"], \
        arm.hold
    assert mount.calls == [], f"the mount was commanded: {mount.calls}"
    assert started == [], "a run was started into the dawn"


async def test_control_the_tick_does_start_work_after_dusk(rig):
    """CONTROL: the same arm, once the next dusk has come, is no longer held
    by the record, so the record is not a permanent disarm."""
    h, _warms, clock = rig
    _dusk, _dawn, stop = _times()
    saved = _dawn_stopped_session(h, clock, at=stop + 5.0)
    arm = ResumeArm(None, h, clock=lambda: clock["t"])
    assert arm._window_open(saved, saved.window_closed_until - 60.0) is False
    assert arm._window_open(saved, saved.window_closed_until + 60.0) is True


# ------------------------------------------------------------ the cooler

def test_the_cooler_decision_after_a_dawn_stop_is_not_a_same_night_resume(rig):
    """The wind-down asks ``resume_expected_tonight``; after a dawn stop it
    must answer None (warm), not name the session as about to resume."""
    h, _warms, clock = rig
    _dusk, _dawn, stop = _times()
    _dawn_stopped_session(h, clock, at=stop + 5.0)
    assert resume_arm_mod.resume_expected_tonight(h, stop + 18.0) is None


async def test_the_wind_down_after_a_dawn_stop_warms_the_camera(rig, bus_lines):
    h, warms, clock = rig
    _dusk, _dawn, stop = _times()
    _dawn_stopped_session(h, clock, at=stop + 5.0)
    clock["t"] = stop + 12.0
    eng = SequenceEngine(h)
    await eng._wind_down(park=False, warm=True)
    assert warms == [{"source": "wind-down"}], \
        "the cooler was held for a resume that cannot come before dusk"
    assert not [m for lv, m, _s in bus_lines if "setpoint" in m]


def test_control_a_same_night_ending_still_expects_a_resume(rig):
    """CONTROL (cloud hold, restart mid-night): a session that ended some other
    way mid-night, with no dawn stop recorded, is still the one expected."""
    h, _warms, clock = rig
    dusk, dawn, _stop = _times()
    mid = (dusk + dawn) / 2
    _dawn_stopped_session(h, clock, kind="time", at=mid)
    clock["t"] = mid
    assert resume_arm_mod.resume_expected_tonight(h, mid + 18.0) is not None


# ------------------------------------- the live session's shape (two targets)

def _rig_session(stop: float) -> Session:
    """The armed session on the rig on 2026-12-10, with made-up coordinates:
    NGC 7331 starts at dusk and stops at dawn on its OWN -18 degree angle; M37
    starts now and stops at dawn on the rig's -12 (``twilight_deg`` null), and
    was set aside earlier that night for a centring failure (#1483, 41 minutes
    before the stop here, so the 45 minute set-aside still stands)."""
    from astrodeck.events import night_key
    from astrodeck.sequence.group_rules import CENTRING
    first = Target(name="NGC 7331", ra_hours=22.62, dec_deg=34.4, center=False,
                   autofocus_first=False,
                   schedule=Schedule(start_mode="dusk", stop_mode="dawn",
                                     twilight_deg=OWN_ANGLE),
                   steps=[ExposureStep(filter="L", exposure_s=60, count=10)])
    second = Target(name="M37", ra_hours=5.87, dec_deg=32.55, center=False,
                    autofocus_first=False,
                    schedule=Schedule(stop_mode="dawn"),
                    steps=[ExposureStep(filter="L", exposure_s=60, count=10)])
    s = Session(name="NGC 7331 RGB+SHO, then M37", created_ts=1.0,
                updated_ts=1.0, status="active", auto_resume=True,
                plan=SequencePlan(name="two", targets=[first, second]))
    s.note_set_aside(second.id, "centring failed", night=night_key(stop),
                     kind=CENTRING, ts=stop - 36 * 60.0)
    return s


def test_the_live_shape_reads_open_between_the_two_angles_without_the_record():
    """Premise, the 2026-12-10 shape: NGC 7331 has stopped (its own -18), the
    Sun is between -18 and -12, and M37's own window (rig angle) is still
    open by the clock. The shared predicate answers open, and the ladder's
    candidates are NGC 7331 (re-resolved to tomorrow, so not dropped; its dusk
    start only makes it WAITING) and not M37 (still set aside)."""
    _dusk, dawn, stop = _times()
    s = _rig_session(stop)
    now = stop + 18.0
    assert stop < now < dawn
    assert schedule.dark_enough(SITE_DICT, RIG_ANGLE, now)
    assert window_open(s, SITE_DICT, RIG_ANGLE, now) is True
    from astrodeck.events import night_key
    picked = resume_arm_mod.recentre_candidates(
        s, night_key(now), list(s.plan.targets), site=SITE_DICT,
        twilight_deg=RIG_ANGLE, now=now)
    assert [t.name for t in picked] == ["NGC 7331"], \
        "the ladder would re-centre on the target whose dawn stop just fired"


async def test_the_live_shape_dawn_stop_then_tick_commands_no_goto(rig):
    h, _warms, clock = rig
    _dusk, _dawn, stop = _times()
    saved = _dawn_stopped_session(h, clock, at=stop + 5.0,
                                  session=_rig_session(stop))
    assert saved.owed() > 0 and saved.auto_resume is True
    started: list = []

    class _Engine:
        running = False
        paused = False

        def start(self, *a, **k):
            started.append(a)

    mount = h.devices["telescope"]
    arm = ResumeArm(_Engine(), h, clock=lambda: clock["t"])
    clock["t"] = stop + 18.0
    await arm.tick()
    assert mount.calls == [], f"the mount was commanded: {mount.calls}"
    assert started == [], "a run was started into the dawn"
    assert arm.hold is not None and "not dark enough" in arm.hold["reason"], \
        arm.hold


async def test_the_live_shape_dawn_stop_does_not_hold_the_cooler(rig,
                                                                 bus_lines):
    h, warms, clock = rig
    _dusk, _dawn, stop = _times()
    _dawn_stopped_session(h, clock, at=stop + 5.0, session=_rig_session(stop))
    clock["t"] = stop + 12.0
    assert resume_arm_mod.resume_expected_tonight(h, stop + 12.0) is None
    await SequenceEngine(h)._wind_down(park=False, warm=True)
    assert warms == [{"source": "wind-down"}]
    assert not [m for lv, m, _s in bus_lines if "setpoint" in m]
