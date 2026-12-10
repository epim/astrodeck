# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The scorer records what two chart yard gates turn on, and gates none of it (#1416, #1417).

`no_omissions` turned on one landmark whose blob was 2 pixels over a size floor, and `unknown_where_unobservable`
turned on one bin at the edge of an unobservable run. In both the scorer published the verdict and not the numbers
behind it. Both are recorded now, and nothing that was a verdict or a number before moves:

  * `landmarks.per_landmark[i].blob_px` and `.floor_px` (a pan route only): the pixel count of the blob the row's status
    rests on, and the floor that blob was held to. A blob under the floor is attributed to the nearest landmark of its
    colour and recorded, and never reaches the matches or the spurious count;
  * `horizon.unknown_where_unobservable.bins`: `[{bin, distance_bins}]`, one entry per not-visible bin the scanner
    published as Measured, with its circular distance in half-degree bins to the nearest visible bin.

Mutants this file must catch (each applied from a byte backup of `sim/score.py`):

  * sub-floor blobs not attributed: `LandmarkFloor.test_a_blob_under_the_floor_is_recorded_and_the_verdict_is_unchanged`;
  * a sub-floor blob reaches the matches (the floor test turned off): the same test;
  * every sub-floor blob counted as spurious: the same test, and
    `LandmarkFloor.test_a_lone_blob_under_the_floor_with_no_landmark_is_not_spurious`;
  * a sub-floor blob with no candidate counted as spurious: only the lone-blob test;
  * `floor_px` without the `MIN_DISC_FRACTION` factor: `LandmarkFloor.test_floor_px_is_the_expression_the_verdict_used`;
  * the row of a landmark with no blob leaves `floor_px` null:
    `LandmarkFloor.test_a_landmark_with_no_blob_has_a_floor_and_no_blob`;
  * the new row keys written for a legacy case: `LandmarkFloor.test_a_legacy_case_gains_no_row_key`;
  * a gate added for the floor margin: `NoNewGate.test_the_gate_key_set_and_verdicts_are_the_ideal_cases`;
  * a distance that is not circular, off by one, or to the nearest dark bin: `UnobservableBins` on bin 719;
  * every not-visible bin listed, or the list built in descending order: `UnobservableBins` on the exact list;
  * the gate rewritten to read the list: `UnobservableBins.test_the_score_carries_the_bins_and_the_gate_reads_the_share`.
"""
import unittest

import numpy as np
from PIL import Image

from sim import blobs, score
from sim.geometry import angle_between, sky_vector
from tests import test_score_v2 as sp
from tests.test_w16_3_closure_record import MAIN_GATE_KEYS

GREY = (128, 128, 128)


def read_panorama(result):
    with Image.open(result / "panorama.png") as image:
        return np.array(image.convert("RGBA"))


def write_panorama(result, image):
    Image.fromarray(np.ascontiguousarray(image), mode="RGBA").save(result / "panorama.png")


def colour_blobs(image, colour):
    """Every blob of the colour in the panorama, down to a single pixel."""
    return blobs.find(image[:, :, :3], image[:, :, 3], tuple(colour),
                      tolerance=score.COLOUR_TOLERANCE, min_pixels=1)


def blob_direction(blob, shape):
    height, width = shape[:2]
    alt = score.PANORAMA_ALT_TOP - blob.cy / (height - 1) * score.PANORAMA_ALT_SPAN
    return sky_vector((blob.cx + 0.5) / width * 360.0, alt)


def landmark_direction(landmark):
    return sky_vector(landmark["az"], landmark["alt"])


def blobs_near(image, landmark):
    """The landmark's colour's blobs within the match radius of it, in the panorama's own order."""
    return [b for b in colour_blobs(image, landmark["colour"])
            if angle_between(blob_direction(b, image.shape), landmark_direction(landmark)) <= score.MATCH_RADIUS_DEG]


def keep_first_pixels(image, colour, count):
    """Paint every pixel of the colour grey but the first `count`, in raster order (rows top to bottom, left to right)."""
    rgb = image[:, :, :3].astype(np.int16)
    mask = (np.abs(rgb - np.asarray(colour, dtype=np.int16)).max(axis=2) <= score.COLOUR_TOLERANCE) \
        & (image[:, :, 3] == 255)
    rows, columns = np.nonzero(mask)
    for row, column in zip(rows[count:], columns[count:]):
        image[row, column, :3] = GREY


def rows_by_id(scores):
    return {row["id"]: row for row in scores["landmarks"]["per_landmark"]}


def score_main(result):
    return score.score_case(sp.shared()["main"]["case"], result)


