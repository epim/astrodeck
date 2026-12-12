# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 16.3 (#1201 item 3): the scorer records what a ring closure changed, and gates none of it.

WP 16.2 changed how a ring closes: the closure is applied at the closing frame and refined behind it, a poor match is
refused, and the report says why a ring fell back. The scorer grades the closed focal and the overlay over the whole run,
so three questions a reviewer asks of every closure change had no recorded answer. Each is a reported number now:

  * `overlay.before_closure` `{closing_frame_id, moving}`: the moving-frame block over the frames BEFORE the closing
    frame, raw, so the ring's own correction is not in it;
  * `focal.f_lock_error_fraction` (and `..._true_fx`): the lock's focal against the reference the closed focal is graded
    against, recovered from the report's `closure_pct`, which is `(fClosed / fLock - 1) * 100`
    (ui/src/next/hubs/sky/sheets/pano/scanner.ts, the report's focal block, `closurePct`);
  * `loop.match_zncc` and `loop.why`, copied through.

None of it is a gate. Two gates on the chart yard already turn on one count (#1416, #1417): a gate that read a number a
closure moves would be a third.

Mutants this file must catch (each applied from a byte backup of `sim/score.py`):

  * the `before_closure` restriction removed (every moving frame counted):
    `BeforeClosure.test_only_the_frames_before_the_closing_frame_are_counted` fails on the p95 (2.0 for 0.5);
  * the closing frame counted with the frames before it (`<` read as `<=`): the same test fails on the maximum (5.0 for 0.5);
  * `f_lock_error_fraction` reading the closed focal: `LockFocal.test_the_lock_is_recovered_from_the_closed_focal_and_the_percent`
    fails;
  * the lock recovered as `f * (1 + pct / 100)`: the same test fails;
  * the percent read as a fraction, `f / (1 + pct)`: the same test fails;
  * a gate added for one of the new fields: `NoNewGate.test_the_gate_key_set_is_the_one_on_main` fails;
  * a missing key raises (`focal["closure_pct"]` read with no presence check): `LockFocal.test_no_key_at_all_is_unknown_not_equal`
    fails with KeyError, and so does everything that builds the shared ideal case (its diagnostics predate the keys);
  * `_closing_frame_id` as the old inline lookup (`k["id"] == late`, no shape checks), the `isinstance(match, dict)` check
    removed, or the `isinstance(k, dict)` check removed: `MalformedClosingFrame` fails (a raise, or a ring scale found).
"""
import json
import math
import pathlib
import unittest

import numpy as np

from sim import score
from tests import test_score_v2 as sp
from tests.test_t30f_rulings import CAM, READOUT_MS, camera_dict, pan_frames
from tests.test_w3_4_scorer import ramped_result

SHORT_PX = float(min(CAM.width, CAM.height))

#: `gates` of the synthetic main case's ideal result, as on main before this package: adding a gate for any of the
#: fields above fails the pin below (#1416, #1417). `false_open_max_deg` (#1492) is the one deliberate addition.
MAIN_GATE_KEYS = [
    "landmarks_p95_lt_0_5", "landmarks_p99_lt_1", "no_omissions", "no_duplicates", "horizon_p95_lt_1",
    "no_missed_obstructions", "overlay_moving_p95_lt_1", "no_duplicate_frames", "capture_p95_le_1500",
    "every_hold_captured", "coverage_ge_0_95", "overlay_complete", "never_below_profile", "measured_is_honest",
    "measured_share", "false_open_max_deg", "unknown_where_unobservable", "loop_residual_lt_0_25", "focal_err_lt_0_5pct", "north_err_lt_1",
    "north_sigma_honest", "live_fill_p95_le_1000", "pass",
]

NEW_KEYS = ["overlay.before_closure", "focal.f_lock_error_fraction", "focal.f_lock_error_fraction_true_fx",
            "loop.match_zncc", "loop.why"]


def rotate_about(vector, axis, deg):
    """`vector` turned `deg` degrees about the unit `axis` (Rodrigues), written here and not taken from the scorer."""
    v, k, a = np.asarray(vector, float), np.asarray(axis, float), math.radians(deg)
    return [float(x) for x in v * math.cos(a) + np.cross(k, v) * math.sin(a) + k * (k @ v) * (1.0 - math.cos(a))]


def pitched(event, deg):
    """The event's basis turned `deg` degrees about its own `right` axis: every angle but `right`'s moves by `deg`."""
    basis = event["basis"]
    return dict(event, basis={
        "right": basis["right"],
        "up": rotate_about(basis["up"], basis["right"], deg),
        "forward": rotate_about(basis["forward"], basis["right"], deg),
    })


def with_diagnostics(name, loop=None, focal=None, drop_match=False):
    """A copy of the main case's ideal result whose diagnostics carry the given extra loop and focal keys."""
    result = sp.copy_result(sp.shared()["main"]["ideal"], name)
    diagnostics = sp.read_json(result / "diagnostics.json")
    diagnostics["loop"].update(loop or {})
    diagnostics["focal"].update(focal or {})
    if drop_match:
        diagnostics["loop"]["match"] = None
    sp.write_json(result / "diagnostics.json", diagnostics)
    return result


def score_main(result):
    return score.score_case(sp.shared()["main"]["case"], result)


def dotted(scores, path):
    value = scores
    for part in path.split("."):
        value = value[part]
    return value


class BeforeClosure(unittest.TestCase):
    """`overlay.before_closure`: the moving frames before the closing frame, raw."""

    BEFORE_DEG, AT_DEG, AFTER_DEG = 0.5, 5.0, 2.0

    def closed_at_a_middle_keyframe(self):
        """The main case's ideal result with the ring closing at a keyframe in the middle of the pan, a 0.5 degree pitch
        error on every frame before the closing frame, 5 degrees on the closing frame and 2 degrees after it."""
        main = sp.shared()["main"]
        result = sp.copy_result(main["ideal"], "w163-before")
        diagnostics = sp.read_json(result / "diagnostics.json")
        late = len(diagnostics["keyframes"]) // 2
        diagnostics["loop"]["match"] = {"early_kf": 0, "late_kf": late}
        sp.write_json(result / "diagnostics.json", diagnostics)
        closing = next(k["frame_id"] for k in diagnostics["keyframes"] if k["id"] == late)
        events = [json.loads(line) for line in (result / "events.jsonl").read_text().splitlines()]
        at = next(i for i, e in enumerate(events) if e["frame_id"] == closing)
        edited = [pitched(e, self.BEFORE_DEG if i < at else self.AT_DEG if i == at else self.AFTER_DEG)
                  for i, e in enumerate(events)]
        (result / "events.jsonl").write_text("\n".join(json.dumps(e) for e in edited) + "\n", encoding="utf-8")
        return result, closing

    def test_only_the_frames_before_the_closing_frame_are_counted(self):
        """The error is 0.5 degrees on every frame before the closing frame, 5 on it and 2 after: the block holds the
        0.5, and the run's own moving block still holds the 2 (nothing that exists moves).

        MUTATION: the restriction removed (every moving frame counted): the median and p95 read 2.0.
        MUTATION: the closing frame counted with the frames before it: the maximum reads 5.0.
        """
        result, closing = self.closed_at_a_middle_keyframe()
        scores = score_main(result)
        before = scores["overlay"]["before_closure"]
        self.assertEqual(before["closing_frame_id"], closing)
        for key in ("median_deg", "p95_deg", "max_deg", "max_forward_deg", "max_up_deg"):
            self.assertAlmostEqual(before["moving"][key], self.BEFORE_DEG, places=6, msg=key)
        self.assertAlmostEqual(before["moving"]["max_right_deg"], 0.0, places=6)
        whole = scores["overlay"]["moving"]
        self.assertAlmostEqual(whole["p95_deg"], self.AFTER_DEG, places=6)
        self.assertAlmostEqual(whole["max_deg"], self.AT_DEG, places=6)

    def test_it_is_the_raw_overlay_not_the_ring_scaled_one(self):
        """A closure that measured a residual turns the frames back in `after_ring_scale`; this block does not."""
        result, _ = self.closed_at_a_middle_keyframe()
        diagnostics = sp.read_json(result / "diagnostics.json")
        diagnostics["loop"]["pre_deg"] = [0.0, 0.0, 3.0]
        sp.write_json(result / "diagnostics.json", diagnostics)
        scores = score_main(result)
        self.assertIn("after_ring_scale", scores["overlay"])
        self.assertAlmostEqual(scores["overlay"]["before_closure"]["moving"]["p95_deg"], self.BEFORE_DEG, places=6)

    def test_no_image_match_means_no_closing_frame(self):
        """No `loop.match`: the value is null, and the key is there (a recorded absence, not a missing field)."""
        scores = score_main(with_diagnostics("w163-nomatch", drop_match=True))
        self.assertIn("before_closure", scores["overlay"])
        self.assertIsNone(scores["overlay"]["before_closure"])

    def test_a_match_that_names_no_keyframe_or_no_frame_is_null(self):
        """A `late_kf` that is not a keyframe, and a closing keyframe whose frame has no event line, have no closing
        frame to cut at: null, never the whole run presented as 'before'."""
        result = with_diagnostics("w163-nokf", loop={"match": {"early_kf": 0, "late_kf": 9999}})
        self.assertIsNone(score_main(result)["overlay"]["before_closure"])
        result = sp.copy_result(sp.shared()["main"]["ideal"], "w163-noevent")
        diagnostics = sp.read_json(result / "diagnostics.json")
        late = diagnostics["loop"]["match"]["late_kf"]
        closing = next(k["frame_id"] for k in diagnostics["keyframes"] if k["id"] == late)
        events = [json.loads(line) for line in (result / "events.jsonl").read_text().splitlines()]
        kept = [e for e in events if e["frame_id"] != closing]
        (result / "events.jsonl").write_text("\n".join(json.dumps(e) for e in kept) + "\n", encoding="utf-8")
        self.assertIsNone(score_main(result)["overlay"]["before_closure"])


class MalformedClosingFrame(unittest.TestCase):
    """A `loop.match` or `keyframes` not shaped as the contract says gives no closing frame, and no error.

    The lookup runs for every pan case, including rings that never closed by image, so a lookup that raised would crash
    `score_case` on results that never reached it before. It fails toward the stricter figure: with no closing frame there
    is no `after_ring_scale`, and `overlay_moving_p95_lt_1` grades the raw overlay.

    The base is a ring that otherwise closes by image with a 3 degree residual over a 3 degree yaw ramp: raw p95 over 1
    (the gate fails), ring-scaled p95 near 0 (the gate passes), so the only reason a malformed entry removes the ring scale
    is the entry.

    MUTATION: the old inline lookup (`k["id"] == late`): the malformed cases raise KeyError or TypeError.
    MUTATION: the `isinstance(match, dict)` check removed: the non-dict match raises.
    MUTATION: the `isinstance(k, dict)` check removed: the non-dict keyframe entries raise.
    """

    def base(self, name):
        result = ramped_result(name)
        diagnostics = sp.read_json(result / "diagnostics.json")
        late = diagnostics["loop"]["match"]["late_kf"]
        at = next(i for i, k in enumerate(diagnostics["keyframes"]) if k["id"] == late)
        return result, diagnostics, at

    def scored(self, result, diagnostics):
        sp.write_json(result / "diagnostics.json", diagnostics)
        return score_main(result)

    def test_the_unedited_ring_has_a_ring_scale_and_passes_the_gate(self):
        """The control: without it the cases below could not fail for the right reason."""
        result, diagnostics, _ = self.base("w163-malformed-control")
        scores = self.scored(result, diagnostics)
        self.assertIn("after_ring_scale", scores["overlay"])
        self.assertIsNotNone(scores["overlay"]["before_closure"])
        self.assertGreater(scores["overlay"]["moving"]["p95_deg"], 1.0)
        self.assertTrue(scores["gates"]["overlay_moving_p95_lt_1"])

    def test_a_malformed_closing_frame_is_no_closing_frame_and_the_raw_overlay_grades(self):
        """Each malformation: no raise, a null `before_closure`, no `after_ring_scale`, and the gate FAILS because the
        raw figure (p95 over 1) grades instead of the ring-scaled one."""
        malformations = {
            "the late keyframe's entry has no id": lambda d, at: d["keyframes"][at].pop("id"),
            "the late keyframe's entry has no frame_id": lambda d, at: d["keyframes"][at].pop("frame_id"),
            "the late keyframe's entry is not an object": lambda d, at: d["keyframes"].__setitem__(at, "not a keyframe"),
            "loop.match is not an object": lambda d, at: d["loop"].__setitem__("match", [5, d["loop"]["match"]["late_kf"]]),
        }
        for index, (name, damage) in enumerate(malformations.items()):
            with self.subTest(name):
                result, diagnostics, at = self.base(f"w163-malformed-{index}")
                damage(diagnostics, at)
                scores = self.scored(result, diagnostics)
                self.assertIsNone(scores["overlay"]["before_closure"])
                self.assertNotIn("after_ring_scale", scores["overlay"])
                self.assertGreater(scores["overlay"]["moving"]["p95_deg"], 1.0)
                self.assertFalse(scores["gates"]["overlay_moving_p95_lt_1"])

    def test_an_entry_that_is_not_the_late_keyframe_and_is_malformed_is_skipped(self):
        """Stray entries ahead of the real ones (not an object, an object with no id) do not hide the closing frame."""
        control, diagnostics, _ = self.base("w163-stray-control")
        closing = score_main(control)["overlay"]["before_closure"]["closing_frame_id"]
        result, diagnostics, _ = self.base("w163-stray")
        diagnostics["keyframes"][:0] = ["not a keyframe", {}, {"frame_id": "f999999"}]
        scores = self.scored(result, diagnostics)
        self.assertEqual(scores["overlay"]["before_closure"]["closing_frame_id"], closing)
        self.assertIn("after_ring_scale", scores["overlay"])
        self.assertTrue(scores["gates"]["overlay_moving_p95_lt_1"])


class LockFocal(unittest.TestCase):
    """`focal.f_lock_error_fraction`: the lock's focal against the closed focal's reference."""

    def setUp(self):
        self.frames = pan_frames(20.0)
        self.ids = [f["frame_id"] for f in self.frames]
        self.effective = score._effective_fx(camera_dict(), READOUT_MS, self.frames, self.ids)

    def focal(self, f_closed_px, closure_pct, method="image", with_key=True):
        focal = {"f_norm": f_closed_px / SHORT_PX, "state": "closed"}
        if with_key:
            focal["closure_pct"] = closure_pct
        diagnostics = {"focal": focal, "loop": {"closed": True, "method": method},
                       "keyframes": [{"frame_id": i} for i in self.ids]}
        return score._score_focal(diagnostics, camera_dict(), READOUT_MS, self.frames)

    def test_the_lock_is_recovered_from_the_closed_focal_and_the_percent(self):
        """The lock sat 8 percent under the effective focal and the closure moved it to 0.2 percent over, so the
        report's `closure_pct` is `(fClosed / fLock - 1) * 100` = 8.913. The lock comes back as `fClosed / (1 + pct / 100)`:
        8.0 percent off. The three wrong ways to read the percent give 0.2 (the closed focal), 9.13 (`f * (1 + pct / 100)`)
        and 89.9 (the percent read as a fraction), each far from 8.0 at the nine places asserted.

        MUTATION: the lock read as the closed focal: 0.002.
        MUTATION: `f * (1 + pct / 100)`: 0.0913.
        MUTATION: `f / (1 + pct)`: 0.899.
        """
        lock_px, closed_px = 0.92 * self.effective, 1.002 * self.effective
        pct = (closed_px / lock_px - 1.0) * 100.0
        block = self.focal(closed_px, pct)
        self.assertAlmostEqual(pct, 8.913, places=3)
        self.assertAlmostEqual(block["error_fraction"], 0.002, places=9)
        self.assertAlmostEqual(block["f_lock_error_fraction"], 0.08, places=9)
        self.assertEqual(block["graded_against"], "effective_fx")

    def test_the_true_focal_variant_is_against_the_truth_fx(self):
        """Under a rolling shutter the effective focal is not the truth fx: the second fraction is against the truth."""
        lock_px, closed_px = 0.92 * self.effective, 1.002 * self.effective
        pct = (closed_px / lock_px - 1.0) * 100.0
        block = self.focal(closed_px, pct)
        self.assertAlmostEqual(block["f_lock_error_fraction_true_fx"], abs(lock_px - CAM.fx) / CAM.fx, places=9)
        self.assertAlmostEqual(block["error_fraction_true_fx"], abs(closed_px - CAM.fx) / CAM.fx, places=9)
        self.assertGreater(abs(block["f_lock_error_fraction"] - block["f_lock_error_fraction_true_fx"]), 0.005)

    def test_a_closure_that_did_not_happen_leaves_the_lock_the_measured_focal(self):
        """`closure_pct` null (closed by gyro, or not closed): the focal the report carries IS the lock, so the two
        fractions are equal, for both references."""
        for method in ("gyro", None):
            with self.subTest(method=method):
                block = self.focal(CAM.fx * 1.0024, None, method=method)
                self.assertEqual(block["f_lock_error_fraction"], block["error_fraction"])
                self.assertEqual(block["f_lock_error_fraction_true_fx"], block["error_fraction_true_fx"])
                self.assertAlmostEqual(block["f_lock_error_fraction"], 0.0024, places=6)

    def test_a_percent_that_cannot_be_a_closure_is_not_used(self):
        """A percent at or under -100 would put the lock at or below zero, and a bool, a string or NaN is not a number:
        null, not a number made of nothing."""
        for bad in (-100.0, -250.0, True, "3.0", float("nan"), float("inf")):
            with self.subTest(pct=bad):
                block = self.focal(self.effective, bad)
                self.assertIsNone(block["f_lock_error_fraction"])
                self.assertIsNone(block["f_lock_error_fraction_true_fx"])

    def test_no_key_at_all_is_unknown_not_equal(self):
        """A diagnostics written before the key existed says nothing about the lock: null, not 'equal to the closed
        focal', which would read as a lock that happened to be exact."""
        block = self.focal(self.effective, None, with_key=False)
        self.assertIsNone(block["f_lock_error_fraction"])
        self.assertIsNone(block["f_lock_error_fraction_true_fx"])

    def test_no_focal_at_all_is_null(self):
        block = score._score_focal({"focal": {"closure_pct": 3.0}}, camera_dict(), READOUT_MS, self.frames)
        self.assertIsNone(block["f_lock_error_fraction"])
        self.assertIsNone(block["f_lock_error_fraction_true_fx"])


class LoopRecord(unittest.TestCase):
    """`loop.match_zncc` and `loop.why`: copied through."""

    def test_they_are_copied_through_and_the_floor_is_not_in_the_simulator(self):
        """The report does not carry the floor (`ACCEPT.closureZnccMin`, provisional), so there is no margin: a second
        copy of a provisional number in the simulator would be a number nothing keeps."""
        scores = score_main(with_diagnostics("w163-copy", loop={"match_zncc": 0.9731, "why": None}))
        self.assertEqual(scores["loop"]["match_zncc"], 0.9731)
        self.assertIsNone(scores["loop"]["why"])
        self.assertNotIn("match_zncc_margin", scores["loop"])
        scores = score_main(with_diagnostics("w163-copy-why", loop={"match_zncc": 0.835, "why": "low-zncc"}))
        self.assertEqual(scores["loop"]["match_zncc"], 0.835)
        self.assertEqual(scores["loop"]["why"], "low-zncc")

    def test_a_value_of_the_wrong_kind_is_not_copied(self):
        """A bool or a string where a number belongs, a number where a reason belongs: null."""
        scores = score_main(with_diagnostics("w163-badkinds", loop={"match_zncc": True, "why": 7}))
        self.assertIsNone(scores["loop"]["match_zncc"])
        self.assertIsNone(scores["loop"]["why"])
        scores = score_main(with_diagnostics("w163-badkinds2", loop={"match_zncc": "0.97"}))
        self.assertIsNone(scores["loop"]["match_zncc"])


class OldResults(unittest.TestCase):
    """A result written before this package has none of the three keys."""

    def test_a_result_written_before_the_keys_scores_with_every_new_field_null(self):
        """`sim.ideal` writes diagnostics without them. The focal and loop fields are null and nothing raises. The
        overlay record reads only keys the diagnostics always had (`loop.match`, `keyframes`), so an old result that
        has a match has a record, and its numbers are the scorer's own.

        MUTATION: a missing key raises (`closure_pct` read with `[]`): the scoring itself raises KeyError.
        """
        main = sp.shared()["main"]
        diagnostics = sp.read_json(main["ideal"] / "diagnostics.json")
        self.assertNotIn("closure_pct", diagnostics["focal"])
        self.assertNotIn("match_zncc", diagnostics["loop"])
        self.assertNotIn("why", diagnostics["loop"])
        scores = main["scores"]
        for path in NEW_KEYS[1:]:
            with self.subTest(path=path):
                self.assertIsNone(dotted(scores, path))
        self.assertIsNotNone(scores["overlay"]["before_closure"], "the ideal result has a closing frame")

    def test_a_legacy_case_gains_no_key(self):
        """A case with no pan route is scored exactly as it always was and writes the same keys: no `loop`, no
        `focal`, no `before_closure`."""
        main = sp.shared()["main"]
        case = sp.copy_case(main["case"], "w163-legacy")
        (case / "truth" / "route.json").unlink()
        manifest = sp.read_json(case / "manifest.json")
        manifest["grading"] = {}
        sp.write_json(case / "manifest.json", manifest)
        result = sp.copy_result(main["ideal"], "w163-legacy-result")
        sp.write_json(result / "horizon.json", {"bins": 30, "points": [{"az": 6.0 + 12 * i, "alt": 5.0} for i in range(30)]})
        scores = score.score_case(case, result)
        self.assertNotIn("before_closure", scores["overlay"])
        self.assertNotIn("loop", scores)
        self.assertNotIn("focal", scores)


class NoNewGate(unittest.TestCase):
    """The three records are reported and gated by nothing (#1416, #1417)."""

    def test_the_gate_key_set_is_the_one_on_main(self):
        """MUTATION: a gate added for one of the new fields (`closure_match_ok`): the key set differs."""
        self.assertEqual(list(sp.shared()["main"]["scores"]["gates"]), MAIN_GATE_KEYS)

    def test_extreme_values_move_no_verdict(self):
        """A lock 50 percent off, a match that read 0.0 and a reason: every verdict is the ideal result's."""
        main = sp.shared()["main"]
        scores = score_main(with_diagnostics(
            "w163-extreme", loop={"match_zncc": 0.0, "why": "low-zncc"}, focal={"closure_pct": 50.0}))
        self.assertEqual(scores["gates"], main["scores"]["gates"])
        self.assertGreater(scores["focal"]["f_lock_error_fraction"], 0.3)


class ScoresFile(unittest.TestCase):
    def test_the_new_fields_are_in_scores_json(self):
        """The records are in the file `score_case` writes, not only in the dict it returns."""
        main = sp.shared()["main"]
        result = with_diagnostics("w163-file", loop={"match_zncc": 0.99, "why": None}, focal={"closure_pct": 2.0})
        score_main(result)
        written = json.loads((result / "scores.json").read_text(encoding="utf-8"))
        self.assertEqual(written["loop"]["match_zncc"], 0.99)
        self.assertIsNotNone(written["focal"]["f_lock_error_fraction"])
        self.assertIsNotNone(written["overlay"]["before_closure"])
        self.assertEqual(set(written["gates"]), set(main["scores"]["gates"]))


if __name__ == "__main__":
    unittest.main()
