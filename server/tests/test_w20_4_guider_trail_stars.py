# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A satellite or aircraft trail cannot fill the guider's star list (#1473).

THE CLASS (#1450): a top-N-by-brightness cut that a non-star feature can fill.
Registration already drops a dense straight line of detections before it takes
its brightest (``imaging.registration.without_trails``). The guider host picked
its calibration star as ``stars[0]`` of ``guide_star_find``'s brightest-first
list, and asked "is there a star at all" of the same list, with no such filter:
a trail's peaks are each as bright as a star and sit at the head of that list.

WHAT IT DOES NOW. ``stars_without_trails`` applies the registration rule to the
find's dicts, and every host selection goes through it: the calibration star,
the start gate, the re-lock find and the Guiding Assistant's star. The engine's
own acquisition in the Rust wheel reads the raw frame and is not covered (open
question in the report).

THE PLATE SOLVER. ASTAP does its own detection on the file; no AstroDeck code
hands the solver a brightest-N list, so there is nothing to filter there.

MUTANTS: ``stars_without_trails`` returning its input; ``_find_stars`` not
calling it.
"""
from __future__ import annotations

from types import SimpleNamespace

import astrodeck.guide.native as nativemod
from astrodeck.guide.native import NativeGuider, stars_without_trails


def _star(x: float, y: float, mass: float) -> dict:
    return {"x": x, "y": y, "snr": 30.0, "mass": mass, "hfd": 2.0,
            "peak": 4000.0}


#: Eight peaks on one row, each brighter than any real star below: a trail.
TRAIL = [_star(100.0 + 12.0 * i, 200.0, 9000.0 - 10.0 * i) for i in range(8)]
REAL = [_star(40.0, 300.0, 800.0), _star(250.0, 40.0, 600.0),
        _star(300.0, 280.0, 500.0)]


def test_a_trail_is_dropped_and_the_real_stars_stay_in_order():
    found = TRAIL + REAL
    assert found[0] in TRAIL, "premise: the trail heads the brightest-first list"

    kept = stars_without_trails(found)

    assert kept == REAL


def test_a_frame_with_only_a_trail_has_no_star():
    assert stars_without_trails(list(TRAIL)) == []


def test_a_frame_without_a_trail_comes_back_as_it_came():
    assert stars_without_trails(REAL) is REAL
    assert stars_without_trails([]) == []


def test_the_relock_find_lists_only_real_stars(monkeypatch):
    """``_find_stars`` is what the first lock, the re-lock and the dither
    re-find read. With a trail ahead of the stars in the find, its list is the
    stars alone."""
    monkeypatch.setattr(nativemod, "_native", SimpleNamespace(
        guide_star_find=lambda data: (TRAIL + REAL, {"sat_thresh": 60000})))

    found = NativeGuider._find_stars(None, SimpleNamespace(data=None))

    assert found == [(40.0, 300.0), (250.0, 40.0), (300.0, 280.0)]
