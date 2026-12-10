# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1467: a light far under the run's own earlier lights in star light is
refused as sky, and two of them open the cloud state, instead of waiting for
the absolute verdict (or the guider) to notice.

Sixteen narrowband lights shot through thickening cloud were accepted over
fifteen minutes on the rig: every one still read "clear (200 bright stars)",
because the star detector stops at 200 and a rich field keeps returning the
same 200 stars while their light falls. The frame's own median star flux
(``info["star_flux_median"]``) falls with it, and so does the star count of a
sparse field. `sequence/transparency.py` compares both with the run's accepted
frames of the same target, filter and exposure.

The first block is the pure statistic. The second runs the real frame loop on
the clocked simulator (tests/_group_harness.py), with ``hub.capture``'s result
carrying the numbers a real preview puts there. The clear-sky controls (few
stars, low flux, in the narrowband shape) are green before the change and after
it: they pin that the new gate is relative.

Named mutant (the frame loop stops handing `_check_quality` the key, so no
light is ever judged): RED on
``test_the_loop_refuses_lights_far_under_the_runs_own_and_opens_the_cloud_state``.
"""
from __future__ import annotations

import pytest

import astrodeck.sequence.engine as engine_mod
from astrodeck.hub import Hub
from astrodeck.sequence import SequencePlan
from astrodeck.sequence.engine import SequenceEngine
from astrodeck.sequence.session import session_store

from _group_harness import (  # noqa: F401
    Night, group_hub, group_store, single)

CLEAR = {"cloudy": False, "score": 0.1,
         "reason": "clear (200 bright stars, 18x noise)"}


def _info(stars: int, flux: float | None, cloud=CLEAR) -> dict:
    info: dict = {"stars": stars, "hfr": 2.4}
    if flux is not None:
        info["star_flux_median"] = flux
    if cloud is not None:
        info["cloud"] = dict(cloud)
    return info


def _seeded(stars: int, flux: float | None, n: int = 6):
    from astrodeck.sequence import transparency as tr
    base = tr.TransparencyBaseline()
    for _ in range(n):
        base.add("k", _info(stars, flux))
    return base


# ------------------------------------------------------------- the statistic

def test_a_rich_field_with_its_star_count_on_the_cap_is_judged_on_flux():
    """Count 200 before and after (the detector's cap); only the light fell."""
    base = _seeded(200, 30000.0)
    low = base.judge("k", _info(200, 15000.0))
    assert low is not None and low.low is True
    assert low.flux_ratio == pytest.approx(0.5)
    assert low.count_ratio is None, "a count on the cap says nothing"
    assert "median star flux 50%" in low.reason
    ok = base.judge("k", _info(200, 28000.0))
    assert ok is not None and ok.low is False


def test_a_sparse_field_is_judged_on_count_and_its_rising_flux_is_not_a_clear_sign():
    """The faintest stars drop out first, so the median flux of the survivors
    rises (1.23 of clear at transparency 0.6 in the calibration): flux says
    nothing good, and the count of 48 against 100 refuses the frame."""
    base = _seeded(100, 4000.0)
    low = base.judge("k", _info(48, 4900.0))
    assert low is not None and low.low is True
    assert low.count_ratio == pytest.approx(0.48)
    assert "48 stars against a baseline of 100" in low.reason
    ok = base.judge("k", _info(92, 4100.0))
    assert ok is not None and ok.low is False


def test_a_clear_narrowband_field_with_few_stars_and_low_flux_is_never_low():
    """THE CONTROL the issue names: Ha starts with the fewest stars. Against
    its own baseline a clear frame (scatter of a few percent) is not low, and a
    field too thin to count (under 30 stars) is only judged on flux."""
    base = _seeded(42, 900.0)
    for stars, flux in ((42, 900.0), (39, 870.0), (45, 940.0), (36, 830.0)):
        v = base.judge("k", _info(stars, flux))
        assert v is not None and v.low is False, (stars, flux, v)
    thin = _seeded(14, 500.0)
    v = thin.judge("k", _info(9, 520.0))
    assert v is not None and v.low is False and v.count_ratio is None


def test_the_first_frames_of_a_key_are_its_baseline_not_its_verdict():
    from astrodeck.sequence import transparency as tr
    base = tr.TransparencyBaseline()
    for _ in range(3):
        base.add("k", _info(200, 30000.0))
        assert base.judge("k", _info(200, 1000.0)) is None
    base.add("k", _info(200, 30000.0))
    assert base.judge("k", _info(200, 1000.0)).low is True
    assert tr.MIN_WINDOW == 4


def test_a_frame_nobody_measured_is_not_a_frame_with_no_stars():
    """No ``cloud`` block (a stretched frame, a blackout slot): no verdict, and
    it does not join the reference either."""
    base = _seeded(200, 30000.0)
    assert base.judge("k", _info(0, None, cloud=None)) is None
    n = len(base._count["k"])
    base.add("k", _info(0, None, cloud=None))
    assert len(base._count["k"]) == n


def test_keys_do_not_share_a_baseline():
    base = _seeded(200, 30000.0)
    assert base.judge("other", _info(200, 100.0)) is None


def test_the_reference_stays_with_the_sky_a_slow_decline_started_from():
    """A median would follow a fall down; the high percentile does not. The
    window holds the early clear frames, so a frame at 0.52 is still low after
    twenty accepted frames that eased from 1.0 to 0.72 (against their median
    it would be 0.61, not low; the bar is 0.60 since the 2026-12-09 replay)."""
    from astrodeck.sequence import transparency as tr
    base = tr.TransparencyBaseline()
    for k in range(20):
        base.add("k", _info(200, 30000.0 * (1.0 - 0.015 * k)))
    assert base.judge("k", _info(200, 30000.0 * 0.52)).low is True


# ------------------------------------------------------- the real frame loop

def _plan(*, filters=("Ha",), count: int = 14) -> SequencePlan:
    return SequencePlan(
        name="t1467", targets=[single("Alpha", filters=filters, count=count)],
        guide=False, max_guide_rms=0, dither_every=0, autofocus_every=0,
        meridian_flip=False, park_when_done=False,
        warm_cooler_when_done=False, count_mode="accepted",
        max_consecutive_rejects=3)


async def _night(hub, monkeypatch, light_info):
    """Run the plan with ``hub.capture``'s result for the n-th light (1-based)
    carrying ``light_info(n)``. Returns the night and its ledger frames."""
    night = Night(hub, monkeypatch, stars=lambda t, f: 200)
    inner = hub.capture
    shots = {"n": 0}

    async def capture(*a, **kw):
        result = await inner(*a, **kw)
        if str(kw.get("frame_type", "Light")).lower() == "light":
            shots["n"] += 1
            result.update(light_info(shots["n"]))
        return result

    monkeypatch.setattr(hub, "capture", capture)
    try:
        night.done = await night.run(_plan(), wall_s=60.0)
    finally:
        await night.close()
    assert night.done, night.trace[-3:]
    return night, list(session_store.load(night.session_id).frames)


async def test_the_loop_refuses_lights_far_under_the_runs_own_and_opens_the_cloud_state(
        group_hub, group_store, monkeypatch):
    """THE PIN. Eight clear lights, then three at 45 percent of their star
    light with every absolute number still clear (200 stars, a clear score):
    all three are refused as transparency, and the debounced state, which the
    absolute verdict never moved, reads cloudy."""
    def light_info(n):
        flux = 30000.0 if n <= 8 else 13500.0
        return {"stars": 200, "star_flux_median": flux, "cloud": dict(CLEAR)}

    night, frames = await _night(group_hub, monkeypatch, light_info)
    verdicts = [(f.auto_accepted, f.reject_reason) for f in frames]
    assert verdicts == [(True, None)] * 8 + [(False, "transparency")] * 3, verdicts
    assert night.said("Rejected: transparency low against this filter's own")
    now = night.clock.time()
    assert night.engine._clouds.cloudy(now) is True, \
        night.engine._clouds.describe(now)
    assert any("sky verdict: cloudy" in m for m in night.said("sky verdict"))


async def test_clear_narrowband_lights_with_few_stars_are_all_kept(
        group_hub, group_store, monkeypatch):
    """CONTROL, green before and after: the whole night is a thin Ha field
    (25 stars, a low flux) with the same scatter a clear sky has, and nothing
    is refused or called cloudy."""
    fluxes = [420.0, 405.0, 435.0, 410.0, 398.0, 428.0, 415.0, 402.0,
              430.0, 412.0, 408.0, 425.0, 400.0, 418.0]

    def light_info(n):
        return {"stars": 25 + (n % 3), "star_flux_median": fluxes[(n - 1) % 14],
                "cloud": dict(CLEAR)}

    night, frames = await _night(group_hub, monkeypatch, light_info)
    assert len(frames) == 14
    assert all(f.auto_accepted and f.reject_reason is None for f in frames), \
        [(f.auto_accepted, f.reject_reason) for f in frames]
    assert night.engine._clouds.cloudy(night.clock.time()) is not True


async def test_a_light_the_preview_could_not_judge_is_not_refused_as_a_thin_one(
        group_hub, group_store, monkeypatch):
    """CONTROL: the later lights carry no cloud block (a stretched frame), so
    they are not judged, and are kept as they always were."""
    def light_info(n):
        if n <= 8:
            return {"stars": 200, "star_flux_median": 30000.0,
                    "cloud": dict(CLEAR)}
        return {"stars": 0, "star_flux_median": 100.0}

    night, frames = await _night(group_hub, monkeypatch, light_info)
    assert all(f.auto_accepted for f in frames), \
        [(f.auto_accepted, f.reject_reason) for f in frames]


def test_a_direct_quality_check_without_the_frame_loops_key_is_unchanged():
    """No key, no judgement: every direct ``_check_quality(info)`` call in the
    suite, and the calibration paths, read exactly what they read before."""
    eng = SequenceEngine(Hub())
    for _ in range(6):
        assert eng._check_quality(_info(200, 30000.0)) is True
    assert eng._check_quality(_info(200, 100.0)) is True
    assert eng._last_transparency is None


def test_refused_lights_never_become_the_reference():
    """Thirty lights at 45 percent after five clear ones: every one is refused,
    the last as surely as the first. Were a refused frame folded into the
    reference, the twentieth would pull it down to the cloud it was refused
    for and the rest would pass."""
    eng = SequenceEngine(Hub())
    eng._frame_transparency_key = ("alpha", "Ha", 30.0, None, None)
    for _ in range(5):
        assert eng._check_quality(_info(200, 30000.0)) is True
    results = [eng._check_quality(_info(200, 13500.0)) for _ in range(30)]
    assert results == [False] * 30
    assert eng._reject_reason == engine_mod.REJECT_TRANSPARENCY


def test_the_reject_reads_as_sky_to_the_night_stop():
    assert engine_mod.REJECT_TRANSPARENCY in engine_mod._REJECT_CLOUDLIKE
    assert engine_mod.REJECT_TRANSPARENCY in engine_mod._REJECT_WORDS
