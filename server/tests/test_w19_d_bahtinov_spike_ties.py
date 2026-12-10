# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1435: `_spike_angles` picks among exactly tied strengths by index, not by
whatever order the sort implementation leaves them in.

Integer pixels bin identically at neighbouring angles, so ties among the
strongest angles are ordinary. A test cannot rely on this machine's sort being
the one that differs, so one test patches `np.argsort` into a sort that orders
ties differently from the library's and checks the answer does not move."""
from __future__ import annotations

import numpy as np

from astrodeck.imaging import bahtinov
from astrodeck.imaging.bahtinov import _spike_angles

ANGLES = np.linspace(0.0, np.pi, 360, endpoint=False)


def _tied_strength() -> np.ndarray:
    """Three lines, each four neighbouring bins wide with the SAME strength
    (a 2 degree plateau), 20 degrees apart: the peaks are 0.5 degree apart so a
    greedy pick takes one bin per line and the choice of bin is the tie."""
    s = np.zeros(360)
    for centre, value in ((40, 90.0), (120, 80.0), (200, 70.0)):
        s[centre:centre + 4] = value
    return s


def test_a_tie_resolves_to_the_lowest_angle_index():
    assert _spike_angles(_tied_strength(), ANGLES, n=3) == [40, 120, 200]


def test_the_picks_do_not_move_when_the_sort_orders_ties_differently(monkeypatch):
    real = np.argsort

    def other_tie_order(a, *args, kind=None, **kwargs):
        """The library sort, except that when the caller did not ask for a
        stable one, equal values come out in the opposite order from a stable
        ascending sort (what a vectorised unstable sort may do)."""
        if kind in ("stable", "mergesort"):
            return real(a, *args, kind=kind, **kwargs)
        a = np.asarray(a)
        keyed = real(a[::-1], kind="stable")
        return (len(a) - 1 - keyed)

    expected = _spike_angles(_tied_strength(), ANGLES, n=3)
    monkeypatch.setattr(bahtinov.np, "argsort", other_tie_order)
    assert _spike_angles(_tied_strength(), ANGLES, n=3) == expected


def test_distinct_strengths_still_pick_strongest_first():
    s = np.zeros(360)
    s[10], s[100], s[250] = 5.0, 9.0, 7.0
    assert _spike_angles(s, ANGLES, n=3) == [100, 250, 10]


def test_a_near_neighbour_of_a_pick_is_still_skipped():
    s = np.zeros(360)
    s[100], s[101], s[250], s[300] = 9.0, 8.0, 7.0, 6.0
    assert _spike_angles(s, ANGLES, n=3) == [100, 250, 300]
