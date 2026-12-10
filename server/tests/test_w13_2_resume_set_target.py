# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Auto-resume stops for a target that has set, names what it checked, and
does not go back out into the sky that just stopped the run (#1308).

WHAT HAPPENED (a real night, 0.3.49): a mosaic run stopped on a 45 minute
cloud hold and parked. Forty-four seconds later auto-resume unparked, slewed
and solved at the target, into the same cloud. Later the target set below its
start floor, and the ladder said "M31 3-1 is below its start floor; not
slewing yet - retrying in 10 min" fourteen times in 2 h 14 min, for a target
that could not come back above its floor that night. The line also named
panel 3-1 while the run had stopped on 2-1, so nobody could tell whether
every panel was below the floor or only the one named.

WHAT IT DOES NOW.

* A candidate is SET for tonight when it is below its start floor, falling,
  and does not climb back to the floor before tonight ends (the dawn that
  closes the dark window, or the target's own stop). When every candidate the
  resume could still run is set, ``_recover`` refuses in words before it
  touches a device, and ``tick`` says so once and makes no further attempt
  for that session that night. A target below its floor and RISING towards a
  floor it does reach before dawn keeps the ten minute retry and its words; one
  that is rising and does NOT reach it before dawn ends the attempts too, in
  words of its own (#1455, ``test_w18_2_resume_arm_reach.py``).
* One panel setting does not end the night while another can still run: the
  ladder re-centres on the panel that can.
* A refusal over several candidates says how many of them were below their
  floors, and the panel that would have run next.
* A run that ended ``unsafe`` (the engine's cause for the cloud hold limit)
  makes the first resume attempt wait RETRY_INTERVAL_S. No solve, no slew, no
  start before then. An ordinary stop keeps today's first-attempt timing.

THE CLOCKS. Every case pins the arm's clock and searches for the instant it
needs; each premise (below the floor, falling or rising, and whether it
returns before dawn) is computed here by sampling the target's altitude every
ten minutes to dawn, not by asking the code under test. Nothing depends on
the wall clock or the PC's time zone: the night key is read from the same
clock the arm reads.

THE SITE. 40 N 74 W from ``_simhub``, not anybody's rig. The assertion
messages carry no altitude, azimuth or hour angle.

MUTANTS (each applied to a byte backup of ``resume_arm.py``, restored and
sha256-checked):

* "rising and setting treated alike": ``has_set_for_tonight`` always
  False. The setting case retries every ten minutes.
* "no cloud-limit delay": the first attempt after an ``unsafe`` stop is made
  at once.
"""
from __future__ import annotations

import asyncio
import re
import time
from types import SimpleNamespace

import pytest

from _simhub import sim_hub  # noqa: F401 (fixture import)

from astrodeck.config import config_store
from astrodeck.sequence import SequenceEngine, schedule
from astrodeck.sequence.models import (ExposureStep, Schedule, SequencePlan,
                                       Target, TargetGroup)
from astrodeck.sequence.resume_arm import (CHECK_INTERVAL_S, RETRY_INTERVAL_S,
                                           ResumeArm)
from astrodeck.sequence.session import Session, session_store

#: Where the clock searches start. Any instant would do.
T0 = 1_700_000_000.0

TWILIGHT = -12.0

#: Ten minutes, the sampling step of every premise below.
STEP_S = 600.0

#: The words the set outcome carries, one target and several.
SET_ONE = "has set below its floor for tonight"
SET_MANY = "have set below their floors for tonight"

M31 = (0.7123, 41.2690)
EAST = (6.0, 30.0)


# ------------------------------------------------------------------ builders

def _target(tid: str, name: str, ra: float, dec: float, *, floor: float = 0.0,
            group: str | None = None, row: int | None = None,
            col: int | None = None, **window) -> Target:
    """``window`` is any other ``Schedule`` field (``start_mode``,
    ``stop_mode``, ``stop_time``)."""
    return Target(id=tid, name=name, ra_hours=ra, dec_deg=dec, center=False,
                  autofocus_first=False, mosaic_group=group, panel_row=row,
                  panel_col=col,
                  schedule=Schedule(min_altitude_deg=floor, **window),
                  steps=[ExposureStep(id=f"s-{tid}", filter="L",
                                      exposure_s=0.05, count=3)])


def _session(targets, groups=()) -> Session:
    plan = SequencePlan(name="w13-2", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        targets=list(targets), groups=list(groups))
    return Session(id="s-w13-2", name="w13-2", status="dormant", plan=plan,
                   auto_resume=True)


# ------------------------------------------------------------ the sky, by hand

def _dawn(site: dict, t: float) -> float:
    night = schedule.observing_night(site, TWILIGHT, t)
    assert night is not None, "premise: the fixture site has a night"
    return night[1]


def _alts(site: dict, ra: float, dec: float, t: float) -> list[float]:
    """The target's altitude every ten minutes from ``t`` to the dawn that
    ends the night ``t`` is in. Sampled by hand with ``target_altitude``, so
    a premise built on it does not ask the code under test."""
    lat, lon = schedule._lat_lon(site)
    dawn = _dawn(site, t)
    out, at = [], t
    while at <= dawn:
        out.append(schedule.target_altitude(ra, dec, lat, lon, at))
        at += STEP_S
    return out


def _dark_hours(site: dict, t: float) -> float:
    return (_dawn(site, t) - t) / 3600.0


def _dark_clock(site: dict, hours: float = 4.0) -> float:
    """A clock reading dark now with at least ``hours`` of night left."""
    for i in range(4 * 24 * 6):
        t = T0 + i * STEP_S
        if schedule.dark_enough(site, TWILIGHT, t) and (
                _dark_hours(site, t) >= hours):
            return t
    raise AssertionError("no dark clock reading in four days")


def _setting_floor(site: dict, ra: float, dec: float, t: float) -> float | None:
    """A floor a little above the target's altitude at ``t`` such that the
    target is falling and stays under it until dawn, or None."""
    alts = _alts(site, ra, dec, t)
    if len(alts) < 3 or not alts[1] < alts[0]:
        return None
    floor = float(int(alts[0]) + 3)
    if alts[0] < 10.0 or floor > 70.0:
        return None
    return floor if all(a < floor for a in alts) else None


def _rising_floor(site: dict, ra: float, dec: float, t: float) -> float | None:
    """A floor above the target's altitude at ``t`` that it is rising towards
    and reaches no sooner than an hour on, and before dawn, or None."""
    alts = _alts(site, ra, dec, t)
    if len(alts) < 12 or not alts[1] > alts[0]:
        return None
    floor = float(int(alts[6]) + 1)
    if alts[0] < 10.0 or floor > 70.0 or max(alts) < floor + 1.0:
        return None
    first = next(i for i, a in enumerate(alts) if a >= floor)
    return floor if first >= 6 and alts[0] < floor else None


#: Right ascensions the circumpolar searches below try, at +70 deg: at the
#: fixture site that target never sets, so it has a lower culmination inside
#: a long night, which is what makes it fall and come back.
CIRCUMPOLAR_DEC = 70.0
CIRCUMPOLAR_RAS = tuple(float(h) for h in range(0, 24))


def _hhmm(ts: float) -> str:
    """Local ``HH:MM`` at ``ts``, the form ``Schedule.stop_time`` takes."""
    return time.strftime("%H:%M", time.localtime(ts))


def _returning_floor(site: dict, ra: float, dec: float, t: float
                     ) -> tuple[float, int] | None:
    """``(floor, k)``: a floor a little above the target's altitude at ``t``,
    the target falling now, and the first ten-minute sample at or above that
    floor (with a margin, for the altitude the arm rounds) being sample
    ``k``, at least five on, before dawn. None when there is none."""
    alts = _alts(site, ra, dec, t)
    if len(alts) < 8 or not alts[1] < alts[0] or alts[0] < 10.0:
        return None
    floor = float(int(alts[0]) + 3)
    if floor > 55.0:
        return None
    k = next((i for i, a in enumerate(alts) if i >= 2 and a >= floor + 0.2),
             None)
    if k is None or k < 5 or alts[k - 1] > floor - 0.1:
        return None
    return floor, k


def _unreached_floor(site: dict, ra: float, dec: float, t: float
                     ) -> float | None:
    """A floor above every altitude the target reaches from ``t`` to dawn,
    the target RISING now, or None. At most 55 deg: the target peaks at 60
    over the day, and a floor above that is dropped as never rising."""
    alts = _alts(site, ra, dec, t)
    if len(alts) < 8 or not alts[1] > alts[0] or alts[0] < 10.0:
        return None
    floor = float(int(max(alts)) + 3)
    return floor if floor <= 55.0 else None


def _find(site: dict, want) -> tuple[float, dict]:
    """The first clock reading, dark with three hours of night left, for
    which ``want(t)`` answers a dict of what it found, not None."""
    for i in range(4 * 24 * 6):
        t = T0 + i * STEP_S
        if not (schedule.dark_enough(site, TWILIGHT, t)
                and _dark_hours(site, t) >= 3.0):
            continue
        found = want(t)
        if found is not None:
            return t, found
    raise AssertionError("no clock reading in four days has the sky this "
                         "case needs")


# ------------------------------------------------------------------- harness

@pytest.fixture
def rig(sim_hub, monkeypatch, bus_lines):
    """The simulator hub, a real ``SequenceEngine`` and a real ``ResumeArm``
    on a pinned clock, with the ladder's moves and the engine's start
    recorded, the slew-limit gate passing and focus trusted.

    ``gotos`` holds each re-centre, ``solves`` each blind solve, ``starts``
    each ``engine.start``; ``lines`` is every ``bus.log`` line."""
    from astrodeck.devices import fingerprint as _fp
    monkeypatch.setattr(_fp, "verdict",
                        lambda **kw: _fp.Verdict(focus_trusted=True))
    monkeypatch.setattr(config_store.cfg().safety, "twilight_deg", TWILIGHT)
    gotos: list[tuple[float, float]] = []
    solves: list[float] = []
    starts: list[str] = []

    async def goto(ra, dec, **kwargs):
        gotos.append((ra, dec))
        return {"centered": True, "error_arcmin": 0.2, "attempts": 1,
                "rotation": None}

    async def solve(*args, **kwargs):
        solves.append(kwargs.get("exposure_s", 0.0))
        return {}

    monkeypatch.setattr(sim_hub, "goto_and_center", goto)
    monkeypatch.setattr(sim_hub, "solve_and_sync", solve)
    engine = SequenceEngine(sim_hub)

    async def limits_pass(target, *, cfg=None, plan=None, projected=True):
        return None

    def start(plan, *, session=None, tracking=None, operator=True,
              **kwargs):
        starts.append(session.id)

    monkeypatch.setattr(engine, "check_slew_limits", limits_pass)
    monkeypatch.setattr(engine, "start", start)
    clock = {"t": T0}
    arm = ResumeArm(engine, sim_hub, clock=lambda: clock["t"])

    async def tick_at(t: float) -> None:
        clock["t"] = t
        await arm.tick()

    async def tick_through(t0: float, span_s: float) -> None:
        at = t0
        while at <= t0 + span_s:
            await tick_at(at)
            at += CHECK_INTERVAL_S

    return SimpleNamespace(hub=sim_hub, engine=engine, arm=arm, gotos=gotos,
                           solves=solves, starts=starts, lines=bus_lines,
                           clock=clock, tick_at=tick_at,
                           tick_through=tick_through)


def _moved(rig) -> tuple:
    """Everything the ladder does to the rig."""
    return (list(rig.solves), list(rig.gotos), list(rig.starts))


def _said(rig, needle: str, level: str | None = None) -> list[str]:
    return [m for lv, m, _s in rig.lines
            if needle in m and (level is None or lv == level)]


def _held_floor(rig) -> list[str]:
    return [m for lv, m, _s in rig.lines
            if lv == "warning" and m.startswith("auto-resume held:")
            and "is below its start floor" in m]


# ------------------------------------------- (1) a setting target ends the night

def test_the_premise_helpers_tell_setting_from_rising(sim_hub):
    """Control for the cases below: the sky searches find a clock where a
    target is setting under its floor and one where it is rising towards
    it, and the two differ in whether it comes back by dawn. A premise
    that could not tell them apart would make every case here vacuous."""
    site = sim_hub.site
    t, found = _find(site, lambda t: (
        {"a": _setting_floor(site, *M31, t), "b": _rising_floor(site, *EAST, t)}
        if _setting_floor(site, *M31, t) is not None
        and _rising_floor(site, *EAST, t) is not None else None))
    setting = _alts(site, *M31, t)
    rising = _alts(site, *EAST, t)
    assert setting[1] < setting[0] and max(setting) < found["a"]
    assert rising[1] > rising[0] and max(rising) >= found["b"]


async def test_a_setting_target_below_its_floor_ends_the_attempts(rig):
    """One target, below its start floor, falling, and it does not climb back
    before dawn. Across two hours of one-minute ticks the arm says once that
    it has set below its floor for tonight, and makes no attempt: no solve,
    no slew, no start, and no "retrying in 10 min" line. The hold carries the
    same words and promises no retry.

    RED under mutant "rising and setting treated alike" (``has_set_for_tonight``
    always False), which retries every ten minutes (observed verbatim):

            assert len(said) == 1, said
        E   AssertionError: []
        E   assert 0 == 1
        E    +  where 0 = len([])
    """
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    assert _dark_hours(site, t) >= 3.0, "premise: two hours of night to wait"
    target = _target("t-a", "Veil", *M31, floor=found["floor"])
    session_store.save(_session([target]))

    await rig.tick_through(t, 2 * 3600.0)

    said = _said(rig, SET_ONE, "warning")
    assert len(said) == 1, said
    assert "Veil" in said[0], said
    assert not _held_floor(rig), _held_floor(rig)
    assert not _said(rig, "retrying in"), _said(rig, "retrying in")
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None and SET_ONE in hold["reason"], hold
    assert hold["retry_at"] is None, hold
    assert hold["session_id"] == "s-w13-2", hold


async def test_the_set_lines_carry_no_altitude_azimuth_or_hour_angle(rig):
    """Words only (a viewer reads the log ring and the hold). No digit
    stands in the line outside the target's name, and none of the words of a
    site-derived figure. The count in the several-target line is a count of
    targets, not an angle."""
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    target = _target("t-a", "Veil", *M31, floor=found["floor"])
    session_store.save(_session([target]))

    await rig.tick_at(t)

    line = _said(rig, SET_ONE)[0]
    stripped = line.replace("Veil", "")
    assert not re.search(r"\d", stripped), line
    assert not re.search(r"\b(deg|degrees|azimuth|altitude|hour angle)\b",
                         stripped, re.I), line
    reason = rig.arm.hold["reason"]
    assert not re.search(r"\d", reason.replace("Veil", "")), reason
    assert "site_detail" not in rig.arm.hold, rig.arm.hold


async def test_a_rising_target_below_its_floor_keeps_the_ten_minute_retry(rig):
    """The same hold with the target RISING towards a floor it reaches in
    well over fifty minutes: today's behaviour and today's words, a retry
    every ten minutes, and nothing about having set.

    RED under a mutant that reads every target below its floor as set (the
    ``has_set_for_tonight`` test constant True): the first tick ends the
    night and the retries never come (observed verbatim):

            assert len(held) == 4, held
        E   AssertionError: []
        E   assert 0 == 4
    """
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _rising_floor(site, *EAST, t)}
        if _rising_floor(site, *EAST, t) is not None else None))
    target = _target("t-a", "Lyra", *EAST, floor=found["floor"])
    session_store.save(_session([target]))

    await rig.tick_through(t, 30 * 60.0)

    held = _held_floor(rig)
    assert len(held) == 4, held
    dash = chr(0x2014)          # the line's own separator, an em dash
    assert all(m == f"auto-resume held: Lyra is below its start floor; not "
                    f"slewing yet {dash} retrying in 10 min"
               for m in held), held
    assert not _said(rig, "has set"), _said(rig, "has set")
    assert rig.gotos == [] and rig.starts == [], _moved(rig)
    assert len(rig.solves) == 4, "today's ladder solves in place first"
    hold = rig.arm.hold
    assert hold["reason"] == "Lyra is below its start floor; not slewing yet"
    assert hold["retry_at"] is not None, hold


# -------------------------------- (2) a mosaic: what was checked, who runs next

def _panels(site, t, floors):
    group = TargetGroup(id="g-m31", name="M31 mosaic", order="grid",
                        rotate=False, geometry={"rows": 1, "cols": 2})
    a = _target("p-1-1", "M31 1-1", *M31, floor=floors[0], group=group.id,
                row=0, col=0)
    b = _target("p-1-2", "M31 1-2", M31[0] + 0.06, M31[1], floor=floors[1],
                group=group.id, row=0, col=1)
    return group, a, b


async def test_one_panel_set_does_not_end_the_night_while_another_can_run(rig):
    """Panel 1-1's floor is above where the panel stands and it is falling:
    it has set. Panel 1-2's floor is well below the sky: it can run. The
    ladder re-centres on 1-2 and starts the run; nothing says the night is
    over and nothing is latched.

    RED under a mutant that ends the night when ANY candidate has set (the
    ``all`` made ``any``): the arm stops at 1-1 and never re-centres (observed
    verbatim):

            assert rig.gotos == [(b.ra_hours, b.dec_deg)], rig.gotos
        E   AssertionError: []
        E   assert [] == [(0.7723, 41.269)]
    """
    site = rig.hub.site

    def want(t):
        floor = _setting_floor(site, *M31, t)
        alts = _alts(site, *M31, t)
        if floor is None or alts[0] < 12.0:
            return None
        return {"set": floor, "high": float(int(alts[0]) - 8)}

    t, found = _find(site, want)
    group, a, b = _panels(site, t, (found["set"], found["high"]))
    session_store.save(_session([a, b], groups=[group]))

    await rig.tick_at(t)

    assert rig.gotos == [(b.ra_hours, b.dec_deg)], rig.gotos
    assert rig.starts == ["s-w13-2"], rig.starts
    assert not _said(rig, "has set") and not _said(rig, "have set")
    assert rig.arm.hold is None, rig.arm.hold


async def test_every_panel_set_ends_the_attempts_and_names_the_count(rig):
    """Both panels below their floors, falling, neither back by dawn. One
    line names how many were checked and the panel that would have run next,
    and across two hours nothing is solved, slewed or started.

    RED under the constant-False mutant, which retries every ten minutes
    (observed verbatim):

            assert len(said) == 1, said
        E   AssertionError: []
        E   assert 0 == 1
    """
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    group, a, b = _panels(site, t, (found["floor"], found["floor"]))
    session_store.save(_session([a, b], groups=[group]))

    await rig.tick_through(t, 2 * 3600.0)

    said = _said(rig, SET_MANY, "warning")
    assert len(said) == 1, said
    assert "all 2 remaining targets" in said[0], said
    assert "M31 1-1" in said[0], said
    assert _moved(rig) == ([], [], []), _moved(rig)
    assert not _held_floor(rig) and not _said(rig, "retrying in")
    assert SET_MANY in rig.arm.hold["reason"], rig.arm.hold


async def test_a_set_panel_beside_a_rising_one_keeps_trying_and_says_how_many(
        rig):
    """Panel A has set; panel B is below its floor and rising towards it, an
    hour out. The night is not over (B can come back), so the arm keeps the
    ten minute retry, and its line names the panel that would run next and
    how many of the remaining targets are below their floors."""
    site = rig.hub.site

    def want(t):
        a = _setting_floor(site, *M31, t)
        b = _rising_floor(site, *EAST, t)
        return {"a": a, "b": b} if a is not None and b is not None else None

    t, found = _find(site, want)
    a = _target("t-a", "North", *M31, floor=found["a"])
    b = _target("t-b", "East", *EAST, floor=found["b"])
    session_store.save(_session([a, b]))

    await rig.tick_through(t, 20 * 60.0)

    held = _held_floor(rig)
    assert len(held) == 3, held
    assert all("2 of 2 remaining targets are below their floors" in m
               for m in held), held
    assert not _said(rig, "has set") and not _said(rig, "have set")
    assert rig.gotos == [] and rig.starts == [], _moved(rig)
    assert rig.arm.hold["retry_at"] is not None, rig.arm.hold


async def test_the_end_of_tonight_is_said_once_and_a_new_revision_is_heard(
        rig):
    """The latch is the session on this night at this revision: a session
    saved again (the operator changed the plan) is looked at again, and says
    again, once; nothing is attempted in between."""
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    target = _target("t-a", "Veil", *M31, floor=found["floor"])
    s = _session([target])
    session_store.save(s)

    await rig.tick_through(t, 10 * 60.0)
    assert len(_said(rig, SET_ONE)) == 1, _said(rig, SET_ONE)

    fresh = session_store.load(s.id)
    fresh.updated_ts = fresh.updated_ts + 1.0
    session_store.save(fresh)
    await rig.tick_through(t + 11 * 60.0, 10 * 60.0)

    assert len(_said(rig, SET_ONE)) == 2, _said(rig, SET_ONE)
    assert _moved(rig) == ([], [], []), _moved(rig)


async def test_a_set_night_ends_at_info_when_the_window_closes(rig):
    """At dawn the line is the info one every "nothing to shoot tonight"
    night ends with, never the error that says auto-resume gave up."""
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    target = _target("t-a", "Veil", *M31, floor=found["floor"])
    session_store.save(_session([target]))
    await rig.tick_at(t)
    assert _said(rig, SET_ONE), "premise: the night was ended"

    after_dawn = _dawn(site, t) + 1800.0
    assert not schedule.dark_enough(site, TWILIGHT, after_dawn), "premise"
    await rig.tick_at(after_dawn)

    assert not [m for lv, m, _s in rig.lines if lv == "error"], rig.lines
    assert len(_said(rig, "set aside for the night", "info")) == 1, rig.lines
    assert _moved(rig) == ([], [], []), _moved(rig)


# ------------------------------------- (3) a cloud-limit stop does not unpark

async def _run_then_stop(rig, t: float, *, end_reason: str,
                         kind: str | None = None) -> float:
    """Let the arm see a run, then end it the way the engine ends one, stamp
    the armed session's stored stop record the way the engine's finalize does
    (``kind`` for an ``unsafe`` one, the time ten seconds after ``t``), and
    return the clock of the first tick that sees it idle."""
    task = asyncio.get_running_loop().create_future()
    rig.engine._task = task         # ``running`` reads the run's task
    await rig.tick_at(t)
    assert rig.engine.running, "premise: the run is live"
    task.set_result(None)
    if end_reason == "unsafe":
        rig.engine._set_state(state="aborted", end_reason="unsafe",
                              detail="cloud hold exceeded 45 min - parking",
                              schedule=None, session=None)
    else:
        rig.engine._set_state(state="complete", end_reason=end_reason,
                              schedule=None, session=None)
    armed = session_store.armed()
    assert armed is not None, "premise: a session is armed"
    armed.note_stop(end_reason, kind, t + 10.0)
    session_store.save(armed)
    assert not rig.engine.running, "premise: the run is over"
    return t + CHECK_INTERVAL_S


async def test_a_cloud_limit_stop_makes_no_move_before_the_retry_interval(rig):
    """The run stopped ``unsafe`` (the cloud hold limit's cause, read from
    the session's stored stop record, never from a log line). The
    first attempt waits RETRY_INTERVAL_S from the tick that saw the stop: no
    blind solve, no re-centre, no start at one minute, none one second before
    the interval, and the attempt is made at the interval.

    A clear-sky verdict was NOT chosen over the interval: the arm's only
    sky reader is ``resume_veto``, which is the weather service when there
    is one and None otherwise, and a run that has just held 45 minutes under
    frames that said cloud is evidence the verdict is not to be trusted
    over.

    RED under mutant "no cloud-limit delay" (``NO_WAIT_STOP_KINDS`` widened
    to the cloud hold, or ``_unsafe_stop_until`` returning None), which
    solves, slews and starts at once (observed verbatim):

            assert _moved(rig) == ([], [], []), _moved(rig)
        E   AssertionError: ([12.0], [(0.7123, 41.269)], ['s-w13-2'])
        E   assert ([12.0], [(0...., ['s-w13-2']) == ([], [], [])
    """
    site = rig.hub.site
    t = _dark_clock(site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))

    seen = await _run_then_stop(rig, t, end_reason="unsafe",
                                kind="cloud_hold")
    await rig.tick_at(seen)
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None and hold["retry_at"] == seen + RETRY_INTERVAL_S
    assert "waits" in hold["reason"], hold
    assert not re.search(r"\d", hold["reason"]), hold

    await rig.tick_at(seen + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(seen + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert rig.gotos == [(M31[0], M31[1])], rig.gotos


@pytest.mark.parametrize("reason", ["incomplete", "dawn_cutoff", "quality"])
async def test_an_ordinary_stop_keeps_the_first_attempt_timing(rig, reason):
    """Any other end keeps today's timing: the tick that sees the engine
    idle makes the attempt, with no waiting line."""
    site = rig.hub.site
    t = _dark_clock(site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))

    seen = await _run_then_stop(rig, t, end_reason=reason)
    await rig.tick_at(seen)

    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert rig.gotos == [(M31[0], M31[1])], rig.gotos
    assert not _said(rig, "waits"), _said(rig, "waits")


async def test_an_engine_state_alone_is_not_a_stop_to_wait_out(rig):
    """An engine whose state says ``unsafe`` with no stop record on the armed
    session is not a stop to wait out: the arm reads the engine's word only
    for a run it watched (#1354), and it watched none here."""
    site = rig.hub.site
    t = _dark_clock(site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))
    rig.engine._set_state(state="aborted", end_reason="unsafe",
                          detail="cloud hold exceeded 45 min - parking",
                          schedule=None, session=None)

    await rig.tick_at(t)

    assert rig.starts == ["s-w13-2"], _moved(rig)


async def test_the_delay_does_not_survive_the_next_run(rig):
    """After the wait, an attempt, and a later ordinary stop, the second stop
    is judged on its own cause: the first one's ``unsafe`` does not delay it."""
    site = rig.hub.site
    t = _dark_clock(site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))
    seen = await _run_then_stop(rig, t, end_reason="unsafe",
                                kind="cloud_hold")
    assert rig.arm._watched is None, "premise: no idle tick before the run"
    await rig.tick_at(seen)
    assert rig.arm._watched == (None, seen), rig.arm._watched
    assert rig.starts == [], _moved(rig)
    await rig.tick_at(seen + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)

    seen2 = await _run_then_stop(rig, seen + RETRY_INTERVAL_S + 60.0,
                                 end_reason="incomplete")
    await rig.tick_at(seen2)

    assert rig.starts == ["s-w13-2", "s-w13-2"], _moved(rig)


# ------------- (4) the three conditions of "set" are each needed, one by one

async def test_a_rising_target_that_misses_its_floor_before_dawn_ends_the_night(
        rig):
    """Below its floor, RISING, and the floor is not reached before the night
    ends (sampled every ten minutes to dawn: every altitude stays under it).
    It has not set, so the words "has set" would be wrong, but it cannot run
    tonight either, so (#1455) the arm says so once, in words that name what
    is true of it, and makes no attempt: no ten minute retry.

    This was ``..._is_not_set`` and pinned the retry; the expectation is
    turned round on purpose.

    RED under mutant "a rising target is never out of reach"
    (``floor_outlook`` answering None where it answered ``OUTLOOK_UNREACHED``),
    which keeps the ten minute retries: the first assertion on the line said
    fails.
    """
    site = rig.hub.site

    def want(t):
        for ra in CIRCUMPOLAR_RAS:
            floor = _unreached_floor(site, ra, CIRCUMPOLAR_DEC, t)
            if floor is not None:
                return {"ra": ra, "floor": floor}
        return None

    t, found = _find(site, want)
    alts = _alts(site, found["ra"], CIRCUMPOLAR_DEC, t)
    assert alts[1] > alts[0] and max(alts) < found["floor"], "premise"
    target = _target("t-a", "Cygnus", found["ra"], CIRCUMPOLAR_DEC,
                     floor=found["floor"])
    session_store.save(_session([target]))

    await rig.tick_through(t, 20 * 60.0)

    said = _said(rig, "does not reach its floor tonight", "warning")
    assert len(said) == 1, said
    assert not _held_floor(rig) and not _said(rig, "retrying in")
    assert not _said(rig, "has set") and not _said(rig, "have set")
    assert rig.gotos == [] and rig.starts == [], _moved(rig)
    assert rig.arm.hold["retry_at"] is None, rig.arm.hold


async def test_a_falling_target_that_comes_back_before_dawn_is_not_set(rig):
    """A circumpolar target below its floor and falling towards its lower
    culmination, which then climbs back above the floor before the night
    ends (sampled by hand; the crossing is sample ``k``). It is not set: the
    ten minute retry goes on with today's words, and at the retry the clock
    reaches the crossing the ladder goes on to its next step, re-centres on
    the target and starts the run.

    RED under mutant "no return test" (``return schedule._time_to_gate(...)
    is None`` made ``return True or ...``), which calls it set and ends the
    night at the first tick (observed verbatim):

            assert len(held) == k, held
        E   AssertionError: []
        E   assert 0 == 59
    """
    site = rig.hub.site

    def want(t):
        for ra in CIRCUMPOLAR_RAS:
            found = _returning_floor(site, ra, CIRCUMPOLAR_DEC, t)
            if found is not None:
                return {"ra": ra, "floor": found[0], "k": found[1]}
        return None

    t, found = _find(site, want)
    k = found["k"]
    alts = _alts(site, found["ra"], CIRCUMPOLAR_DEC, t)
    assert alts[1] < alts[0] < found["floor"], "premise: below and falling"
    assert alts[k] > found["floor"] > max(alts[:k]), "premise: back at k"
    target = _target("t-a", "Cygnus", found["ra"], CIRCUMPOLAR_DEC,
                     floor=found["floor"])
    session_store.save(_session([target]))

    await rig.tick_through(t, k * STEP_S)

    held = _held_floor(rig)
    assert len(held) == k, held
    assert not _said(rig, "has set") and not _said(rig, "have set")
    assert rig.arm.hold is None, rig.arm.hold
    assert rig.gotos == [(found["ra"], CIRCUMPOLAR_DEC)], rig.gotos
    assert rig.starts == ["s-w13-2"], rig.starts


async def test_a_target_whose_own_stop_comes_before_its_return_is_set(rig):
    """The window of a target that began at dusk and stops at a clock time
    twenty-five minutes on. Below its floor and falling, and the sampled
    altitude is back above the floor only well after that stop (and before
    dawn). Dawn alone would call it "back tonight"; the target's own stop
    ends its night first, so it has set, and nothing is attempted.

    The window was open at dusk with the target above its floor, so the
    scheduler's own gating does not drop it as never rising (premise:
    ``gating_status`` says waiting).

    RED under mutant "own stop ignored" (``end`` kept at dawn, the ``own_stop``
    clamp removed), which retries instead (observed verbatim):

            assert len(said) == 1, said
        E   AssertionError: []
        E   assert 0 == 1
    """
    site = rig.hub.site
    lat, lon = schedule._lat_lon(site)

    def want(t):
        dusk = schedule.observing_night(site, TWILIGHT, t)[0]
        for ra in CIRCUMPOLAR_RAS:
            found = _returning_floor(site, ra, CIRCUMPOLAR_DEC, t)
            if (found is not None and found[1] >= 7 and
                    schedule.target_altitude(ra, CIRCUMPOLAR_DEC, lat, lon,
                                             dusk) >= found[0] + 0.5):
                return {"ra": ra, "floor": found[0]}
        return None

    t, found = _find(site, want)
    target = _target("t-a", "Cygnus", found["ra"], CIRCUMPOLAR_DEC,
                     floor=found["floor"], start_mode="dusk",
                     stop_mode="time", stop_time=_hhmm(t + 1500.0))
    stop = schedule.resolve_window(target.schedule, site, TWILIGHT, t)[1]
    assert t + 1200.0 < stop < t + 1800.0, "premise: the target's own stop"
    state = schedule.gating_status(target, site, TWILIGHT, t)["state"]
    assert state == "waiting", f"premise: not dropped by the gating: {state}"
    session_store.save(_session([target]))

    await rig.tick_through(t, 10 * 60.0)

    said = _said(rig, SET_ONE, "warning")
    assert len(said) == 1, said
    assert not _held_floor(rig), _held_floor(rig)
    assert _moved(rig) == ([], [], []), _moved(rig)
