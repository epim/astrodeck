# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Tests for tools/ci/shard_tests.py and the ratchet that keeps the `server` job's shards in step (WP 8.11).

Run with: python -B -m unittest discover -s tools/ci -p 'test_*.py'
The partition cases run over the real server/tests tree and need no install;
the workflow ratchet needs PyYAML (the `changes` job installs it).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

import shard_tests  # noqa: E402
from test_changed_areas import load_ci  # noqa: E402

TESTS_DIR = REPO / "server" / "tests"
SHARD_COUNTS = (1, 2, 3, 4)

# A small recorded table: weights in seconds, two heavy files and a tail.
TABLE = {
    "tests/test_a.py": 120.0, "tests/test_b.py": 110.0, "tests/test_c.py": 60.0,
    "tests/test_d.py": 50.0, "tests/test_e.py": 20.0, "tests/test_f.py": 10.0,
    "tests/test_g.py": 5.0, "tests/test_h.py": 1.0,
}


def shards_of(files, n, weights):
    """{file: shard} as the tool prints it: one pass over every shard."""
    placed = {}
    for k in range(1, n + 1):
        for f in shard_tests.shard_files(files, k, n, weights):
            placed.setdefault(f, []).append(k)
    return placed


def real_weights():
    return shard_tests.load_weights(shard_tests.DEFAULT_WEIGHTS)


class RealTreePartitionTests(unittest.TestCase):
    """Every test file under server/tests lands in exactly one shard."""

    @classmethod
    def setUpClass(cls):
        cls.files = shard_tests.test_files(TESTS_DIR)
        cls.weights = real_weights()

    def assert_partition(self, n, weights):
        placed = shards_of(self.files, n, weights)
        lost = sorted(set(self.files) - set(placed))
        self.assertEqual(lost, [], "test files in no shard (n=%d)" % n)
        twice = sorted(f for f, ks in placed.items() if len(ks) != 1)
        self.assertEqual(twice, [], "test files in more than one shard (n=%d)" % n)
        self.assertEqual(sum(len(shard_tests.shard_files(self.files, k, n, weights))
                             for k in range(1, n + 1)), len(self.files))

    def test_each_file_is_in_exactly_one_shard_for_every_shard_count(self):
        for n in SHARD_COUNTS:
            self.assert_partition(n, self.weights)

    def test_the_partition_holds_with_no_recorded_weights_at_all(self):
        # Every file takes the hash fallback.
        for n in SHARD_COUNTS:
            self.assert_partition(n, {})

    def test_the_partition_holds_with_half_the_files_unrecorded(self):
        half = {f: w for i, (f, w) in enumerate(sorted(self.weights.items())) if i % 2 == 0}
        for n in SHARD_COUNTS:
            self.assert_partition(n, half)

    def test_the_files_are_the_ones_pytest_would_collect_from_the_tree(self):
        # pytest's default patterns, found without the tool's own walker.
        expected = sorted({"tests/" + p.relative_to(TESTS_DIR).as_posix()
                           for pattern in ("test_*.py", "*_test.py")
                           for p in TESTS_DIR.rglob(pattern)
                           if "__pycache__" not in p.parts})
        self.assertEqual(self.files, expected)
        self.assertGreater(len(self.files), 1000)

    def test_a_single_shard_is_the_whole_tree(self):
        self.assertEqual(shard_tests.shard_files(self.files, 1, 1, self.weights), self.files)

    def test_no_shard_is_empty(self):
        for n in SHARD_COUNTS:
            for k in range(1, n + 1):
                self.assertTrue(shard_tests.shard_files(self.files, k, n, self.weights), (k, n))


