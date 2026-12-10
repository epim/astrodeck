# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 package 20.6: three scorer changes that stop a verdict turning on one count (#1416, #1417, #1058).

  * `no_omissions` (#1416): a landmark whose deciding blob is within `MARGINAL_BAND` of the size floor is `marginal`, not
    `omitted`, on a pan route. One that no blob counted for and that sits in the band has status `marginal` and is not in
    `landmarks.omitted`; a counted one stays `found` and carries `marginal: true`. The chart yard's RF2 went from 6 pixels
    (1.49 times the floor) to 4 (0.996 times) on a pose change of 0.2 degree and the gate with it.
  * `unknown_where_unobservable` (#1417): the gate counts the not-visible bins published as Measured that are farther than
    `UNOBSERVABLE_FRINGE_BINS` from a visible bin (`deep`), and the limit is zero. The chart yard's 16 such bins were all
    within 5 bins (2.5 degrees) of a visible one.
  * `hedge_deg` (#1058): a scan that declares the strip it hedged its edges by is graded against the band from each sample's
    own truth to the truth's maximum over the strip; a raise within the strip is the claim and not an error, a bin below the
    truth or above the strip's maximum still is.
  * the ruling kind `min_share` for `measured_share`.

Mutants this file must catch (each applied from a byte backup of `sim/score.py`):

  * the band removed (`MARGINAL_BAND` read as 0): `Marginal.test_a_blob_inside_the_band_is_marginal_not_omitted`;
  * the band applied to a legacy case: `Marginal.test_a_legacy_case_gains_no_marginal_key`;
  * a marginal landmark left in `omitted`: the same first test (the gate stays False);
  * `abs(blob_px - floor_px)` read as `blob_px - floor_px` (only the over-the-floor side marginal):
    `Marginal.test_a_blob_inside_the_band_is_marginal_not_omitted` (the under-the-floor case);
  * the fringe taken as 6 bins in place of 5: `Fringe.test_the_gate_counts_only_bins_beyond_the_fringe`;
  * the gate rewritten back to the share: the same test (a run of fringe bins past 5 per cent of the dark bins fails it);
  * `distance_bins is None` not counted as deep: `Fringe.test_no_visible_bin_is_deep`;
  * `hedge_deg` ignored: `Hedge.test_a_raise_within_the_strip_is_not_an_error`;
  * the band's top taken as the bin's own truth (`band_top = graded_truth`): the same test;
  * the band's lower edge dropped (a bin below the truth not an error): `Hedge.test_a_bin_below_the_truth_is_still_an_error`;
  * the strip one bin wide too many: `Hedge.test_the_strip_is_exactly_the_declared_width`;
  * `min_share` accepted on another gate, or read as a maximum: `MinShare`.
"""
import unittest

import numpy as np
from PIL import Image

from sim import blobs, score
from tests import test_score_v2 as sp

GREY = (128, 128, 128)


# The helpers below are copies of test_g12_scorer_records.py's (the fixtures and the edits are the same; a test module is not imported from).
def read_panorama(result):
    with Image.open(result / "panorama.png") as image:
        return np.array(image.convert("RGBA"))


def write_panorama(result, image):
    Image.fromarray(np.ascontiguousarray(image), mode="RGBA").save(result / "panorama.png")


def colour_blobs(image, colour):
    return blobs.find(image[:, :, :3], image[:, :, 3], tuple(colour), tolerance=score.COLOUR_TOLERANCE, min_pixels=1)


def keep_first_pixels(image, colour, count):
    """Paint every pixel of the colour grey but the first `count`, in raster order."""
    rgb = image[:, :, :3].astype(np.int16)
    mask = (np.abs(rgb - np.asarray(colour, dtype=np.int16)).max(axis=2) <= score.COLOUR_TOLERANCE) & (image[:, :, 3] == 255)
    rows, columns = np.nonzero(mask)
    for row, column in zip(rows[count:], columns[count:]):
        image[row, column, :3] = GREY


def rows_by_id(scores):
    return {row["id"]: row for row in scores["landmarks"]["per_landmark"]}


def score_main(result):
    return score.score_case(sp.shared()["main"]["case"], result)


def main_landmarks():
    return {lm["id"]: lm for lm in sp.read_json(sp.shared()["main"]["case"] / "truth" / "landmarks.json")}


def edited(name, count, tag):
    """The ideal result with all but `count` pixels of the named landmark's blob painted grey, scored."""
    main = sp.shared()["main"]
    landmark = main_landmarks()[name]
    result = sp.copy_result(main["ideal"], f"w20-6-{tag}-{name}-{count}")
    image = read_panorama(result)
    keep_first_pixels(image, landmark["colour"], count)
    write_panorama(result, image)
    remnant = colour_blobs(read_panorama(result), landmark["colour"])
    assert [b.pixels for b in remnant] == ([count] if count else []), "the remnant is one patch"
    return score_main(result)


def lowest_found():
    rows = rows_by_id(sp.shared()["main"]["scores"])
    landmarks = main_landmarks()
    found = [n for n, r in rows.items() if r["observable"] and r["status"] == "found"]
    return min(found, key=lambda n: landmarks[n]["alt"])


class Marginal(unittest.TestCase):
    def test_a_blob_inside_the_band_is_marginal_not_omitted(self):
        """A remnant just under the floor, and one just over the lower edge of the band, are marginal; the verdict is
        no omission. A remnant of less than half the floor is a real omission."""
        name = lowest_found()
        floor = rows_by_id(sp.shared()["main"]["scores"])[name]["floor_px"]
        under = int(floor) if int(floor) < floor else int(floor) - 1       # the largest count under the floor
        self.assertLess(under, floor)
        self.assertGreaterEqual(under, (1 - score.MARGINAL_BAND) * floor, "the case's floor leaves room for a count in the band")
        scores = edited(name, under, "under")
        row = rows_by_id(scores)[name]
        self.assertEqual(row["status"], "marginal")
        self.assertIs(row["marginal"], True)
        self.assertEqual(row["blob_px"], under)
        self.assertEqual(scores["landmarks"]["omitted"], [])
        self.assertEqual(scores["landmarks"]["marginal"], [name])
        self.assertIs(scores["gates"]["no_omissions"], True)
        lowest_in_band = int(np.ceil((1 - score.MARGINAL_BAND) * floor))
        edge = rows_by_id(edited(name, lowest_in_band, "edge"))[name]
        self.assertEqual(edge["status"], "marginal")
        tiny = max(0, int((1 - score.MARGINAL_BAND) * floor) - 1)
        if tiny < (1 - score.MARGINAL_BAND) * floor:
            scores = edited(name, tiny, "tiny")
            self.assertEqual(rows_by_id(scores)[name]["status"], "omitted")
            self.assertIs(rows_by_id(scores)[name]["marginal"], False)
            self.assertEqual(scores["landmarks"]["omitted"], [name])
            self.assertIs(scores["gates"]["no_omissions"], False)

    def test_a_counted_blob_inside_the_band_stays_found_and_says_so(self):
        """A remnant just over the floor is counted (found, graded) and carries `marginal: true`; an untouched blob far
        over the floor does not."""
        main = sp.shared()["main"]
        name = lowest_found()
        floor = rows_by_id(main["scores"])[name]["floor_px"]
        over = int(np.ceil(floor)) + (1 if np.ceil(floor) == floor else 0)
        self.assertLessEqual(over, (1 + score.MARGINAL_BAND) * floor)
        scores = edited(name, over, "over")
        row = rows_by_id(scores)[name]
        self.assertEqual(row["status"], "found")
        self.assertIs(row["marginal"], True)
        self.assertEqual(scores["landmarks"]["marginal"], [], "a counted landmark is not in the list of the excused omissions")
        untouched = rows_by_id(main["scores"])
        for other, got in untouched.items():
            if got["observable"] and got["status"] == "found" and got["blob_px"] > (1 + score.MARGINAL_BAND) * got["floor_px"]:
                self.assertIs(got["marginal"], False, other)

    def test_a_legacy_case_gains_no_marginal_key(self):
        """A CONTROL for the row shape: no pan route, no `marginal` row key (the list in the block is the only addition)."""
        main = sp.shared()["main"]
        case = sp.copy_case(main["case"], "w20-6-legacy")
        (case / "truth" / "route.json").unlink()
        manifest = sp.read_json(case / "manifest.json")
        manifest["grading"] = {}
        sp.write_json(case / "manifest.json", manifest)
        result = sp.copy_result(main["ideal"], "w20-6-legacy-result")
        sp.write_json(result / "horizon.json", {"bins": 30, "points": [{"az": 6.0 + 12 * i, "alt": 5.0} for i in range(30)]})
        scores = score.score_case(case, result)
        self.assertNotIn("marginal", scores["landmarks"]["per_landmark"][0])
        self.assertEqual(scores["landmarks"]["marginal"], [])


def visible_flags():
    return sp.read_json(sp.shared()["main"]["case"] / "truth" / "visibility.json")["visible"]


def distance_to_visible(visible, bin_index):
    lit = [j for j, v in enumerate(visible) if v]
    return min(min(abs(bin_index - j), score.PROFILE_BINS - abs(bin_index - j)) for j in lit)


#: The fringe, written out here and not read from the module: 5 half-degree bins is 2.5 degrees, the width of the strip a scan hedges its edges by.
FRINGE = 5


class Fringe(unittest.TestCase):
    def test_the_fringe_is_five_bins(self):
        self.assertEqual(score.UNOBSERVABLE_FRINGE_BINS, FRINGE)

    def measured(self, bins, tag):
        result = sp.copy_result(sp.shared()["main"]["ideal"], f"w20-6-fringe-{tag}")

        def edit(horizon):
            for b in bins:
                horizon["profile_state"][b] = score.STATE_MEASURED

        sp.edit_horizon(result, edit)
        return score_main(result)

    def test_the_gate_counts_only_bins_beyond_the_fringe(self):
        """Every not-visible bin within the fringe of a visible one, Measured, is a fringe and the gate holds, however
        many they are (here more than 5 per cent of the dark bins, where the old share limit failed); one bin one past
        the fringe fails it, however few."""
        visible = visible_flags()
        dark = [i for i, v in enumerate(visible) if not v]
        near = [i for i in dark if distance_to_visible(visible, i) <= FRINGE]
        self.assertGreater(len(near), 0.05 * len(dark), "the fringe is wider than the old 5 per cent limit")
        scores = self.measured(near, "all-near")
        block = scores["horizon"]["unknown_where_unobservable"]
        self.assertEqual(block["measured"], len(near))
        self.assertEqual(block["deep"], 0)
        self.assertIs(scores["gates"]["unknown_where_unobservable"], True)
        edge_of_fringe = [i for i in dark if distance_to_visible(visible, i) == FRINGE]
        beyond = [i for i in dark if distance_to_visible(visible, i) == FRINGE + 1]
        self.assertTrue(edge_of_fringe and beyond, "the case's dark runs are wide enough to have bins at the fringe and past it")
        scores = self.measured(edge_of_fringe[:1], "edge")
        self.assertEqual(scores["horizon"]["unknown_where_unobservable"]["deep"], 0)
        self.assertIs(scores["gates"]["unknown_where_unobservable"], True)
        scores = self.measured(beyond[:1], "beyond")
        block = scores["horizon"]["unknown_where_unobservable"]
        self.assertEqual(block["deep"], 1)
        self.assertIs(scores["gates"]["unknown_where_unobservable"], False)

    def test_no_visible_bin_is_deep(self):
        """With no bin visible at all a Measured bin has no distance (null): it is deeper than any fringe."""
        visible = np.zeros(score.PROFILE_BINS, dtype=bool)
        state = np.full(score.PROFILE_BINS, score.STATE_UNKNOWN, dtype=np.int64)
        state[10] = score.STATE_MEASURED
        bins = score._measured_dark_bins(visible, state)
        self.assertEqual(bins, [{"bin": 10, "distance_bins": None}])
        self.assertEqual(score._deep_dark_bins(bins), 1)
        self.assertEqual(score._deep_dark_bins([{"bin": 1, "distance_bins": FRINGE}]), 0)
        self.assertEqual(score._deep_dark_bins([{"bin": 1, "distance_bins": FRINGE + 1}]), 1)

    def test_the_ideal_result_has_no_deep_bin(self):
        block = sp.shared()["main"]["scores"]["horizon"]["unknown_where_unobservable"]
        self.assertEqual(block["deep"], 0)
        self.assertEqual(list(block), ["not_visible", "measured", "share", "bins", "deep"])


class Hedge(unittest.TestCase):
    """The grading of a declared strip, on `_score_horizon_v2` directly: a flat 5 degree ground with a 40 degree wall over
    azimuth 100 to 150 (truth bins 1000 to 1499 of 3600), every profile bin Measured, and a polyline that rises to the
    wall at azimuth 97.5, two and a half degrees (5 bins) before it."""

    @staticmethod
    def scored(points, hedge_deg=0.0):
        truth = np.full(3600, 5.0)
        truth[1000:1500] = 40.0
        parsed = {"profile": np.full(score.PROFILE_BINS, 90.0), "traced": np.full(score.PROFILE_BINS, np.nan),
                  "state": np.zeros(score.PROFILE_BINS, dtype=np.int64), "points": points, "tau": 1.0, "note": None,
                  "hedge_deg": hedge_deg}
        return score._score_horizon_v2({"alt_max": truth.tolist(), "bins": 3600}, parsed, None)["signed_error_deg"]

    RAISED = [(0.0, 5.0), (97.49, 5.0), (97.5, 40.0), (150.0, 40.0), (150.01, 5.0), (359.9, 5.0)]

    def test_a_raise_within_the_strip_is_not_an_error(self):
        """The five bins before the wall publish its altitude. Undeclared that is 35 degrees of error; declared with the
        strip that reaches the wall it is the claim, and the profile is graded clean."""
        self.assertEqual(self.scored(self.RAISED)["max"], 35.0)
        declared = self.scored(self.RAISED, 2.5)
        self.assertEqual(declared["max"], 0.0)
        self.assertEqual(declared["p99"], 0.0)

    def test_the_strip_is_exactly_the_declared_width(self):
        """A strip one bin (half a degree) too narrow to reach the wall from the first raised bin is an error again, and one
        wider than needed is not."""
        self.assertEqual(self.scored(self.RAISED, 2.0)["max"], 35.0)
        self.assertEqual(self.scored(self.RAISED, 3.0)["max"], 0.0)

    def test_a_raise_above_the_strips_maximum_is_still_an_error(self):
        """A bin published higher than anything within the strip is 5 degrees over the band's top."""
        points = [(0.0, 5.0), (97.49, 5.0), (97.5, 45.0), (150.0, 45.0), (150.01, 5.0), (359.9, 5.0)]
        self.assertAlmostEqual(self.scored(points, 2.5)["max"], 5.0, places=9)

    def test_a_bin_below_the_truth_is_still_an_error(self):
        """A hedge declares a raise, not a licence to publish open: a Measured bin below the truth is the unsafe direction
        and is graded as it was, strip or none."""
        points = [(0.0, 5.0), (119.99, 5.0), (120.0, 5.0), (150.0, 5.0), (150.01, 5.0), (359.9, 5.0)]
        self.assertEqual(self.scored(points)["max"], 35.0)
        self.assertEqual(self.scored(points, 2.5)["max"], 35.0)

    def test_the_strip_wraps_at_the_seam(self):
        """A wall just past azimuth 0, a raise just before 360."""
        truth = np.full(3600, 5.0)
        truth[0:300] = 40.0
        parsed = {"profile": np.full(score.PROFILE_BINS, 90.0), "traced": np.full(score.PROFILE_BINS, np.nan),
                  "state": np.zeros(score.PROFILE_BINS, dtype=np.int64),
                  "points": [(0.0, 40.0), (30.0, 40.0), (30.01, 5.0), (357.49, 5.0), (357.5, 40.0), (359.99, 40.0)],
                  "tau": 1.0, "note": None, "hedge_deg": 2.5}
        got = score._score_horizon_v2({"alt_max": truth.tolist(), "bins": 3600}, parsed, None)["signed_error_deg"]
        self.assertEqual(got["max"], 0.0)

    def test_a_scan_with_no_hedge_is_graded_as_it_was(self):
        """A CONTROL: a polyline equal to the truth reads clean whatever strip is declared."""
        exact = [(0.0, 5.0), (99.99, 5.0), (100.0, 40.0), (149.99, 40.0), (150.0, 5.0), (359.9, 5.0)]
        self.assertEqual(self.scored(exact, 0.0)["max"], self.scored(exact, 2.5)["max"])

    def test_the_declared_strip_is_read_from_horizon_json(self):
        self.assertEqual(score._parse_horizon_v2({"profile": [0.0] * 720, "profile_traced": [None] * 720, "profile_state": [0] * 720,
                                                   "points": [], "hedge_deg": 2.5})["hedge_deg"], 2.5)
        for absent in (None, 0, -1, True, "2.5", float("nan")):
            raw = {"profile": [0.0] * 720, "profile_traced": [None] * 720, "profile_state": [0] * 720, "points": [], "hedge_deg": absent}
            self.assertEqual(score._parse_horizon_v2(raw)["hedge_deg"], 0.0, repr(absent))


class MinShare(unittest.TestCase):
    def test_the_ruling_kind_lowers_the_share_floor_and_is_checked(self):
        gates = {"measured_share": False, "pass": False}
        horizon = {"measured_share": {"expected": 100, "settled": 77, "share": 0.77}, "unresolved_bins": 0}
        out, ruled = score._apply_rulings(gates, horizon, {"measured_share": {"min_share": 0.75, "why": "x"}})
        self.assertIs(out["measured_share"], True)
        self.assertEqual(ruled["measured_share"]["observed"], 0.77)
        out, ruled = score._apply_rulings(gates, horizon, {"measured_share": {"min_share": 0.8, "why": "x"}})
        self.assertIs(out["measured_share"], False)
        for bad in ({"min_share": 1.5, "why": "x"}, {"min_share": True, "why": "x"}, {"min_share": "0.5", "why": "x"}):
            with self.assertRaises(ValueError):
                score._apply_rulings(gates, horizon, {"measured_share": bad})
        with self.assertRaises(ValueError):
            score._apply_rulings({"horizon_p95_lt_1": False, "pass": False}, horizon, {"horizon_p95_lt_1": {"min_share": 0.5, "why": "x"}})
        with self.assertRaises(ValueError):
            score._apply_rulings(gates, horizon, {"measured_share": {"min_share": 0.5, "max_bins": 3, "why": "x"}})


if __name__ == "__main__":
    unittest.main()
