# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The order ``detect_stars`` walks its peaks in is a function of the pixels (#1359).

``_stars_above`` took the first peak of a group of equal pixel values as the
centre of its 15 px cutout and marked the cutout used, so the order of tied
peaks decided which pixel centred a star, which neighbours survived and how a
blended blob split. It ordered them with ``np.argsort(...)[::-1]``, which is not
a stable sort, and numpy picks its sort kernel by CPU: the same frame split the
same blob differently on Windows and on the hosted Linux runner. Camera frames
are integers, so ties are everywhere (7120 of 11513 candidate peaks on the real
frame below).

Nothing here records a per-star figure from one machine. Both tests compare a
run with another run in the same process, or with an order written in the test,
so they hold on every platform.
"""
from __future__ import annotations

import pathlib

import numpy as np

from astrodeck.imaging.stars import detect_stars

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _fits(name: str) -> np.ndarray:
    from astropy.io import fits
    return fits.getdata(FIXTURES / "ngc604_20260906" / f"{name}.fits.gz")


def _figures(stars) -> list[tuple[float, float, float, float]]:
    return [(s.x, s.y, s.flux, s.hfr) for s in stars]


def test_the_star_list_does_not_depend_on_how_numpy_breaks_ties(monkeypatch):
    """The real defocused-donut frame whose blob split differently on the two
    platforms. ``np.argsort`` is replaced, around the ``detect_stars`` call
    only, by one that breaks every tie at random (a fresh seed per run). Before
    the fix each seed split the blob differently; now ``detect_stars`` does not
    ask numpy to break a tie, so every seed gives the list the plain run gives.
    """
    frame = _fits("donutfield_L60")
    base = _figures(detect_stars(frame))
    assert len(base) > 15

    for seed in (0, 1, 2):
        rng = np.random.default_rng(seed)

        def hostile(a, *args, **kwargs):
            values = np.asarray(a)
            return np.lexsort((rng.random(len(values)), values))

        with monkeypatch.context() as patched:
            patched.setattr(np, "argsort", hostile)
            got = _figures(detect_stars(frame))
        assert got == base, f"seed {seed}: the star list moved with the tie order"


def _kernel(amplitude: float) -> np.ndarray:
    """A 15x15 integer Gaussian, ``amplitude`` at its centre pixel."""
    ax = np.arange(-7, 8)
    yy, xx = np.meshgrid(ax, ax, indexing="ij")
    return np.round(amplitude * np.exp(-(xx * xx + yy * yy) / (2.0 * 2.0 ** 2)))


def test_equal_peaks_come_out_in_row_then_column_order():
    """Two stars with the same peak value and a dimmer third: brightest first,
    and of the two equal ones the smaller row first. The equal one that sits
    further down the frame but further left would come first in a column-major
    order, and the dimmer one first in an ascending one."""
    frame = np.full((90, 160), 1000.0)

    def put(y: int, x: int, amplitude: float) -> None:
        frame[y - 7:y + 8, x - 7:x + 8] += _kernel(amplitude)

    put(60, 40, 2000.0)
    put(45, 120, 500.0)
    put(30, 80, 2000.0)

    stars = detect_stars(frame)

    assert [(round(s.y), round(s.x)) for s in stars] == [
        (30, 80), (60, 40), (45, 120)]
