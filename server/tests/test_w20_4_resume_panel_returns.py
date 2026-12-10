# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Auto-resume does not end the night while a panel is only waiting out its
centring set-aside (#1434).

WHAT WAS WRONG. ``ResumeArm._recover`` ended the night's attempts when every
candidate had set below its floor. ``recentre_candidates`` leaves a panel out
while a centring set-aside stands, so a mosaic night with one panel set aside
for a failed centring (still high, due back in 45 minutes) and every other
panel set read as "all set": the latch ended the night at once and the panel
was never tried again, although the set-aside expires by time alone (#534).

WHAT IT DOES NOW. That shape holds on the ordinary retry with its own words and
sets no latch; the first retry after the set-aside's expiry sees the panel as a
candidate and starts. A set-aside that does not expire (a group record) and a
night with no such panel end as before.

THE CLOCKS. The cases pin the arm's clock to an instant found by sampling the
sky by hand (``test_w13_2_resume_set_target``); nothing reads the wall clock.
The site is the simulator's, not anybody's rig.

MUTANT: the ``_a_centring_set_aside_holds_a_panel`` branch removed from
``_recover``, which tests only the candidates again.
"""
from __future__ import annotations

from _simhub import sim_hub  # noqa: F401 (the fixture `rig` asks for it)
from test_w13_2_resume_set_target import (  # noqa: F401
    M31, SET_MANY, SET_ONE, _find, _said, _session, _setting_floor, _target,
    rig)

from astrodeck.events import night_key
from astrodeck.sequence.group_rules import CENTRING, SET_ASIDE_EXPIRY_S
from astrodeck.sequence.resume_arm import PANEL_RETURNS_WORDS
from astrodeck.sequence.session import session_store


def _setup(rig, kind, ts_ago):
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _setting_floor(site, *M31, t)}
        if _setting_floor(site, *M31, t) is not None else None))
    set_target = _target("t-set", "Veil", *M31, floor=found["floor"])
    # No floor: it is above nothing it must clear, so once its set-aside is
    # over it is a candidate that can run.
    panel = _target("t-panel", "Waiting", *M31)
    session = _session([set_target, panel])
    session.note_set_aside(panel.id, "centring failed",
                           night=night_key(t), kind=kind, ts=t - ts_ago)
    session_store.save(session)
    return t


async def test_a_panel_waiting_out_its_set_aside_does_not_end_the_night(rig):
    """The mixed shape: the set target is the only candidate, the panel is
    out for 20 minutes more. The arm holds with a retry time, says nothing of
    ending the attempts, and then starts once the set-aside has expired."""
    t = _setup(rig, CENTRING, 1200.0)

    await rig.tick_at(t)

    assert not _said(rig, SET_ONE) and not _said(rig, SET_MANY), rig.lines
    hold = rig.arm.hold
    assert hold is not None and hold["reason"] == PANEL_RETURNS_WORDS, hold
    assert hold["retry_at"] is not None, hold
    assert rig.arm._ended_tonight is None
    assert rig.starts == [], rig.starts

    # The engine's start is recorded, not run, so the session stays dormant
    # and every tick after the first start starts it again: only the first
    # start matters. None before the set-aside has expired.
    freed = t - 1200.0 + SET_ASIDE_EXPIRY_S
    await rig.tick_through(t, freed - t - 60.0)
    assert rig.starts == [], rig.starts

    await rig.tick_through(freed + 60.0, 700.0)
    assert rig.starts and set(rig.starts) == {"s-w13-2"}, rig.starts
    assert not _said(rig, SET_ONE) and not _said(rig, SET_MANY)


async def test_a_set_aside_that_never_expires_still_ends_the_night(rig):
    """Control: a group record never expires, so the panel is out for the
    night and the arm ends the attempts as before."""
    t = _setup(rig, "group", 1200.0)

    await rig.tick_at(t)

    assert _said(rig, SET_ONE, "warning"), rig.lines
    assert rig.arm.hold["retry_at"] is None
    assert rig.starts == []