class StabilityTests(unittest.TestCase):
    def test_adding_a_file_moves_no_other_file(self):
        before = ["tests/test_%s.py" % c for c in "abcdefgh"]
        for n in SHARD_COUNTS:
            old = shards_of(before, n, TABLE)
            for new_file in ("tests/test_new.py", "tests/test_aaa_first.py", "tests/test_zzz_last.py"):
                new = shards_of(before + [new_file], n, TABLE)
                for f in before:
                    self.assertEqual(new[f], old[f], (n, new_file, f))

    def test_removing_a_file_moves_no_other_file(self):
        files = ["tests/test_%s.py" % c for c in "abcdefgh"]
        for n in SHARD_COUNTS:
            full = shards_of(files, n, TABLE)
            for gone in files:
                rest = shards_of([f for f in files if f != gone], n, TABLE)
                for f, ks in rest.items():
                    self.assertEqual(ks, full[f], (n, gone, f))

    def test_a_recorded_file_does_not_depend_on_which_unrecorded_files_exist(self):
        recorded = list(TABLE)
        for n in SHARD_COUNTS:
            alone = shards_of(recorded, n, TABLE)
            crowded = shards_of(recorded + ["tests/test_x%d.py" % i for i in range(50)], n, TABLE)
            for f in recorded:
                self.assertEqual(crowded[f], alone[f], (n, f))

    def test_a_file_with_no_recorded_weight_does_not_fail_and_lands_in_a_real_shard(self):
        for n in SHARD_COUNTS:
            placed = shards_of(["tests/test_brand_new.py"], n, TABLE)
            self.assertEqual(len(placed["tests/test_brand_new.py"]), 1)
            self.assertIn(placed["tests/test_brand_new.py"][0], range(1, n + 1))

    def test_the_fallback_is_a_pure_function_of_the_path(self):
        # Pinned: sha1 is the same in every process and on every platform,
        # where Python's own hash() is salted per process.
        for path, expected in (("tests/test_brand_new.py", [2, 2, 2]),
                               ("tests/test_other_new.py", [1, 2, 1]),
                               ("tests/sub/test_deep.py", [2, 2, 4])):
            self.assertEqual([shard_tests.fallback_shard(path, n) for n in (2, 3, 4)], expected, path)

    def test_the_assignment_does_not_depend_on_the_order_the_files_arrive_in(self):
        files = ["tests/test_%s.py" % c for c in "abcdefgh"]
        for n in SHARD_COUNTS:
            self.assertEqual(shards_of(files, n, TABLE), shards_of(list(reversed(files)), n, TABLE))


class BalanceTests(unittest.TestCase):
    def loads(self, n):
        weights = real_weights()
        assigned = shard_tests.assignment(weights, n)
        totals = [0.0] * n
        for f, w in weights.items():
            totals[assigned[f] - 1] += w
        return totals

    def test_the_recorded_weights_balance_every_shard_count_within_two_percent(self):
        for n in (2, 3, 4):
            totals = self.loads(n)
            mean = sum(totals) / n
            self.assertLessEqual(max(totals), mean * 1.02, (n, [round(t) for t in totals]))
            self.assertGreaterEqual(min(totals), mean * 0.98, (n, [round(t) for t in totals]))

    def test_the_table_records_time_not_a_count(self):
        weights = real_weights()
        self.assertGreater(len(weights), 1000)
        self.assertGreater(max(weights.values()), 60.0)
        self.assertTrue(all(w > 0 for w in weights.values()))
        self.assertTrue(all(f.startswith("tests/") and f.endswith(".py") for f in weights))


