# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The coarse polar-error estimate from two solves of one field (#1448).

A field that drifts ``d`` arcmin a minute while tracked bounds the polar error
from below at ``d / 15.04`` radians. The arithmetic is checked by hand below
(100 arcsec a minute is 1.667 arcmin a minute, 0.1108 rad, 6.35 degrees), and
the words carry no digit and no direction.

MUTANT: ``SIDEREAL_ARCMIN_PER_MIN`` changed to 1.0.
"""
from __future__ import annotations

import math
import re

import pytest

from astrodeck.align.polar_drift import (polar_error_lower_bound_deg,
                                         polar_error_words,
                                         separation_arcmin)


def test_the_bound_is_the_drift_over_the_sidereal_rate():
    # 100 arcsec/min over 5 minutes = 500 arcsec = 8.333 arcmin.
    bound = polar_error_lower_bound_deg(500.0 / 60.0, 300.0)
    assert bound == pytest.approx(math.degrees(100.0 / 60.0 / 15.0410686),
                                  rel=1e-9)
    assert 6.3 < bound < 6.4


@pytest.mark.parametrize("arcsec_per_min, expect", [
    (100.0, "several degrees"),
    (40.0, "a couple of degrees"),
    (15.0, "about a degree"),
    (3.0, None),
])
def test_the_words_follow_the_bound(arcsec_per_min, expect):
    words = polar_error_words(arcsec_per_min / 60.0 * 4.0, 240.0)
    if expect is None:
        assert words is None
    else:
        assert expect in words and "at least" in words
        assert not re.search(r"\d", words)


@pytest.mark.parametrize("sep, dt", [
    (5.0, 30.0), (5.0, 7200.0), (-1.0, 300.0), (float("nan"), 300.0),
    (5.0, float("inf")), ("x", 300.0), (None, 300.0)])
def test_inputs_that_cannot_say_give_none(sep, dt):
    assert polar_error_words(sep, dt) is None
    assert polar_error_lower_bound_deg(sep, dt) is None


def test_the_separation_of_two_centres():
    assert separation_arcmin(1.0, 0.0, 2.0, 0.0) == pytest.approx(900.0)
    assert separation_arcmin(3.0, 40.0, 3.0, 40.0) == 0.0
    assert separation_arcmin(0.0, 10.0, 0.0, 11.0) == pytest.approx(60.0)
