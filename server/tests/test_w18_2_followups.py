# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Three follow-ups to package 18.2 (#1448, #1454).

(a) The arm's gating anchored a target's ``max_run_min`` at the window start,
so a capped target the run had never attempted was dropped as ``never_rises``
or ``window_closed`` (#164: an unattempted target has no cap yet). A target
that already ran, and any target without a cap, is asked exactly as before.

(b) ``resume_expected_tonight`` named a stale arm (``stale_arm_days``) as the
session about to resume, so the wind-down held the cooler for a resume the
tick would not make.

(c) When the FIRST centring error of a resume is beyond any centring tolerance
(``CENTERING_FAR_OFF_ARCMIN``), ``goto_and_center`` says so with a flag and the
re-centre holds say in words that the mount may be far off the pole. Words
only: no figure of the pointing.

MUTANTS (byte backups, restored, checked):

* ``_gating_state`` ignores ``never_attempted``: (a) fails.
* ``resume_expected_tonight`` drops its stale check: (b) fails.
* the hub never sets ``first_error_far_off``: the (c) hub cases fail; the arm
  appends nothing: the (c) hold case fails.
"""
from __future__ import annotations

import re
import time

import pytest

from _simhub import sim_hub  # noqa: F401 (the fixtures ask for it)
from test_850_hub_sync_refused import (DEC, FAR_DEC, FAR_RA, RA,  # noqa: F401
                                       _failing_sync, _use_solver)
from test_w13_2_resume_set_target import (M31, TWILIGHT, _dark_clock, _find,
                                          _moved, _rising_floor, _said,
                                          _session, _target, rig)

import astrodeck.sequence.resume_arm as resume_arm_module
from astrodeck.devices.base import SyncRefused
from astrodeck.events import night_key
from astrodeck.sequence.resume_arm import (FAR_OFF_POLE_WORDS,
                                           REFUSED_SYNC_RECENTRE_WORDS,
                                           _gating_state, recentre_candidates,
                                           resume_expected_tonight)
from astrodeck.sequence.session import SessionFrame, session_store
from astrodeck.solve.base import SolveResult


# ---------------------------------------------------------------------- (a)

def _capped_rising(rig):
    """``(t, target)``: a target below its floor and rising towards a floor
    it reaches an hour or more on, with a 20 minute cap."""
    site = rig.hub.site
    from test_w13_2_resume_set_target import EAST
    t, found = _find(site, lambda t: (
        {"floor": _rising_floor(site, *EAST, t)}
        if _rising_floor(site, *EAST, t) is not None else None))
    return t, _target("t-a", "East", *EAST, floor=found["floor"],
                      max_run_min=20)


def test_a_capped_target_never_attempted_is_not_dropped_by_the_arms_gating(
        rig):
    """Asked as never attempted, a capped target below its floor WAITS (the
    window is the night's); asked as today, its cap from the window start
    leaves it "never_rises". Through ``recentre_candidates`` a session with
    no frame of it keeps it, and a session that has a frame of it drops it,
    today's behaviour exactly.

    RED before the fix (observed): the unattempted session had no candidate.
    """
    site = rig.hub.site
    t, target = _capped_rising(rig)

    assert _gating_state(target, site, TWILIGHT, t) == "never_rises", (
        "premise: the cap from the window start rules it out")
    assert _gating_state(target, site, TWILIGHT, t,
                         never_attempted=True) == "waiting"

    night = night_key(t)
    fresh = _session([target])
    assert [c.id for c in recentre_candidates(
        fresh, night, site=site, twilight_deg=TWILIGHT, now=t)] == ["t-a"]

    ran = _session([target])
    ran.frames.append(SessionFrame(target_id="t-a", step_id="s-t-a",
                                   ts=t - 3600.0, night=night))
    assert recentre_candidates(
        ran, night, site=site, twilight_deg=TWILIGHT, now=t) == []


# ---------------------------------------------------------------------- (b)

def test_a_stale_arm_is_not_the_resume_expected_tonight(rig, monkeypatch):
    """The wind-down asks ``resume_expected_tonight`` before it warms the
    camera. An arm last written a month before the server started is held
    for the operator by the tick, so it is not expected; the same session
    inside the week is.

    RED before the fix (observed): the stale session was returned.
    """
    t = _dark_clock(rig.hub.site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))

    monkeypatch.setattr(resume_arm_module, "SERVER_STARTED",
                        time.time() + 6 * 86400.0)
    assert resume_expected_tonight(rig.hub, t) is not None, (
        "control: inside the week it is expected")

    monkeypatch.setattr(resume_arm_module, "SERVER_STARTED",
                        time.time() + 30 * 86400.0)
    assert resume_expected_tonight(rig.hub, t) is None


# ---------------------------------------------------------------------- (c)

class _SequenceSolver:
    """A solver that finds the field at each place in turn, then the last."""
    name = "Sequence"

    def __init__(self, places):
        self.places = list(places)

    async def solve(self, fits_path, *, ra_hint=None, dec_hint=None,
                    fov_deg_hint=None):
        ra, dec = self.places.pop(0) if len(self.places) > 1 else self.places[0]
        return SolveResult(True, ra_hours=ra, dec_deg=dec,
                           pixel_scale_arcsec=1.55, message="seq")


def _use_sequence(monkeypatch, *places):
    import astrodeck.providers as providers_module
    solver = _SequenceSolver(places)
    monkeypatch.setattr(providers_module, "pick_solver", lambda hub: solver)


async def test_a_far_off_first_centring_error_is_flagged_by_the_hub(
        sim_hub, monkeypatch):
    """The first solve is 2.5 degrees off, the second is on target: centred,
    and the result carries ``first_error_far_off`` (a flag, no figure).
    A first error of 6 arcmin carries no such key.

    RED before the fix (observed): ``KeyError: 'first_error_far_off'``.
    """
    _use_sequence(monkeypatch, (FAR_RA, FAR_DEC), (RA, DEC))
    far = await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)
    assert far["centered"] is True and far["attempts"] == 2, far
    assert far["first_error_far_off"] is True, far

    _use_sequence(monkeypatch, (RA, round(DEC + 0.1, 4)), (RA, DEC))
    near = await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)
    assert near["centered"] is True, near
    assert "first_error_far_off" not in near, near


async def test_a_refused_sync_far_off_target_carries_the_flag(
        sim_hub, monkeypatch):
    """The refused-sync return (the 2.5 degree field of the #850 cases)
    carries the flag too: it is the hold the arm words."""
    tel = sim_hub.devices["telescope"]
    _use_solver(monkeypatch, FAR_RA, FAR_DEC)
    _failing_sync(tel, monkeypatch)

    result = await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)

    assert result["sync_refused"] is True and result["attempts"] == 1, result
    assert result["first_error_far_off"] is True, result


async def test_the_re_centre_hold_says_the_mount_may_be_far_off_the_pole(
        rig, monkeypatch):
    """A re-centre that the mount refused after a far-off first error holds
    with the sync words AND the polar-alignment words; the words carry no
    digit, and a warning says it once. The same refusal without the flag
    holds in today's words only.

    RED before the fix (observed): the hold read the sync words alone.
    """
    site = rig.hub.site
    t = _dark_clock(site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))
    flag = {"on": True}

    async def goto(ra, dec, **kwargs):
        return {"centered": False, "error_arcmin": 150.0, "attempts": 1,
                "sync_refused": True, "rotation": None,
                **({"first_error_far_off": True} if flag["on"] else {})}

    monkeypatch.setattr(rig.hub, "goto_and_center", goto)

    await rig.tick_at(t)

    reason = rig.arm.hold["reason"]
    assert reason == f"{REFUSED_SYNC_RECENTRE_WORDS}; {FAR_OFF_POLE_WORDS}", (
        reason)
    assert "polar alignment" in reason and "far off the pole" in reason
    assert not re.search(r"\d", FAR_OFF_POLE_WORDS), FAR_OFF_POLE_WORDS
    warned = [m for m in _said(rig, FAR_OFF_POLE_WORDS, "warning")
              if m == f"auto-resume: {FAR_OFF_POLE_WORDS}"]
    assert len(warned) == 1, warned
    assert rig.starts == [], _moved(rig)

    # CONTROL (green before and after): no flag, today's words only.
    flag["on"] = False
    rig.arm._retry_at = 0.0
    await rig.tick_at(t + 700.0)
    assert rig.arm.hold["reason"] == REFUSED_SYNC_RECENTRE_WORDS, (
        rig.arm.hold["reason"])