class CommandLineTests(unittest.TestCase):
    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-B", str(HERE / "shard_tests.py"), *args],
                              capture_output=True, text=True)

    def test_a_shard_prints_its_files_one_per_line_relative_to_server(self):
        out = self.run_tool("--shard", "2", "--of", "3")
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.split()
        self.assertGreater(len(lines), 100)
        self.assertTrue(all(re.fullmatch(r"tests/\S+\.py", line) for line in lines))
        self.assertEqual(lines, sorted(lines))

    def test_the_three_shards_printed_by_the_tool_are_the_whole_tree(self):
        got = []
        for k in (1, 2, 3):
            got.extend(self.run_tool("--shard", str(k), "--of", "3").stdout.split())
        self.assertEqual(sorted(got), shard_tests.test_files(TESTS_DIR))

    def test_a_shard_outside_one_to_the_total_is_refused_and_prints_nothing(self):
        for args in (("--shard", "0", "--of", "3"), ("--shard", "4", "--of", "3"),
                     ("--shard", "1", "--of", "0")):
            out = self.run_tool(*args)
            self.assertNotEqual(out.returncode, 0, args)
            self.assertEqual(out.stdout, "", args)

    def test_files_missing_from_the_table_are_counted_on_stderr_and_do_not_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "server" / "tests"
            tests.mkdir(parents=True)
            for name in ("test_one.py", "test_two.py", "helper.py"):
                (tests / name).write_text("", encoding="utf-8")
            weights = Path(tmp) / "weights.json"
            weights.write_text(json.dumps({"weights": {"tests/test_one.py": 3.0}}), encoding="utf-8")
            out = self.run_tool("--shard", "1", "--of", "1", "--tests-dir", str(tests),
                                "--weights", str(weights))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.split(), ["tests/test_one.py", "tests/test_two.py"])
            self.assertIn("1 of 2 test files have no recorded weight", out.stderr)


class SelectionTests(unittest.TestCase):
    """The `K/N` the job puts in ASTRODECK_TEST_SHARD is read strictly."""

    def test_a_selection_is_the_shard_slash_the_total(self):
        self.assertEqual(shard_tests.parse_selection("1/3"), (1, 3))
        self.assertEqual(shard_tests.parse_selection("3/3"), (3, 3))
        self.assertEqual(shard_tests.parse_selection("1/1"), (1, 1))
        self.assertEqual(shard_tests.parse_selection("12/20"), (12, 20))

    def test_a_malformed_selection_is_refused_not_read_as_a_shard(self):
        for text in ("0/3", "4/3", "x", "1/0", "", "1/", "/3", "1/3/5", "-1/3", "1/-3",
                     " 1/3", "1/3 ", "1/3\n", "01/3", "1.5/3", "1:3", "1", "all"):
            with self.assertRaises(ValueError, msg=repr(text)):
                shard_tests.parse_selection(text)


class IgnoredFilesTests(unittest.TestCase):
    """What a shard hands pytest to skip is every other shard's files, so the
    directory is walked once and each file is still run by exactly one shard."""

    @classmethod
    def setUpClass(cls):
        cls.files = shard_tests.test_files(TESTS_DIR)
        cls.weights = real_weights()

    def kept_by(self, files, n, weights):
        kept = {f: [] for f in files}
        for k in range(1, n + 1):
            skipped = set(shard_tests.ignored_files(files, k, n, weights))
            self.assertLessEqual(skipped, set(files), (k, n))
            for f in files:
                if f not in skipped:
                    kept[f].append(k)
        return kept

    def test_every_test_file_is_run_by_exactly_one_shard_for_every_shard_count(self):
        for n in SHARD_COUNTS:
            kept = self.kept_by(self.files, n, self.weights)
            self.assertEqual([f for f, ks in kept.items() if not ks], [], "run by no shard (n=%d)" % n)
            self.assertEqual([f for f, ks in kept.items() if len(ks) > 1], [], "run twice (n=%d)" % n)

    def test_what_a_shard_skips_is_the_complement_of_what_it_runs(self):
        for n in SHARD_COUNTS:
            for k in range(1, n + 1):
                mine = shard_tests.shard_files(self.files, k, n, self.weights)
                skipped = shard_tests.ignored_files(self.files, k, n, self.weights)
                self.assertEqual(sorted(mine + skipped), self.files, (k, n))
                self.assertEqual(set(mine) & set(skipped), set(), (k, n))

    def test_a_single_shard_skips_nothing(self):
        self.assertEqual(shard_tests.ignored_files(self.files, 1, 1, self.weights), [])

    def test_a_file_with_no_recorded_weight_is_run_by_exactly_one_shard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "tests"
            (tests / "sub").mkdir(parents=True)
            for name in ("test_known.py", "test_never_recorded.py", "sub/test_deep_new.py"):
                (tests / name).write_text("", encoding="utf-8")
            files = shard_tests.test_files(tests)
            table = {"tests/test_known.py": 3.0}
            for n in SHARD_COUNTS:
                kept = self.kept_by(files, n, table)
                self.assertEqual({f: len(ks) for f, ks in kept.items()}, {f: 1 for f in files}, n)


