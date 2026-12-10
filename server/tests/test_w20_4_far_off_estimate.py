# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A far-off first centring error carries a coarse polar estimate (#1448).

``goto_and_center`` also returns the first attempt's separation (arcmin) and
the seconds since the field was last solved, only when the first error is far
off and the last solve was of this field. The resume ladder turns the pair into
words (``align.polar_drift.polar_error_words``) and adds them to the far-off
warning and the holds. No pair, no estimate words: today's words.

MUTANTS: the hub not returning the pair; the arm not using it.
"""
from __future__ import annotations

import time

from _simhub import sim_hub  # noqa: F401 (fixtures)
from test_850_hub_sync_refused import DEC, FAR_DEC, FAR_RA, RA  # noqa: F401
from test_w18_2_followups import _use_sequence  # noqa: F401
from test_w13_2_resume_set_target import (M31, _dark_clock, _said,  # noqa: F401
                                          _session, _target, rig)

from astrodeck.sequence.resume_arm import (FAR_OFF_POLE_WORDS,
                                           REFUSED_SYNC_RECENTRE_WORDS)
from astrodeck.sequence.session import session_store

SEVERAL = "at least several degrees"


async def test_the_hub_returns_the_separation_and_the_time_since_the_solve(
        sim_hub, monkeypatch):
    """The last solve was of this field 300 s ago and the first solve now is
    2.5 degrees off: the result carries both, and the separation is the
    first error. With no earlier solve it carries the separation alone."""
    _use_sequence(monkeypatch, (FAR_RA, FAR_DEC), (RA, DEC))
    sim_hub._solved_pointing = (RA, DEC, time.time() - 300.0)

    result = await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)

    assert result["first_error_far_off"] is True, result
    assert 149.0 < result["first_error_arcmin"] < 151.0, result
    assert 299.0 < result["seconds_since_field_solved"] < 330.0, result

    _use_sequence(monkeypatch, (FAR_RA, FAR_DEC), (RA, DEC))
    sim_hub._solved_pointing = None
    result = await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)
    assert "first_error_arcmin" in result, result
    assert "seconds_since_field_solved" not in result, result


async def test_the_ladder_words_the_estimate_into_the_far_off_lines(
        rig, monkeypatch):
    """With both numbers the warning and the sync hold carry the estimate
    words (no digit in them); without them, today's words alone."""
    t = _dark_clock(rig.hub.site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))
    answer = {"extra": {"first_error_arcmin": 500.0 / 60.0,
                        "seconds_since_field_solved": 300.0}}

    async def goto(ra, dec, **kwargs):
        return {"centered": False, "error_arcmin": 150.0, "attempts": 1,
                "sync_refused": True, "rotation": None,
                "first_error_far_off": True, **answer["extra"]}

    monkeypatch.setattr(rig.hub, "goto_and_center", goto)

    await rig.tick_at(t)

    reason = rig.arm.hold["reason"]
    assert reason.startswith(f"{REFUSED_SYNC_RECENTRE_WORDS}; "
                             f"{FAR_OFF_POLE_WORDS}; "), reason
    assert SEVERAL in reason, reason
    assert any(SEVERAL in m for m in _said(rig, FAR_OFF_POLE_WORDS, "warning"))

    answer["extra"] = {}
    rig.arm._retry_at = 0.0
    await rig.tick_at(t + 700.0)
    assert rig.arm.hold["reason"] == (
        f"{REFUSED_SYNC_RECENTRE_WORDS}; {FAR_OFF_POLE_WORDS}")