def main_landmarks():
    return {lm["id"]: lm for lm in sp.read_json(sp.shared()["main"]["case"] / "truth" / "landmarks.json")}


class LandmarkFloor(unittest.TestCase):
    """`blob_px` and `floor_px` on the rows of a pan-route case."""

    def lowest_found(self):
        """The id of the observable found landmark of the lowest altitude in the unmodified run."""
        rows = rows_by_id(sp.shared()["main"]["scores"])
        landmarks = main_landmarks()
        found = [name for name, row in rows.items() if row["observable"] and row["status"] == "found"]
        return min(found, key=lambda name: landmarks[name]["alt"])

    def edited(self, name, count):
        """The ideal result with all but `count` pixels of the named landmark's blob painted grey, scored. The remnant
        is asserted to be the one blob of that colour near the landmark, so a split remnant fails with its own message."""
        main = sp.shared()["main"]
        landmark = main_landmarks()[name]
        result = sp.copy_result(main["ideal"], f"g12-{name}-{count}")
        image = read_panorama(result)
        self.assertEqual(len(colour_blobs(image, landmark["colour"])), 1, "the colour is the landmark's alone")
        keep_first_pixels(image, landmark["colour"], count)
        write_panorama(result, image)
        remnant = colour_blobs(read_panorama(result), landmark["colour"])
        self.assertEqual([b.pixels for b in remnant], [count] if count else [], "the remnant is one patch")
        return score_main(result)

    def test_a_counted_landmark_carries_its_blob_and_its_floor(self):
        """The blob is the panorama's own: the pixel count `sim.blobs.find` reports for the blob nearest the landmark."""
        main = sp.shared()["main"]
        panorama = read_panorama(main["ideal"])
        landmarks = main_landmarks()
        found = [row for row in main["scores"]["landmarks"]["per_landmark"] if row["status"] == "found"]
        self.assertTrue(found)
        for row in found:
            with self.subTest(landmark=row["id"]):
                landmark = landmarks[row["id"]]
                nearest = min(blobs_near(panorama, landmark),
                              key=lambda b: angle_between(blob_direction(b, panorama.shape), landmark_direction(landmark)))
                self.assertIsInstance(row["blob_px"], int)
                self.assertEqual(row["blob_px"], nearest.pixels)
                self.assertIsInstance(row["floor_px"], float)
                self.assertGreaterEqual(row["blob_px"], row["floor_px"])

    def test_a_blob_under_the_floor_is_recorded_and_the_verdict_is_unchanged(self):
        """A remnant of `k` pixels with `k` under the floor: the row says omitted, carries the remnant's size and the
        floor it was held to, and nothing else about the score moves."""
        main = sp.shared()["main"]
        before = main["scores"]
        name = self.lowest_found()
        old = rows_by_id(before)[name]
        # Under the band (#1416): a count in the band, between half the floor and the floor, is `marginal`, not `omitted`.
        count = max(1, int((1 - score.MARGINAL_BAND) * old["floor_px"]) - 1)
        self.assertLess(count, (1 - score.MARGINAL_BAND) * old["floor_px"])
        scores = self.edited(name, count)
        row = rows_by_id(scores)[name]
        self.assertEqual(row["status"], "omitted")
        self.assertEqual(row["blob_px"], count)
        self.assertAlmostEqual(row["floor_px"], old["floor_px"], delta=0.05 * old["floor_px"])
        self.assertEqual(scores["landmarks"]["omitted"], [name])
        self.assertEqual(scores["landmarks"]["spurious"], before["landmarks"]["spurious"])
        self.assertIs(scores["gates"]["no_omissions"], False)
        others = {k: v for k, v in rows_by_id(scores).items() if k != name}
        for other, got in others.items():
            with self.subTest(landmark=other):
                want = rows_by_id(before)[other]
                for key in ("status", "measured", "error_deg"):
                    self.assertEqual(got[key], want[key], key)

    def test_a_landmark_with_no_blob_has_a_floor_and_no_blob(self):
        name = self.lowest_found()
        scores = self.edited(name, 0)
        row = rows_by_id(scores)[name]
        self.assertEqual(row["status"], "omitted")
        self.assertIsNone(row["blob_px"])
        self.assertIsInstance(row["floor_px"], float)
        self.assertGreater(row["floor_px"], 0.0)

    def test_a_lone_blob_under_the_floor_with_no_landmark_is_not_spurious(self):
        """One opaque pixel of a landmark's colour 90 degrees of azimuth from it. It is under the floor and near no
        landmark of its colour: dropped, as it was before this package, not counted as spurious.

        A CONTROL: green before the package and after it.
        """
        main = sp.shared()["main"]
        before = main["scores"]
        landmark = main_landmarks()["in-a"]
        result = sp.copy_result(main["ideal"], "g12-lone")
        image = read_panorama(result)
        column = int(((landmark["az"] + 90.0) % 360.0) / 360.0 * image.shape[1])
        rows = np.nonzero(image[:, column, 3] == 255)[0]
        self.assertTrue(len(rows), "an opaque row exists at that column")
        image[rows[0], column, :3] = landmark["colour"]
        write_panorama(result, image)
        lone = [b for b in colour_blobs(read_panorama(result), landmark["colour"]) if b.pixels == 1]
        self.assertEqual(len(lone), 1)
        self.assertGreater(angle_between(blob_direction(lone[0], image.shape), landmark_direction(landmark)),
                           score.MATCH_RADIUS_DEG)
        scores = score_main(result)
        self.assertEqual(scores["landmarks"]["spurious"], before["landmarks"]["spurious"])
        self.assertEqual(scores["gates"]["no_omissions"], before["gates"]["no_omissions"])
        for name, row in rows_by_id(scores).items():
            with self.subTest(landmark=name):
                want = rows_by_id(before)[name]
                for key in ("status", "blob_px", "floor_px"):
                    self.assertEqual(row.get(key), want.get(key), key)

    def test_floor_px_is_the_expression_the_verdict_used(self):
        """Hand arithmetic: a cell is 0.5 degree wide at the equator and 0.25 high, and the smallest disc is 10 square
        degrees. At the equator the floor is the fraction of 10 over a cell of 0.125; at 60 degrees the cell is half as
        wide, so the floor is twice the pixels; at the pole the cell's width is held at `cos_floor`."""
        smallest, cell_az_equator, cell_alt, cos_floor = 10.0, 0.5, 0.25, 0.01
        fraction = score.MIN_DISC_FRACTION
        equator = score._floor_px(smallest, 0.0, cell_az_equator, cos_floor, cell_alt)
        self.assertAlmostEqual(equator, fraction * 10.0 / 0.125, places=9)
        sixty = score._floor_px(smallest, 60.0, cell_az_equator, cos_floor, cell_alt)
        self.assertAlmostEqual(sixty, fraction * 10.0 / 0.0625, places=9)
        self.assertAlmostEqual(sixty, 2.0 * equator, places=9)
        pole = score._floor_px(smallest, 90.0, cell_az_equator, cos_floor, cell_alt)
        self.assertAlmostEqual(pole, fraction * 10.0 / (0.5 * 0.01 * 0.25), places=9)

    def test_a_legacy_case_gains_no_row_key(self):
        """A case with no pan route is scored with the row keys it always had: none of `in_footprint`, `blob_px` and
        `floor_px`.

        A CONTROL: green before the package and after it.
        """
        main = sp.shared()["main"]
        case = sp.copy_case(main["case"], "g12-legacy")
        (case / "truth" / "route.json").unlink()
        manifest = sp.read_json(case / "manifest.json")
        manifest["grading"] = {}
        sp.write_json(case / "manifest.json", manifest)
        result = sp.copy_result(main["ideal"], "g12-legacy-result")
        sp.write_json(result / "horizon.json", {"bins": 30, "points": [{"az": 6.0 + 12 * i, "alt": 5.0} for i in range(30)]})
        scores = score.score_case(case, result)
        row = scores["landmarks"]["per_landmark"][0]
        for key in ("in_footprint", "blob_px", "floor_px"):
            self.assertNotIn(key, row)


