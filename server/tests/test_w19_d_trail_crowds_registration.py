# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1450: a bright trail's peaks fill the 24 stars registration offers, so a
frame with every real star in it was rejected as 'drift'.

A satellite trail or a bleed column produces a detection every suppression
radius along its length. With 24 or more of them they are the whole of the
brightest 24, no real star is offered, `register` returns None and the live
stack drops a frame it could have used. The fix removes detections that lie on
a straight line (`without_trails`) before the vote, so the outlier clip does
the job it exists for.

The frames are the field of `test_livestack_v2.field` (five detectable stars)
with a row of bright pixels laid across it. Assertions are on what the stack
did with the frame, never on how many peaks the detector found: that count is
platform-dependent and is not recorded here."""
from __future__ import annotations

import math

import numpy as np
import pytest

from astrodeck.imaging.livestack import LiveStacker, MIN_FRAMES_FOR_CLIP
from astrodeck.imaging import registration
from astrodeck.imaging.registration import register
from astrodeck.imaging.stars import Star

H, W = 160, 200


def _field(dx: float = 0.0, dy: float = 0.0, *, bg=400.0, noise=3.0,
           seed=7) -> np.ndarray:
    """Six Gaussian stars on noise (the field of `test_livestack_v2`)."""
    rng = np.random.default_rng(seed)
    img = rng.normal(bg, noise, (H, W))
    xs = np.arange(W)
    ys = np.arange(H)[:, None]
    for cx, cy, flux in ((40, 30, 300_000), (150, 45, 240_000),
                         (90, 110, 180_000), (170, 130, 150_000),
                         (25, 125, 120_000), (120, 75, 90_000)):
        sigma = 1.8
        img += flux * np.exp(
            -((xs - cx - dx) ** 2 + (ys - cy - dy) ** 2) / (2 * sigma ** 2)
        ) / (2 * math.pi * sigma ** 2)
    return np.clip(img, 0, 65535).astype(np.uint16)


def _with_trail(kind: str) -> np.ndarray:
    img = _field().astype(np.float64)
    rng = np.random.default_rng(1234)
    if kind == "ramp":            # no two equal pixels along the row
        img[70, :] = np.linspace(60000, 45000, W)
    elif kind == "constant":
        img[70, :] = 60000
    elif kind == "noisy":
        img[70, :] = 60000 + rng.normal(0, 500, W)
    elif kind == "three_rows":
        for row, frac in ((69, 0.5), (70, 1.0), (71, 0.5)):
            img[row, :] = frac * 60000 + rng.normal(0, 500, W)
    elif kind == "diagonal":
        for i in range(H):
            img[i, min(W - 1, int(i * 1.2))] = 60000
    else:
        raise AssertionError(kind)
    return np.clip(img, 0, 65535).astype(np.uint16)


def _stack_then(frame: np.ndarray):
    s = LiveStacker()
    for _ in range(MIN_FRAMES_FOR_CLIP + 2):
        s.add(_field(), 30.0)
    return s, s.add(frame, 30.0)


@pytest.mark.parametrize("kind", ["ramp", "constant", "noisy", "three_rows",
                                  "diagonal"])
def test_a_frame_with_a_trail_is_accepted_and_the_trail_is_clipped(kind):
    s, out = _stack_then(_with_trail(kind))
    assert out.accepted, (kind, out.reason)
    assert out.reason == "", (kind, out.reason)
    assert out.clipped > 100, (
        f"the outlier clip is what keeps the trail out: {out.clipped}")
    assert (out.dx, out.dy) == pytest.approx((0.0, 0.0), abs=0.05)
    assert out.support >= 3, "a constellation match, not the single-star anchor"


def test_a_frame_that_is_only_a_trail_is_no_match_and_not_drift():
    """No real star to place the frame on: it is refused as `no_match`, not
    stacked at an offset taken from a satellite's peak, and not called drift."""
    img = np.random.default_rng(3).normal(400.0, 3.0, (H, W))
    img[70, :] = 60000
    s, out = _stack_then(np.clip(img, 0, 65535).astype(np.uint16))
    assert not out.accepted
    assert out.reason == "no_match", out.reason


# ------------------------------------------------------ the filter, no detector

def _star(x, y, flux=1000.0):
    return Star(x=float(x), y=float(y), flux=float(flux), hfr=2.0, peak=500.0)


def test_a_row_of_peaks_is_removed_and_the_stars_are_kept():
    real = [_star(40, 30, 300), _star(150, 45, 240), _star(90, 110, 180),
            _star(170, 130, 150), _star(25, 125, 120)]
    row = [_star(7 + 8 * i, 70, 900 - i) for i in range(24)]
    got = registration.without_trails(row + real)
    assert sorted((s.x, s.y) for s in got) == sorted((s.x, s.y) for s in real)


@pytest.mark.parametrize("seed", [0, 2, 4])
def test_a_tilted_noisy_row_is_removed_too(seed):
    """Peaks within 0.8 px of a tilted line, not on a ruler."""
    rng = np.random.default_rng(seed)
    real = [_star(40, 30, 300), _star(150, 45, 240), _star(90, 110, 180)]
    row = [_star(10 + 6 * i, 12 + 4.5 * i + rng.uniform(-0.8, 0.8), 900)
           for i in range(25)]
    got = registration.without_trails(row + real)
    assert sorted((s.x, s.y) for s in got) == sorted((s.x, s.y) for s in real)


def test_five_collinear_stars_are_not_a_trail():
    stars = [_star(20 + 30 * i, 50, 500 - i) for i in range(5)]
    stars += [_star(60, 120, 100), _star(140, 20, 90)]
    assert registration.without_trails(stars) == stars


def test_a_stars_field_is_left_alone():
    """200 stars scattered over a 4000 x 3000 frame: no line of six, nothing
    removed, the same list object back."""
    rng = np.random.default_rng(11)
    stars = [_star(rng.uniform(0, 4000), rng.uniform(0, 3000),
                   rng.uniform(100, 5000)) for _ in range(200)]
    assert registration.without_trails(stars) is stars


def test_register_places_a_frame_whose_brightest_24_are_all_trail():
    ref = [_star(40, 30, 300), _star(150, 45, 240), _star(90, 110, 180),
           _star(170, 130, 150), _star(25, 125, 120)]
    cur = [_star(s.x + 3, s.y - 2, s.flux) for s in ref]
    cur += [_star(5 + 7 * i, 70, 900 - 5 * i) for i in range(26)]
    reg = register(ref, cur)
    assert reg is not None
    assert (reg.dx, reg.dy) == pytest.approx((3.0, -2.0), abs=0.01)
    assert reg.support == 5