class PluginTests(unittest.TestCase):
    """The tool is also the pytest plugin the job loads (`-p shard_tests`): the
    partition the hook applies is the one the tool prints, from the same function."""

    ROOT = REPO / "server"

    def tearDown(self):
        self.configure(None)

    def configure(self, selection):
        with mock.patch.dict(os.environ):
            os.environ.pop(shard_tests.SELECTION_ENV, None)
            if selection is not None:
                os.environ[shard_tests.SELECTION_ENV] = selection
            shard_tests.pytest_configure(SimpleNamespace(rootpath=self.ROOT))

    def ignored(self, files):
        return sorted(f for f in files if shard_tests.pytest_ignore_collect(self.ROOT / f) is True)

    def test_with_no_shard_selected_nothing_is_ignored(self):
        self.configure(None)
        self.assertEqual(self.ignored(shard_tests.test_files(TESTS_DIR)), [])

    def test_a_selected_shard_ignores_the_files_of_the_other_shards_and_nothing_else(self):
        files = shard_tests.test_files(TESTS_DIR)
        weights = real_weights()
        for n in (2, 3):
            for k in range(1, n + 1):
                self.configure("%d/%d" % (k, n))
                self.assertEqual(self.ignored(files),
                                 shard_tests.ignored_files(files, k, n, weights), (k, n))
                for other in ("tests", "tests/conftest.py", "tests/_ratchet.py", "tests/fixtures"):
                    self.assertIsNone(shard_tests.pytest_ignore_collect(self.ROOT / other), other)

    @unittest.skipUnless(importlib.util.find_spec("pytest"),
                         "UsageError is pytest's; the server test runs this in a real session")
    def test_a_malformed_selection_stops_the_session_before_any_file_is_collected(self):
        for text in ("0/3", "4/3", "x", ""):
            with self.assertRaises(Exception, msg=repr(text)) as caught:
                self.configure(text)
            self.assertIn(shard_tests.SELECTION_ENV, str(caught.exception))

    @unittest.skipUnless(importlib.util.find_spec("pytest"),
                         "UsageError is pytest's; the server test runs this in a real session")
    def test_a_selection_with_no_test_files_to_partition_stops_the_session_naming_the_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "test_here.py").write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {shard_tests.SELECTION_ENV: "2/3"}):
                with self.assertRaises(Exception) as caught:
                    shard_tests.pytest_configure(SimpleNamespace(rootpath=Path(tmp)))
            self.assertIn(str(Path(tmp) / "tests"), str(caught.exception))


DURATIONS = """\
============================== slowest durations ===============================
29.83s call     tests/test_slow.py::test_one
10.00s setup    tests/test_slow.py::test_one
 2.50s call     tests/test_slow.py::TestK::test_two[a b-1]
1.25s teardown tests/test_slow.py::test_one
0.50s call     tests/test_quick.py::test_x
0.01s setup    tests/sub/test_deep.py::test_y

(22486 durations < 0.005s hidden.  Use -vv to show these durations.)
19179 passed, 584 skipped in 1030.40s (0:17:10)
"""


def shard_output(files, summary=True):
    """What one shard's pytest run leaves: a duration line per file, then the summary line.

    `files` are indexes into the 12 files of RecordTests.record_run's tests dir.
    """
    text = "".join("1.0s call     tests/test_f%02d.py::t\n" % i for i in files)
    return text + ("\n3 passed in 1.00s\n" if summary else "")


