# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1492: the false-open gate, ``false_open_max_deg``.

A Measured bin whose published floor sits more than 0.5 degrees BELOW the truth's highest obstruction over the bin is a false open: the engine would
image into the obstruction. The scorer reported the sum of such errors in steradians (``false_open_sr``) and no gate read it, so a floor 64 degrees too low
on the chart yard roof turned nothing red for that reason. ``horizon.false_open`` now counts the bins, and the gate is the count over the limit being zero.

Each class names the mutant it must catch (each made from a byte backup of sim/score.py and restored from it):
  * the deficit measured the other way round (``alt - truth``):          `Deficit.test_a_floor_below_the_truth_is_counted`;
  * the limit applied with ``>=`` instead of ``>``:                       `Deficit.test_the_limit_is_exact`;
  * a closed bin counted as well as a Measured one:                       `Deficit.test_a_bin_that_is_not_measured_is_not_counted`;
  * one bad sample of a bin not making the bin a false open (mean/min):   `Deficit.test_one_bad_sample_makes_the_bin_a_false_open`;
  * the gate not wired into `_gates_v2`:                                  `Gate.test_the_gate_is_the_count_over_the_limit_being_zero`;
  * the horizon block without the per-bin counts:                         `Scored.test_the_scored_horizon_carries_the_counts`.
