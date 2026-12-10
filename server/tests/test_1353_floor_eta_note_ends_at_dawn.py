# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The start-floor hold's ETA note ends at dawn (#1353).

WHAT HAPPENED. ``ResumeArm._floor_eta_note`` searched a whole sidereal day for
the moment a target below its start floor reaches it. For a target that is
setting, the first crossing in a day is the NEXT evening's rise, so the
operator's ``site_detail`` read "it reaches 40 deg in about 15.2 h", a start
the night will not allow. A target that rises only after dawn read the same
way.

THE FIX. The search stops where tonight ends (``end_of_tonight``: the dawn
that closes the dark window or the target's own stop, whichever is first, as
``has_set_for_tonight`` asks), and a search that finds nothing says so:
"it does not reach N deg again tonight" ("tonight" alone for a target that is
still rising, #1455). The note is still site-derived: it
goes to ``site_detail`` and never into the hold's words or the log line.

THE CLOCKS AND THE SITE. 40 N 105 W, not anybody's rig; the clock is the
middle of the night of 2026-06-15, pinned in the arm. Only the own-stop case
reads the PC's time zone, and it writes and reads the same local ``HH:MM``.

MUTANTS (named in the work order for #1353): the stop passed as None again;
the target's own stop dropped from ``end_of_tonight``; the words dropped; the
bound set to now; the note moved into the hold's reason.
"""
from __future__ import annotations

import re
import time
from types import SimpleNamespace

import pytest

from _simhub import sim_hub  # noqa: F401 (the fixture `rig` asks for it)
from test_w13_2_resume_set_target import (  # noqa: F401
    EAST, M31, _find, _held_floor, _moved, _rising_floor, _session,
    _setting_floor, _target, rig)

from astrodeck.config import config_store
from astrodeck.sequence import schedule
from astrodeck.sequence.models import ExposureStep, Schedule, Target
from astrodeck.sequence.resume_arm import ResumeArm
from astrodeck.sequence.session import session_store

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
        dusk, dawn = schedule.observing_night(SITE, -12.0, JUNE_NOON)
        _MID_CACHE = (dusk + dawn) / 2
    return _MID_CACHE


def _hhmm(ts: float) -> str:
    """Local ``HH:MM`` at ``ts``, the form ``Schedule.stop_time`` takes."""
    return time.strftime("%H:%M", time.localtime(ts))


def _arm(site=SITE) -> ResumeArm:
    return ResumeArm(engine=None, hub=SimpleNamespace(site=site),
                     clock=lambda: _mid())


def _target_at(ra: float, floor: float, **window) -> Target:
    return Target(name="x", ra_hours=ra, dec_deg=30.0,
                  schedule=Schedule(min_altitude_deg=floor, **window),
                  steps=[ExposureStep(filter="L", exposure_s=60, count=2)])


@pytest.fixture(autouse=True)
def _twilight(monkeypatch):
    monkeypatch.setattr(config_store.cfg().safety, "twilight_deg", -12.0)


def test_a_setting_target_does_not_quote_tomorrows_rise():
    note = _arm()._floor_eta_note(_target_at(13.0, 40.0), 40.0)
    assert note == " (it does not reach 40 deg again tonight)"


def test_a_target_that_rises_after_dawn_does_not_quote_the_daytime_rise():
    note = _arm()._floor_eta_note(_target_at(0.0, 55.0), 55.0)
    # A RISING TARGET HAS NOT BEEN ABOVE ITS FLOOR TONIGHT: no "again" (#1455).
    assert note == " (it does not reach 55 deg tonight)"


def test_a_target_that_rises_tonight_keeps_its_time():
    """The control: a target that does reach its floor before dawn keeps the
    note it always had, minutes under ninety and hours above."""
    arm = _arm()
    assert (arm._floor_eta_note(_target_at(0.0, 40.0), 40.0)
            == " (it reaches 40 deg in about 2.3 h)")
    assert (arm._floor_eta_note(_target_at(23.0, 45.0), 45.0)
            == " (it reaches 45 deg in about 1.7 h)")


def test_a_target_whose_own_stop_comes_first_does_not_reach_its_floor():
    """The crossing is 2.3 h on and the target's own stop is one hour on, so
    tonight, for this target, ends before it climbs."""
    target = _target_at(0.0, 40.0, stop_mode="time",
                        stop_time=_hhmm(_mid() + 3600.0))
    stop = schedule.resolve_window(target.schedule, SITE, -12.0, _mid())[1]
    assert _mid() + 3000.0 < stop < _mid() + 3700.0, "premise: the target's own stop"
    # Rising towards a floor it would reach after its own stop: no "again"
    # (#1455).
    assert (_arm()._floor_eta_note(target, 40.0)
            == " (it does not reach 40 deg tonight)")


def test_no_site_gives_no_note():
    arm = _arm(site={"is_default": True})
    assert arm._floor_eta_note(_target_at(13.0, 40.0), 40.0) == ""


async def test_a_set_panel_beside_a_rising_one_says_so_in_site_detail_only(rig):
    """The mixed case through the ladder: panel North has set, East is
    rising towards its floor an hour out, so the arm keeps trying and its
    first refusal is North's. Its operator-only detail says North does not
    reach its floor again tonight; the hold's words and the log line carry no
    figure and none of that sentence."""
    site = rig.hub.site

    def want(t):
        a = _setting_floor(site, *M31, t)
        b = _rising_floor(site, *EAST, t)
        return {"a": a, "b": b} if a is not None and b is not None else None

    t, found = _find(site, want)
    a = _target("t-a", "North", *M31, floor=found["a"])
    b = _target("t-b", "East", *EAST, floor=found["b"])
    session_store.save(_session([a, b]))

    await rig.tick_at(t)

    detail = rig.arm.hold["site_detail"]
    assert detail.startswith("North is at "), detail
    assert "does not reach" in detail, detail
    assert "about" not in detail, detail
    held = _held_floor(rig)
    assert held, "premise: the arm held on the floor"
    words = [rig.arm.hold["reason"]] + held
    for text in words:
        bare = re.sub(r"2 of 2 remaining targets|retrying in 10 min",
                      "", text.replace("North", "").replace("East", ""))
        assert not re.search(r"\d", bare), text
        assert "does not reach" not in text, text
    assert _moved(rig)[1:] == ([], []), _moved(rig)


async def test_the_note_stays_out_of_the_words_for_a_single_target(rig):
    """One target rising towards its floor, so the hold's reason is the
    refusal's own words (with several candidates the arm rebuilds them from a
    count). Its detail keeps the time; the reason and the log line carry no
    figure of the site and no word of the note."""
    site = rig.hub.site
    t, found = _find(site, lambda t: (
        {"floor": _rising_floor(site, *EAST, t)}
        if _rising_floor(site, *EAST, t) is not None else None))
    session_store.save(_session([_target("t-a", "Lyra", *EAST,
                                         floor=found["floor"])]))

    await rig.tick_at(t)

    assert "it reaches" in rig.arm.hold["site_detail"], rig.arm.hold
    held = _held_floor(rig)
    assert held, "premise: the arm held on the floor"
    for text in [rig.arm.hold["reason"]] + held:
        bare = re.sub(r"retrying in 10 min", "", text.replace("Lyra", ""))
        assert not re.search(r"\d", bare), text
        assert "it reaches" not in text, text