class RecordTests(unittest.TestCase):
    def test_the_durations_of_a_file_are_summed_over_calls_setups_and_teardowns(self):
        got = shard_tests.parse_durations(DURATIONS)
        self.assertEqual(got, {"tests/test_slow.py": 43.58, "tests/test_quick.py": 0.5,
                               "tests/sub/test_deep.py": 0.01})

    def test_a_file_that_has_no_listed_duration_still_gets_a_weight(self):
        weights = shard_tests.weights_from(["tests/test_slow.py", "tests/test_unlisted.py"],
                                           {"tests/test_slow.py": 43.58})
        self.assertEqual(weights["tests/test_slow.py"], 43.6)
        self.assertEqual(weights["tests/test_unlisted.py"], shard_tests.FLOOR_S)
        self.assertGreater(shard_tests.FLOOR_S, 0)

    def test_the_durations_of_several_shards_of_one_run_are_added_file_by_file(self):
        a = shard_tests.parse_durations("1.0s call     tests/test_a.py::t\n")
        b = shard_tests.parse_durations("2.0s call     tests/test_b.py::t\n")
        self.assertEqual(shard_tests.merge_durations([a, b]), {"tests/test_a.py": 1.0, "tests/test_b.py": 2.0})

    def test_record_writes_a_table_the_loader_reads_back_and_ends_in_a_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "server" / "tests"
            tests.mkdir(parents=True)
            (tests / "test_slow.py").write_text("", encoding="utf-8")
            (tests / "test_unlisted.py").write_text("", encoding="utf-8")
            log = Path(tmp) / "pytest-output.txt"
            log.write_text(DURATIONS, encoding="utf-8")
            out = Path(tmp) / "weights.json"
            code = shard_tests.main(["--record", str(log), "--of", "1", "--max-floor-share", "1",
                                     "--label", "a test run",
                                     "--tests-dir", str(tests), "--weights", str(out)])
            self.assertEqual(code, 0)
            raw = out.read_bytes()
            self.assertTrue(raw.endswith(b"\n"))
            self.assertNotIn(b"\r", raw)
            self.assertEqual(json.loads(raw)["recorded_from"], "a test run")
            self.assertEqual(shard_tests.load_weights(out),
                             {"tests/test_slow.py": 43.6, "tests/test_unlisted.py": shard_tests.FLOOR_S})

    def record_run(self, tmp, outputs, *extra):
        """Run the real script on `outputs` (a list of (name, text)) over a tests dir of 12 files.

        Returns the finished process and the path the table would be written to.
        """
        tests = Path(tmp) / "server" / "tests"
        tests.mkdir(parents=True)
        for i in range(12):
            (tests / ("test_f%02d.py" % i)).write_text("", encoding="utf-8")
        logs = []
        for name, text in outputs:
            log = Path(tmp) / name
            log.write_text(text, encoding="utf-8")
            logs.append(str(log))
        out = Path(tmp) / "weights.json"
        done = subprocess.run([sys.executable, "-B", str(HERE / "shard_tests.py"), "--record", *logs,
                               "--label", "x", "--tests-dir", str(tests), "--weights", str(out), *extra],
                              capture_output=True, text=True)
        return done, out

    def test_recording_from_two_of_three_outputs_refuses_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            done, out = self.record_run(tmp, [("a.txt", shard_output(range(0, 4))),
                                              ("b.txt", shard_output(range(4, 8)))], "--of", "3")
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("got 2 output files", done.stderr)
            self.assertIn("--of 3", done.stderr)
            self.assertFalse(out.exists())

    def test_more_outputs_than_shards_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            done, out = self.record_run(tmp, [("a.txt", shard_output(range(0, 3))),
                                              ("b.txt", shard_output(range(3, 6))),
                                              ("c.txt", shard_output(range(6, 9))),
                                              ("d.txt", shard_output(range(9, 12)))], "--of", "3")
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("got 4 output files", done.stderr)
            self.assertFalse(out.exists())

    def test_an_output_with_no_summary_line_is_refused_and_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            done, out = self.record_run(tmp, [("a.txt", shard_output(range(0, 4))),
                                              ("cut_off.txt", shard_output(range(4, 8), summary=False)),
                                              ("c.txt", shard_output(range(8, 12)))], "--of", "3")
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("cut_off.txt", done.stderr)
            self.assertIn("no pytest summary line", done.stderr)
            self.assertIn("2 of 3 outputs are complete", done.stderr)
            self.assertFalse(out.exists())

    def test_a_complete_record_writes_the_outputs_it_was_built_from_and_reports_the_floor(self):
        with tempfile.TemporaryDirectory() as tmp:
            done, out = self.record_run(tmp, [("a.txt", shard_output(range(0, 4))),
                                              ("b.txt", shard_output(range(4, 8))),
                                              ("c.txt", shard_output(range(8, 11)))], "--of", "3")
            self.assertEqual(done.returncode, 0, done.stderr)
            raw = out.read_bytes()
            self.assertEqual(json.loads(raw)["outputs"], 3)
            self.assertEqual(len(shard_tests.load_weights(out)), 12)
            self.assertIn("1 got the", done.stderr)
            self.assertTrue(raw.endswith(b"\n"))
            self.assertNotIn(b"\r", raw)

    def test_too_many_files_in_no_output_is_refused_unless_told_otherwise(self):
        with tempfile.TemporaryDirectory() as tmp:
            outputs = [("a.txt", shard_output(range(0, 2))), ("b.txt", shard_output(range(2, 3))),
                       ("c.txt", shard_output(range(3, 4)))]
            done, out = self.record_run(tmp, outputs, "--of", "3")
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("are in none of the 3 outputs", done.stderr)
            self.assertIn("limit is 15%", done.stderr)
            self.assertFalse(out.exists())
        with tempfile.TemporaryDirectory() as tmp:
            done, out = self.record_run(tmp, outputs, "--of", "3", "--max-floor-share", "1")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(out.exists())

    def test_record_without_of_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            done, out = self.record_run(tmp, [("a.txt", shard_output(range(0, 12)))])
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn("--record needs --of", done.stderr)
            self.assertFalse(out.exists())

    def test_the_summary_line_is_recognised_in_the_shapes_pytest_prints(self):
        for line in ("6318 passed, 223 skipped, 73 warnings in 496.14s (0:08:16)",
                     "6315 passed, 150 skipped, 6 warnings in 622.03s (0:10:22)",
                     "7179 passed, 255 skipped, 16 warnings, 2 subtests passed in 622.88s (0:10:22)",
                     "=== 1 failed, 2 passed in 3.00s ===",
                     "1 error in 0.5s"):
            self.assertIsNotNone(shard_tests.SUMMARY.search(line), line)
        for line in ("29.83s call     tests/test_slow.py::test_one",
                     "no tests ran in 0.01s"):
            self.assertIsNone(shard_tests.SUMMARY.search(line), line)