"""

from __future__ import annotations

import unittest

import numpy as np

from sim import score

TRUTH_N = 3600
PER_BIN = TRUTH_N // score.PROFILE_BINS


def owner_of():
    centres = (np.arange(TRUTH_N) + 0.5) * 360.0 / TRUTH_N
    return np.minimum((centres / score.PROFILE_BIN_DEG).astype(np.int64), score.PROFILE_BINS - 1)


def deficit(truth, alt, measured_bins):
    owner = owner_of()
    resolved = np.isin(owner, list(measured_bins))
    return score._false_open(np.asarray(truth, float), np.asarray(alt, float), resolved, owner)


class Deficit(unittest.TestCase):
    def test_a_floor_below_the_truth_is_counted(self):
        """Truth 40 over bins 100 to 109, floor 10 there: ten false-open bins, the worst 30 degrees below. A floor ABOVE the truth is safe and is not."""
        truth = np.full(TRUTH_N, 5.0)
        truth[100 * PER_BIN:110 * PER_BIN] = 40.0
        low = np.full(TRUTH_N, 5.0)
        low[100 * PER_BIN:110 * PER_BIN] = 10.0
        got = deficit(truth, low, range(score.PROFILE_BINS))
        self.assertEqual(got["bins_over_limit"], 10)
        self.assertEqual(got["bins"], list(range(100, 110)))
        self.assertAlmostEqual(got["max_deg"], 30.0)
        self.assertEqual(got["worst_bin"], 100)
        high = np.full(TRUTH_N, 60.0)
        safe = deficit(truth, high, range(score.PROFILE_BINS))
        self.assertEqual(safe["bins_over_limit"], 0)
        self.assertEqual(safe["bins_gt_0"], 0)
        self.assertAlmostEqual(safe["max_deg"], -20.0, msg="the worst deficit of an all-safe profile is negative")

    def test_the_limit_is_exact(self):
        """0.5 degrees low is inside the limit; 0.5 degrees and a hair is a false open."""
        truth = np.full(TRUTH_N, 20.0)
        at = deficit(truth, np.full(TRUTH_N, 19.5), range(score.PROFILE_BINS))
        self.assertEqual(at["bins_over_limit"], 0)
        self.assertEqual(at["bins_gt_0"], score.PROFILE_BINS)
        over = deficit(truth, np.full(TRUTH_N, 19.4999), range(score.PROFILE_BINS))
        self.assertEqual(over["bins_over_limit"], score.PROFILE_BINS)
        self.assertEqual(over["bins_gt_1"], 0)

    def test_a_bin_that_is_not_measured_is_not_counted(self):
        """A bin published closed at 90 is not a measurement, however far the traced altitude is from the truth."""
        truth = np.full(TRUTH_N, 40.0)
        alt = np.full(TRUTH_N, 0.0)
        got = deficit(truth, alt, [3, 4])
        self.assertEqual(got["bins_over_limit"], 2)
        self.assertEqual(got["measured_bins"], 2)
        none = deficit(truth, alt, [])
        self.assertEqual(none["bins_over_limit"], 0)
        self.assertIsNone(none["max_deg"])
        self.assertIsNone(none["worst_bin"])

    def test_one_bad_sample_makes_the_bin_a_false_open(self):
        """A bin is as low as its worst sample: four right samples do not excuse the fifth."""
        truth = np.full(TRUTH_N, 10.0)
        alt = np.full(TRUTH_N, 10.0)
        alt[7 * PER_BIN + 2] = 6.0
        got = deficit(truth, alt, range(score.PROFILE_BINS))
        self.assertEqual(got["bins"], [7])
        self.assertAlmostEqual(got["max_deg"], 4.0)

    def test_the_counts_are_per_bin_at_each_step(self):
        truth = np.full(TRUTH_N, 30.0)
        alt = np.full(TRUTH_N, 30.0)
        for b, low in ((1, 0.2), (2, 0.8), (3, 1.5), (4, 2.5)):
            alt[b * PER_BIN:(b + 1) * PER_BIN] = 30.0 - low
        got = deficit(truth, alt, range(score.PROFILE_BINS))
        self.assertEqual(got["bins_gt_0"], 4)
        self.assertEqual(got["bins_over_limit"], 3)
        self.assertEqual(got["bins_gt_1"], 2)
        self.assertEqual(got["bins_gt_2"], 1)


class Scored(unittest.TestCase):
    @staticmethod
    def scored(profile_alt, state_code=0):
        truth = np.full(TRUTH_N, 5.0)
        truth[1000:1500] = 40.0
        points = [(0.0, profile_alt[0])] + [((i + 0.5) * score.PROFILE_BIN_DEG, float(a)) for i, a in enumerate(profile_alt)]
        parsed = {"profile": np.asarray(profile_alt, float), "traced": np.full(score.PROFILE_BINS, np.nan),
                  "state": np.full(score.PROFILE_BINS, state_code, dtype=np.int64), "points": points, "tau": 1.0, "note": None,
                  "hedge_deg": 0.0}
        return score._score_horizon_v2({"alt_max": truth.tolist(), "bins": TRUTH_N}, parsed, None)

    def test_the_scored_horizon_carries_the_counts(self):
        """A wall 40 degrees high over bins 200 to 299 (azimuth 100 to 150) published as open sky: a hundred false-open bins."""
        got = self.scored(np.full(score.PROFILE_BINS, 5.0))["false_open"]
        self.assertEqual(got["bins_over_limit"], 100)
        self.assertEqual(got["measured_bins"], score.PROFILE_BINS)
        self.assertGreater(got["max_deg"], 34.0)
        self.assertEqual(got["limit_deg"], score.FALSE_OPEN_LIMIT_DEG)

    def test_the_wall_published_closed_is_not_a_false_open(self):
        """The same profile with every bin Low (state code 1): nothing is Measured, nothing is a false open."""
        got = self.scored(np.full(score.PROFILE_BINS, 5.0), state_code=score.STATE_LOW)["false_open"]
        self.assertEqual(got["bins_over_limit"], 0)
        self.assertEqual(got["measured_bins"], 0)


class Gate(unittest.TestCase):
    @staticmethod
    def gates(false_open):
        horizon = {"version": 2, "visible_bins": None, "empty_measured": False, "below_profile_bins": 0,
                   "signed_error_deg": {"p95": 0.0, "p99": 0.0, "max": 0.0, "median": 0.0},
                   "measured_share": None, "unknown_where_unobservable": None, "unresolved_bins": 0,
                   "false_open": false_open}
        flags = {"still_pivot": False, "fully_observable": False, "daylight": False, "north_graded": False, "expect_closure": False}
        overlay = {"samples": 1, "moving": {"p95_deg": 0.0}, "complete_fraction": 1.0}
        return score._gates_v2({"pass": True}, pan=False, horizon=horizon, overlay=overlay, coverage={}, flags=flags,
                               compass_bias=True, has_diagnostics=True, loop=None, focal=None, north=None, live=None)

    def test_the_gate_is_the_count_over_the_limit_being_zero(self):
        ok = self.gates({"bins_over_limit": 0})
        bad = self.gates({"bins_over_limit": 1})
        self.assertIs(ok["false_open_max_deg"], True)
        self.assertIs(bad["false_open_max_deg"], False)
        self.assertIs(bad["pass"], False, "one false-open bin fails the case")

    def test_a_horizon_without_the_block_has_no_such_gate(self):
        """A legacy (version 1) result has no ``false_open`` and is not graded on it."""
        horizon = {"version": 2, "visible_bins": None, "empty_measured": False, "below_profile_bins": 0,
                   "signed_error_deg": {"p95": 0.0, "p99": 0.0}, "measured_share": None, "unknown_where_unobservable": None,
                   "unresolved_bins": 0}
        flags = {"still_pivot": False, "fully_observable": False, "daylight": False, "north_graded": False, "expect_closure": False}
        got = score._gates_v2({"pass": True}, pan=False, horizon=horizon, overlay={"samples": 1, "moving": {"p95_deg": 0.0}},
                              coverage={}, flags=flags, compass_bias=True, has_diagnostics=True, loop=None, focal=None,
                              north=None, live=None)
        self.assertNotIn("false_open_max_deg", got)


if __name__ == "__main__":
    unittest.main()
