# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1373: a pixel-only guider's frames are not recorded as within the ceiling.

A guider that reports pixels with no arcsecond scale has only a floor (0.1
arcsec per pixel times the pixel RMS). A floor can prove a frame is over the
ceiling and can never prove it is within it, so the ledger keeps a third word,
"not_judged_in_arcsec", for a judged verdict that is not exact. A pixel runaway
whose floor is already over the ceiling stays "over_ceiling", and fewer samples
than GUIDE_MIN_SAMPLES stay "unjudged" whatever the unit.

Pure unit tests: no clock, no engine night, no native wheel. The end-to-end
ledger word of a real night is pinned in test_w14_4_guide_scale.py.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from astrodeck.sequence.engine import GuideVerdict, guide_verdict

CEILING = 3.0


def _stats(*, ra: float, samples: int = 4, is_arcsec: bool = False,
           image_scale: float = 0.0, rms_total: float = 1.0):
    recent = [{"t": float(t), "ra": ra, "dec": 0.0}
              for t in range(1, samples + 1)]
    return SimpleNamespace(recent=recent, is_arcsec=is_arcsec,
                           image_scale=image_scale, rms_total=rms_total)


def test_a_pixel_frame_under_the_floor_is_not_judged_in_arcsec():
    v = guide_verdict(_stats(ra=1.0), 0.0, 10.0, CEILING)
    assert v.exact is False and v.judged is True and v.over is False
    assert v.word == "not_judged_in_arcsec"
    assert v.figure is None


def test_a_pixel_figure_with_no_sample_list_is_the_same():
    stats = SimpleNamespace(recent=[], is_arcsec=False, image_scale=0.0,
                            rms_total=1.0)
    v = guide_verdict(stats, 0.0, 10.0, CEILING)
    assert v.exact is False and v.samples == 0 and v.judged is True
    assert v.word == "not_judged_in_arcsec"


def test_a_pixel_runaway_is_still_over_the_ceiling():
    v = guide_verdict(_stats(ra=60.0), 0.0, 10.0, CEILING)
    assert v.exact is False and v.over is True
    assert v.word == "over_ceiling"


def test_an_arcsec_guider_keeps_within_ceiling():
    v = guide_verdict(_stats(ra=1.0, is_arcsec=True), 0.0, 10.0, CEILING)
    assert v.word == "within_ceiling"
    assert v.figure == pytest.approx(1.0)


def test_a_pixel_guider_that_publishes_a_scale_is_exact():
    v = guide_verdict(_stats(ra=0.5, image_scale=3.0), 0.0, 10.0, CEILING)
    assert v.exact is True
    assert v.figure == pytest.approx(1.5)
    assert v.word == "within_ceiling"


def test_two_samples_stay_unjudged_whatever_the_unit():
    v = guide_verdict(_stats(ra=1.0, samples=2), 0.0, 10.0, CEILING)
    assert v.exact is False and v.judged is False
    assert v.word == "unjudged"


def test_the_word_property_on_hand_built_verdicts():
    assert GuideVerdict(0.1, False, 5, CEILING).word == "not_judged_in_arcsec"
    assert GuideVerdict(0.1, False, 0, CEILING).word == "not_judged_in_arcsec"
    assert GuideVerdict(6.0, False, 5, CEILING).word == "over_ceiling"
    assert GuideVerdict(1.0, True, 5, CEILING).word == "within_ceiling"