class NoNewGate(unittest.TestCase):
    """The records are reported and gated by nothing."""

    def test_the_gate_key_set_and_verdicts_are_the_ideal_cases(self):
        """A CONTROL: green before the package and after it.

        MUTATION: a gate added for the floor margin: the key set differs.
        """
        main = sp.shared()["main"]
        result = sp.copy_result(main["ideal"], "g12-gates")
        scores = score_main(result)
        self.assertEqual(list(scores["gates"]), MAIN_GATE_KEYS)
        self.assertEqual(scores["gates"], main["scores"]["gates"])
        self.assertTrue(all(scores["gates"].values()))


class UnobservableBins(unittest.TestCase):
    """`horizon.unknown_where_unobservable.bins`."""

    def test_the_helper_lists_measured_dark_bins_with_circular_distance(self):
        """Dark bins 100 to 104 and a run across the seam, 700 to 719 and 0 to 9. Measured at 0, 100, 102, 104, 705 and
        719; bin 101, 103 and the rest of the seam run are Unknown and not listed. Worked by hand: bin 100 has 99 next
        to it (1); 102 has 99 and 105 (3); 104 has 105 (1); 705 has 699 (6) against 10 round the seam (25); 719 has 10
        through the seam (1 + 10 = 11) against 699 (20), so a distance that is not circular reads 20 there; bin 0 has
        10 (10) against 699 through the seam (21).
        """
        visible = np.ones(score.PROFILE_BINS, dtype=bool)
        visible[100:105] = False
        visible[700:] = False
        visible[:10] = False
        state = np.full(score.PROFILE_BINS, score.STATE_UNKNOWN, dtype=np.int64)
        state[[0, 100, 102, 104, 705, 719]] = score.STATE_MEASURED
        state[50] = score.STATE_MEASURED
        self.assertEqual(score._measured_dark_bins(visible, state), [
            {"bin": 0, "distance_bins": 10}, {"bin": 100, "distance_bins": 1}, {"bin": 102, "distance_bins": 3},
            {"bin": 104, "distance_bins": 1}, {"bin": 705, "distance_bins": 6}, {"bin": 719, "distance_bins": 11},
        ])

    def test_no_visible_bin_gives_a_null_distance(self):
        visible = np.zeros(score.PROFILE_BINS, dtype=bool)
        state = np.full(score.PROFILE_BINS, score.STATE_UNKNOWN, dtype=np.int64)
        state[[3, 400]] = score.STATE_MEASURED
        self.assertEqual(score._measured_dark_bins(visible, state), [
            {"bin": 3, "distance_bins": None}, {"bin": 400, "distance_bins": None}])

    def test_the_score_carries_the_bins_and_the_gate_reads_the_share(self):
        """Two of the main case's 120 not-visible bins read Measured, one next to a visible bin and one deep inside the
        run: a share of 2 in 120, under the limit, so the gate is True. The distances are worked here by brute force
        from the case's own `visibility.json`."""
        main = sp.shared()["main"]
        visible = sp.read_json(main["case"] / "truth" / "visibility.json")["visible"]
        dark = [i for i, v in enumerate(visible) if not v]
        lit = [i for i, v in enumerate(visible) if v]

        def distance(bin_index):
            return min(min(abs(bin_index - j), score.PROFILE_BINS - abs(bin_index - j)) for j in lit)

        edge = dark[0]
        deep = next(i for i in dark if distance(i) >= 3)
        self.assertEqual(distance(edge), 1)
        result = sp.copy_result(main["ideal"], "g12-bins")

        def edit(horizon):
            for bin_index in (edge, deep):
                horizon["profile_state"][bin_index] = score.STATE_MEASURED

        sp.edit_horizon(result, edit)
        scores = score_main(result)
        block = scores["horizon"]["unknown_where_unobservable"]
        self.assertEqual(block["bins"], [{"bin": b, "distance_bins": distance(b)} for b in sorted((edge, deep))])
        self.assertEqual(len(block["bins"]), block["measured"])
        self.assertEqual(block["measured"], 2)
        self.assertEqual(block["not_visible"], len(dark))
        self.assertAlmostEqual(block["share"], block["measured"] / block["not_visible"], places=9)
        self.assertEqual(block["deep"], 0, "both bins are within the fringe of a visible one (#1417)")
        self.assertIs(scores["gates"]["unknown_where_unobservable"], True)

    def test_the_ideal_result_has_an_empty_list_and_the_verdicts_are_the_ideals(self):
        """The shape of the block is pinned: the three keys it always had, in their order, then `bins`, then `deep` (#1417)."""
        scores = sp.shared()["main"]["scores"]
        block = scores["horizon"]["unknown_where_unobservable"]
        self.assertEqual(list(block), ["not_visible", "measured", "share", "bins", "deep"])
        self.assertEqual(block["bins"], [])
        self.assertEqual(block["measured"], 0)
        self.assertEqual(list(scores["gates"]), MAIN_GATE_KEYS)

    def test_a_case_without_visibility_has_none(self):
        """A CONTROL: green before the package and after it. No visibility file, no block, so no list."""
        main = sp.shared()["main"]
        case = sp.copy_case(main["case"], "g12-no-visibility")
        (case / "truth" / "visibility.json").unlink()
        result = sp.copy_result(main["ideal"], "g12-no-visibility-result")
        scores = score.score_case(case, result)
        self.assertIsNone(scores["horizon"]["unknown_where_unobservable"])


if __name__ == "__main__":
    unittest.main()
