# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The resume arm and what it can still reach tonight (#1454, #1455) and an
arm that is weeks older than the server that finds it (#1448).

#1454. ``end_of_tonight`` anchored a target's ``max_run_min`` at NOW, so a
target never yet attempted ended tonight at now + its cap and read as
"set" when it came back above its floor a minute after. ``resolve_window``'s
ruling (#164) is that an unattempted target has no cap yet.

#1455. A target below its floor that is still RISING and does not reach the
floor before dawn was "not set", so the arm retried every ten minutes to dawn
and the wind-down held the camera cold for a resume that could not come. One
question, ``floor_outlook``, is asked by the arm, ``spent_tonight`` and the
note: the attempts end, the camera may warm, and the words say the target does
not reach its floor tonight, not that it set. The note's "again" is for a
falling target only.

#1448. An arm last written more than ``STALE_ARM_S`` before this server
started waits for the operator (a re-arm, or a run started by hand). An arm
touched after the server started, a fresh one, and one inside the week are
not held.

THE CLOCKS AND THE SITE are test_w13_2_resume_set_target.py's: a pinned clock
the case searches for, the made-up 40 N 74 W fixture site of ``_simhub``,
premises computed by hand from the sky. Nothing reads the wall clock except
``_born``, which the #1448 cases set from it, and nothing prints an altitude.

MUTANTS (each applied to a byte backup, restored and checked):

* ``end_of_tonight`` loses ``max_run_from=None``: the #1454 cases fail.
* ``floor_outlook`` never answers ``OUTLOOK_UNREACHED`` (answers None for a
  rising target): the #1455 cases fail.
* the note says "again" for every target: the #1455 note case fails.
* ``stale_arm`` always None: the #1448 hold case fails.
"""
from __future__ import annotations

import time

import pytest

from _simhub import sim_hub  # noqa: F401 (the fixture `rig` asks for it)
from test_w13_2_resume_set_target import (  # noqa: F401
    CIRCUMPOLAR_DEC, CIRCUMPOLAR_RAS, EAST, M31, SET_MANY, SET_ONE, TWILIGHT,
    _alts, _dark_clock, _dawn, _find, _held_floor, _moved, _returning_floor,
    _rising_floor, _said, _session, _setting_floor, _target,
    _unreached_floor, rig)

from astrodeck.sequence.resume_arm import (STALE_ARM_S, end_of_tonight,
                                           has_set_for_tonight, spent_tonight)
from astrodeck.sequence.session import session_store

#: What the three words of the new refusal carry.
NOT_REACHED_ONE = "does not reach its floor tonight"
NOT_REACHED_MANY = "reaches its floor tonight"


def _unreached(site, t):
    """``(ra, floor)`` of a circumpolar target that is rising at ``t`` and
    stays under ``floor`` until dawn, or None."""
    for ra in CIRCUMPOLAR_RAS:
        floor = _unreached_floor(site, ra, CIRCUMPOLAR_DEC, t)
        if floor is not None:
            return {"ra": ra, "floor": floor}
    return None


# ------------------------------------------------------------------- #1454

def test_a_capped_never_attempted_target_ends_tonight_at_dawn_not_at_its_cap(
        rig):
    """``end_of_tonight`` for a target with ``max_run_min`` and a start of
    "now" that has never been attempted is the dawn, not now + the cap.

    RED before the fix (observed): the answer was now + 20 minutes.
    """
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    target = _target("t-a", "Capped", *M31, floor=found["floor"],
                     max_run_min=20)

    assert end_of_tonight(target, site, TWILIGHT, t) == _dawn(site, t)


def test_a_capped_falling_target_that_comes_back_before_dawn_is_not_set(rig):
    """A target below its floor and falling, with a 20 minute cap, that
    climbs back over the floor 50 minutes or more on and before dawn: not
    set. With the cap anchored at now the search ended at now + 20 minutes,
    found nothing, and called it set, and the note said "does not reach its
    floor again tonight" for a target that does. (``spent_tonight`` is not
    asked here: the scheduler's gating drops a capped target by its own
    default anchor before the arm's question is reached.)

    RED before the fix (observed): ``has_set_for_tonight`` was True.
    """
    site = rig.hub.site

    def want(t):
        for ra in CIRCUMPOLAR_RAS:
            r = _returning_floor(site, ra, CIRCUMPOLAR_DEC, t)
            if r is not None and r[1] >= 5:
                return {"ra": ra, "floor": r[0]}
        return None

    t, found = _find(site, want)
    target = _target("t-a", "Cygnus", found["ra"], CIRCUMPOLAR_DEC,
                     floor=found["floor"], max_run_min=20)

    rig.clock["t"] = t
    assert has_set_for_tonight(target, site, TWILIGHT, t) is False
    assert rig.arm._floor_eta_note(target, found["floor"]).startswith(
        " (it reaches "), "the note finds the crossing before dawn"


# ------------------------------------------------------------------- #1455

async def test_a_rising_target_that_misses_its_floor_before_dawn_ends_the_night(
        rig):
    """Below its floor, RISING, and the floor is not reached before the night
    ends (sampled every ten minutes to dawn: every altitude stays under it).
    It cannot run tonight, so ``spent_tonight`` says so (the camera may warm),
    and the tick says so ONCE in words that do not claim it set, makes no
    attempt, and schedules no retry.

    RED before the fix (observed): ``spent_tonight`` False, and three
    "retrying in 10 min" lines in twenty minutes.
    """
    site = rig.hub.site
    t, found = _find(site, lambda t: _unreached(site, t))
    alts = _alts(site, found["ra"], CIRCUMPOLAR_DEC, t)
    assert alts[1] > alts[0] and max(alts) < found["floor"], "premise"
    target = _target("t-a", "Cygnus", found["ra"], CIRCUMPOLAR_DEC,
                     floor=found["floor"])
    session = _session([target])
    session_store.save(session)

    assert spent_tonight(session, site, TWILIGHT, t) is True
    assert has_set_for_tonight(target, site, TWILIGHT, t) is False

    await rig.tick_through(t, 20 * 60.0)

    said = _said(rig, NOT_REACHED_ONE, "warning")
    assert len(said) == 1, said
    assert said[0] == ("auto-resume: Cygnus does not reach its floor "
                       "tonight, so auto-resume stops trying until the next "
                       "night"), said
    assert not _said(rig, "has set") and not _said(rig, "have set")
    assert _held_floor(rig) == [] and not _said(rig, "retrying in")
    assert _moved(rig) == ([], [], []), _moved(rig)
    assert rig.arm.hold["retry_at"] is None, rig.arm.hold
    assert NOT_REACHED_ONE in rig.arm.hold["reason"], rig.arm.hold


async def test_a_set_target_beside_a_rising_one_that_misses_ends_the_night(
        rig):
    """One target has set and the other is rising and never reaches its
    floor: neither can run tonight, so the night ends, in words that name how
    many and which would have run next, without "set"."""
    site = rig.hub.site

    def want(t):
        a = _setting_floor(site, *M31, t)
        b = _unreached(site, t)
        return {"a": a, "b": b} if a is not None and b is not None else None

    t, found = _find(site, want)
    a = _target("t-a", "North", *M31, floor=found["a"])
    b = _target("t-b", "Cygnus", found["b"]["ra"], CIRCUMPOLAR_DEC,
                floor=found["b"]["floor"])
    session = _session([a, b])
    session_store.save(session)

    assert spent_tonight(session, site, TWILIGHT, t) is True

    await rig.tick_through(t, 20 * 60.0)

    said = _said(rig, NOT_REACHED_MANY, "warning")
    assert len(said) == 1, said
    assert "none of the 2 remaining targets" in said[0], said
    assert _held_floor(rig) == [] and not _said(rig, "retrying in")
    assert _moved(rig) == ([], [], []), _moved(rig)


async def test_control_a_rising_target_that_reaches_its_floor_keeps_trying(
        rig):
    """CONTROL (green before and after): a rising target that DOES reach its
    floor before dawn, beside one that does not, is not out of reach: the arm
    keeps its ten minute retry and says nothing about the night being over."""
    site = rig.hub.site

    def want(t):
        a = _rising_floor(site, *EAST, t)
        b = _unreached(site, t)
        return {"a": a, "b": b} if a is not None and b is not None else None

    t, found = _find(site, want)
    a = _target("t-a", "East", *EAST, floor=found["a"])
    b = _target("t-b", "Cygnus", found["b"]["ra"], CIRCUMPOLAR_DEC,
                floor=found["b"]["floor"])
    session = _session([a, b])
    session_store.save(session)

    assert spent_tonight(session, site, TWILIGHT, t) is False

    await rig.tick_through(t, 20 * 60.0)

    assert not _said(rig, NOT_REACHED_ONE) and not _said(rig, NOT_REACHED_MANY)
    assert rig.arm.hold["retry_at"] is not None, rig.arm.hold


def test_the_note_says_again_for_a_falling_target_only(rig):
    """The hold's note for a target that does not reach its floor: "again"
    for one that has been above it and is falling, plain "tonight" for one
    that is rising and has not been above it at all (#1455, N9).

    RED before the fix (observed): both said "again".
    """
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"set": _setting_floor(site, *M31, t), "up": _unreached(site, t)}
        if _setting_floor(site, *M31, t) is not None
        and _unreached(site, t) is not None else None))
    rig.clock["t"] = t
    falling = _target("t-a", "North", *M31, floor=found["set"])
    rising = _target("t-b", "Cygnus", found["up"]["ra"], CIRCUMPOLAR_DEC,
                     floor=found["up"]["floor"])

    down = rig.arm._floor_eta_note(falling, found["set"])
    up = rig.arm._floor_eta_note(rising, found["up"]["floor"])

    assert down == f" (it does not reach {found['set']:.0f} deg again tonight)"
    assert up == f" (it does not reach {found['up']['floor']:.0f} deg tonight)"


# ------------------------------------------------------------------- #1448

def _arm_for(rig, tag: str = "Veil"):
    session = _session([_target("t-a", tag, *M31)])
    session_store.save(session)
    return session


async def test_an_arm_older_than_the_server_by_a_week_waits_for_the_operator(
        rig):
    """A session armed and last written a month before this server started:
    no solve, no slew, no start, however many ticks; the hold says why in
    words, and one warning says it once.

    RED before the fix (observed): the first tick started the session.
    """
    site = rig.hub.site
    t = _dark_clock(site)
    _arm_for(rig)
    rig.arm._born = time.time() + 30 * 86400.0

    await rig.tick_at(t)
    await rig.tick_at(t + 60.0)

    assert _moved(rig) == ([], [], []), _moved(rig)
    said = _said(rig, "is NOT starting", "warning")
    assert len(said) == 1, said
    reason = rig.arm.hold["reason"]
    assert "armed 30 days before this server started" in reason, reason
    assert "arm the session again" in reason, reason
    assert rig.arm.hold["retry_at"] is None, rig.arm.hold


async def test_arming_the_session_again_confirms_a_stale_arm(rig):
    """The operator arms it again (any save of the session moves its
    ``updated_ts``): the next tick starts it."""
    site = rig.hub.site
    t = _dark_clock(site)
    session = _arm_for(rig)
    rig.arm._born = time.time() + 30 * 86400.0
    await rig.tick_at(t)
    assert rig.starts == [], _moved(rig)

    rig.arm._born = time.time() - 1.0         # the server started a moment ago
    session_store.save(session)
    await rig.tick_at(t + 60.0)

    assert rig.starts == ["s-w13-2"], _moved(rig)


@pytest.mark.parametrize("days", [0.0, 6.0])
async def test_control_an_arm_inside_the_week_is_not_held(rig, days):
    """CONTROL (green before and after): an arm written a moment or six days
    before the server started is resumed as ever, an unplanned boot
    included. Crash-resume is what the arm is for."""
    site = rig.hub.site
    t = _dark_clock(site)
    _arm_for(rig)
    rig.arm._born = time.time() + days * 86400.0
    assert days * 86400.0 < STALE_ARM_S

    await rig.tick_at(t)

    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert not _said(rig, "is NOT starting")