class WorkflowRatchetTests(unittest.TestCase):
    """The `server` job runs every shard, once, with one total."""

    def setUp(self):
        self.ci = load_ci()
        self.job = self.ci["jobs"]["server"]
        self.steps = {s.get("name", ""): s for s in self.job["steps"]}

    def total(self):
        return int(self.job["env"]["SHARD_TOTAL"])

    def test_the_job_keeps_its_id_and_names_each_leg_as_the_already_green_rule_reads_it(self):
        self.assertEqual(self.job["name"], "server (${{ matrix.shard }})")

    def test_the_matrix_covers_every_shard_index_from_one_to_the_total(self):
        self.assertEqual(self.job["strategy"]["matrix"], {"shard": list(range(1, self.total() + 1))})

    def test_the_matrix_does_not_stop_the_other_shards_on_a_failure(self):
        self.assertIs(self.job["strategy"]["fail-fast"], False)

    def test_the_total_is_more_than_one_and_at_most_four(self):
        self.assertIn(self.total(), (2, 3, 4))

    def test_pytest_collects_the_tests_directory_once_and_selects_its_shard_with_the_plugin(self):
        script = self.steps["pytest"]["run"]
        self.assertIn('%s="$SHARD/$SHARD_TOTAL"' % shard_tests.SELECTION_ENV, script)
        self.assertIn("PYTHONPATH=../tools/ci", script)
        self.assertEqual(self.steps["pytest"]["env"]["SHARD"], "${{ matrix.shard }}")
        self.assertRegex(script, r"pytest -q -n auto --durations=\"\$DURATIONS\" -o faulthandler_timeout=300 -p shard_tests tests 2>&1 \| tee pytest-output\.txt")
        self.assertIn("set -o pipefail", script)

    def test_pytest_is_not_handed_a_list_of_files(self):
        # 420 explicit paths cost a directory walk each (#1407): the job passes the directory.
        script = self.steps["pytest"]["run"]
        self.assertNotIn("$FILES", script)
        self.assertNotIn("shard_tests.py --shard", script)

    def test_the_only_total_a_step_gives_the_plugin_is_the_jobs_own(self):
        scripts = "\n".join(str(step.get("run", "")) for step in self.job["steps"])
        self.assertEqual(re.findall(r'%s="([^"]*)"' % shard_tests.SELECTION_ENV, scripts), ["$SHARD/$SHARD_TOTAL"])
        self.assertEqual(re.findall(r"--of", scripts), [])

    def test_pip_audit_runs_in_one_shard_only(self):
        audit = [s for n, s in self.steps.items() if n.startswith("pip-audit")]
        self.assertEqual(len(audit), 1)
        self.assertEqual(str(audit[0]["if"]).strip(), "matrix.shard == 1")

    def failure_step(self):
        steps = [s for s in self.job["steps"] if "dmesg" in str(s.get("run", ""))]
        self.assertEqual(len(steps), 1, "exactly one step reads the kernel log (#1485)")
        return steps[0]

    def test_a_failed_shard_prints_the_kernel_log_so_a_killed_worker_names_its_cause(self):
        # An xdist worker that dies with "node down: Not properly terminated" leaves no
        # Python traceback (#1278, #1485): an OOM kill is in the kernel log and nowhere else.
        step = self.failure_step()
        self.assertEqual(str(step["if"]).strip(), "failure()")
        script = step["run"]
        self.assertRegex(script, r"dmesg[^\n]*\|\s*tail -50")
        self.assertIn("journalctl -k", script)
        self.assertIn("free -m", script)

    def test_the_kernel_log_step_tolerates_a_runner_that_refuses_it_and_fails_nothing_itself(self):
        script = self.failure_step()["run"]
        self.assertIn("|| true", script)
        self.assertTrue(script.rstrip().endswith("exit 0"), script)

    def test_the_kernel_log_step_runs_after_pytest_and_before_the_audit(self):
        names = [s.get("name", "") for s in self.job["steps"]]
        step_name = self.failure_step()["name"]
        self.assertGreater(names.index(step_name), names.index("pytest"))
        self.assertLess(names.index(step_name), names.index("pip-audit (fail on a vulnerable dependency)"))

    def test_the_pytest_step_dumps_stacks_of_a_hung_worker(self):
        self.assertIn("-o faulthandler_timeout=300", self.steps["pytest"]["run"])

    def test_each_shard_keeps_its_own_duration_list_on_main(self):
        keep = self.steps["Keep the whole duration list (main only)"]
        self.assertIn("refs/heads/main", keep["if"])
        self.assertEqual(keep["with"]["name"], "server-durations-${{ matrix.shard }}")

    def test_the_job_still_runs_only_when_its_area_is_on_and_it_is_not_already_green(self):
        condition = str(self.job["if"])
        self.assertIn("needs.changes.outputs.server == 'true'", condition)
        self.assertIn("needs.changes.outputs.already-green-server != 'true'", condition)

    def test_ci_ok_waits_for_the_server_job_so_a_failed_shard_fails_it(self):
        needs = self.ci["jobs"]["ci-ok"]["needs"]
        self.assertIn("server", needs)


class LegNamesTests(unittest.TestCase):
    def test_the_legs_the_workflow_creates_are_named_server_k(self):
        job = load_ci()["jobs"]["server"]
        legs = [job["name"].replace("${{ matrix.shard }}", str(k)) for k in job["strategy"]["matrix"]["shard"]]
        self.assertEqual(legs, ["server (%d)" % k for k in range(1, len(legs) + 1)])


if __name__ == "__main__":
    unittest.main()
