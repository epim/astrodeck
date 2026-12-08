# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""``spent_tonight`` and the resume tick agree on a night that has ended
(#1352).

WHAT HAPPENED. Since #1308 the resume arm ends a night when every target it
could still run has set below its start floor and cannot come back before
dawn. ``spent_tonight`` (what the end-of-run wind-down asks before it warms
the camera) did not ask that question: a set target is still a candidate in
``recentre_candidates``, so the session read as "about to resume" and the
cooler was held until dawn for a run the arm had refused.

THE FIX. ``spent_tonight`` asks the arm's own question, the module-level
``every_candidate_has_set``. The first test drives ``spent_tonight`` and
``ResumeArm.tick`` on one session and one clock and asserts they agree.

THE ONE SHAPE WHERE THEY DO NOT AGREE ON PURPOSE is a set target beside a
panel that is only waiting out a centring set-aside: the arm ends the night
(its all-set latch reads ``recentre_candidates``, which leaves the waiting
panel out; that is #1434), while ``spent_tonight`` keeps the cooler for a
panel that is due back. It is therefore NOT among the shapes of the agreement
test; its own case below pins ``spent_tonight`` at today's answer, False.

THE CLOCKS. The agreement test searches a pinned clock (``_find``) and ticks
the arm at it; the pure cases use the middle of the night of 2026-06-15 at a
40 N 105 W site, not anybody's rig. Nothing reads the wall clock.

MUTANTS (named in the work order for #1352): the all-set branch of
``spent_tonight`` removed; ``all`` made ``any``; the centring set-aside
condition removed.
"""
from __future__ import annotations

import pytest

from _simhub import sim_hub  # noqa: F401 (the fixture `rig` asks for it)
from test_w13_2_resume_set_target import (  # noqa: F401
    M31, EAST, SET_MANY, SET_ONE, TWILIGHT, _find, _rising_floor, _said,
    _session, _setting_floor, _target, rig)

from astrodeck.events import night_key
from astrodeck.sequence import schedule
from astrodeck.sequence.group_rules import CENTRING
from astrodeck.sequence.models import (ExposureStep, Schedule, SequencePlan,
                                       Target)
from astrodeck.sequence.resume_arm import spent_tonight
from astrodeck.sequence.session import Session, session_store

SITE = {"latitude": 40.0, "longitude": -105.0, "is_default": False}
JUNE_NOON = 1_781_524_800.0        # 2026-06-15 12:00 UTC (05:00 local)
_MID_CACHE: float | None = None


def _mid() -> float:
    """The middle of the night that follows JUNE_NOON at SITE. Computed on
    first use by a test, never at import: a module-level call to
    ``schedule.observing_night`` is what
    test_w13_no_module_level_config_reach.py forbids (#675)."""
    global _MID_CACHE
    if _MID_CACHE is None:
        dusk, dawn = schedule.observing_night(SITE, TWILIGHT, JUNE_NOON)
        _MID_CACHE = (dusk + dawn) / 2
    return _MID_CACHE


# ------------------------------------------- spent_tonight and the tick agree

@pytest.mark.parametrize("shape, ends", [
    ("one target has set", True),
    ("one target is rising", False),
    ("a set target beside a rising one", False),
    ("two targets have set", True),
])
async def test_spent_tonight_and_the_tick_agree(rig, shape, ends):
    """The same session at the same clock: ``spent_tonight`` is True exactly
    when the tick says the night is over. The shape "a set target beside a
    panel waiting out a centring set-aside" is deliberately not here: the arm
    ends the night for it and ``spent_tonight`` holds the cooler (#1434)."""
    site = rig.hub.site

    def want(t):
        setting = _setting_floor(site, *M31, t)
        rising = _rising_floor(site, *EAST, t)
        if setting is None or rising is None:
            return None
        return {"setting": setting, "rising": rising}

    t, found = _find(site, want)
    set_a = _target("t-a", "North", *M31, floor=found["setting"])
    set_b = _target("t-b", "South", *M31, floor=found["setting"])
    rises = _target("t-c", "East", *EAST, floor=found["rising"])
    targets = {
        "one target has set": [set_a],
        "one target is rising": [rises],
        "a set target beside a rising one": [set_a, rises],
        "two targets have set": [set_a, set_b],
    }[shape]
    session = _session(targets)
    session_store.save(session)

    spent = spent_tonight(session, site, TWILIGHT, t)
    await rig.tick_at(t)
    ended = bool(_said(rig, SET_ONE) or _said(rig, SET_MANY))

    assert ended is ends, (shape, ended)
    assert spent is ended, (shape, spent, ended)


# --------------------------------------------------------------- pure cases

def _light(name: str, ra: float, floor: float, **kw) -> Target:
    return Target(name=name, ra_hours=ra, dec_deg=30.0,
                  schedule=Schedule(min_altitude_deg=floor),
                  steps=[ExposureStep(filter="L", exposure_s=60, count=2)],
                  **kw)


def _high(name: str = "Waiting panel") -> Target:
    """A target above 30 degrees all night at SITE, with no floor."""
    return Target(name=name, ra_hours=12.0, dec_deg=80.0,
                  steps=[ExposureStep(filter="L", exposure_s=60, count=2)])


def _armed(targets) -> Session:
    return Session(name="Mosaic", created_ts=1.0, updated_ts=1.0,
                   status="dormant", auto_resume=True,
                   plan=SequencePlan(name="Mosaic", targets=list(targets)))


@pytest.mark.parametrize("targets, spent", [
    ([("Set", 13.0, 40.0)], True),
    ([("Set", 13.0, 40.0), ("Also set", 14.0, 50.0)], True),
    ([("Rising", 0.0, 40.0)], False),
    ([("Set", 13.0, 40.0), ("Rising", 0.0, 40.0)], False),
    ([("Set", 13.0, 40.0), ("Above its floor", 13.0, 20.0)], False),
    ([("No floor", 13.0, 0.0)], False),
])
def test_the_pure_cases(targets, spent):
    """A session is spent when its every candidate has set: below the floor
    its plan asks for, falling, and not back at it before dawn. One that can
    still run, a target rising towards its floor, above it, or with no floor,
    keeps the session unspent."""
    session = _armed([_light(*spec) for spec in targets])
    assert spent_tonight(session, SITE, TWILIGHT, _mid()) is spent


def test_an_unset_site_is_not_spent():
    """Nobody can say a target has set where nobody can say where the site
    is (#121): the answer is today's, not spent."""
    session = _armed([_light("Set", 13.0, 40.0)])
    assert spent_tonight(session, None, TWILIGHT, _mid()) is False


# ----------------------------- a panel waiting out its centring set-aside

@pytest.mark.parametrize("record, with_set_target, ts_ago, spent", [
    # The ruling: the panel comes back in 35 minutes, whatever the set
    # target beside it has done. Today's answer, kept.
    (CENTRING, True, 600.0, False),
    # A group record never expires: the panel is out for the night.
    ("group", True, 600.0, True),
    # Past its 45 minutes at the clock, the panel is a candidate again, above
    # its (absent) floor, so it can run.
    (CENTRING, True, 3000.0, False),
    # The panel alone: the existing expiring-set-aside branch, unchanged.
    (CENTRING, False, 600.0, False),
])
def test_a_panel_waiting_out_its_centring_set_aside_keeps_the_session_unspent(
        record, with_set_target, ts_ago, spent):
    """A set target and a high panel; the panel carries a record. While the
    record is a centring set-aside that has not expired, the candidates at
    the clock are the set target alone, so the all-set answer alone would
    call the session spent and the camera would warm under a panel that is
    due back. ``spent_tonight`` keeps the cooler (False). A record that
    never expires, or one already past its 45 minutes, is a different night.
    """
    panel = _high()
    targets = ([_light("Set", 13.0, 40.0)] if with_set_target else []) + [panel]
    session = _armed(targets)
    session.note_set_aside(panel.id, "held for 6 passes in a row",
                           night=night_key(_mid()), kind=record, ts=_mid() - ts_ago)
    assert spent_tonight(session, SITE, TWILIGHT, _mid()) is spent
