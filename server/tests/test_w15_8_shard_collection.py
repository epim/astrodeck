# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A server shard collects the tests directory once and skips the other shards'
files, instead of being handed ~420 explicit paths (WP 15.8, #1407).

pytest collects every explicit file argument by walking the whole directory
again (Session.collect re-runs the directory's collect() once per file
argument, building a Module for every file in it), so 423 paths cost 120 s
where the directory costs 10 s, on every xdist worker. The job now passes
``tests`` and selects its shard with ``-p shard_tests`` and
``ASTRODECK_TEST_SHARD=K/N``; the partition is tools/ci/shard_tests.py's own
placement function, called by the plugin hook, so there is one rule.

These cases run real child sessions over a small tree, since what is under test
is what a session collects. The same comparison over the real tree takes about
two minutes per shard and is a probe, not a test. Its result, measured with this
file in the tree (1267 test files): 6541 + 6475 + 7434 = 20450 ids over the three
shards, none in two shards, equal to the ids of the explicit-path route for each
shard and to a plain ``pytest tests`` (20440 before this file's 10 ids).

MUTANTS: the plugin ignoring nothing turns the partition case RED (every shard
collects every id); ignoring one file too many turns it RED (an id in no
shard); accepting a malformed selection turns the malformed case RED; dropping
the empty-directory guard turns its case RED (a session that runs everything).
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_TOOLS = _REPO / "tools" / "ci"
_SPEC = importlib.util.spec_from_file_location("_shard_tests_under_test", _TOOLS / "shard_tests.py")
_shard_tests = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_shard_tests)

_FILES = {
    "tests/test_alpha.py": 2,
    "tests/test_bravo.py": 1,
    "tests/test_charlie.py": 3,
    "tests/test_delta.py": 1,
    "tests/test_echo.py": 2,
    "tests/test_foxtrot.py": 1,
    "tests/sub/test_golf.py": 2,
    "tests/sub/test_hotel_test.py": 1,
    "tests/sub/hotel_test.py": 1,
}
_WEIGHTS = _shard_tests.load_weights(_shard_tests.DEFAULT_WEIGHTS)
_NOT_TEST_FILES = ("tests/helper.py", "tests/sub/_support.py")


def _test_source(count: int) -> str:
    return "".join("def test_case_%d():\n    pass\n\n" % i for i in range(count))


@pytest.fixture(scope="module")
def tree(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("w15_8_tree")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    for rel, count in _FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_test_source(count), encoding="utf-8")
    for rel in _NOT_TEST_FILES:
        (root / rel).write_text("def test_not_collected():\n    raise SystemExit\n", encoding="utf-8")
    return root


def _session(root: Path, selection: str | None, *extra: str,
             target: str = "tests") -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTEST_", "ASTRODECK_TEST_SHARD"))}
    env["PYTHONPATH"] = str(_TOOLS)
    if selection is not None:
        env["ASTRODECK_TEST_SHARD"] = selection
    args = [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
            "-p", "shard_tests", *extra, target]
    return subprocess.run(args, cwd=root, env=env, capture_output=True, text=True, timeout=120)


def _ids(out: subprocess.CompletedProcess) -> set[str]:
    assert out.returncode == 0, out.stdout + out.stderr
    return {line for line in out.stdout.splitlines() if "::" in line}


def _ids_of_files(files) -> set[str]:
    return {"%s::test_case_%d" % (f, i) for f in files for i in range(_FILES[f])}


def test_a_session_with_no_shard_selected_collects_every_test(tree):
    assert _ids(_session(tree, None)) == _ids_of_files(_FILES)


@pytest.mark.parametrize("total", [2, 3])
def test_each_test_is_collected_by_exactly_one_shard(tree, total):
    every = _ids_of_files(_FILES)
    seen: list[set[str]] = []
    for shard in range(1, total + 1):
        got = _ids(_session(tree, "%d/%d" % (shard, total)))
        mine = _shard_tests.shard_files(list(_FILES), shard, total, _WEIGHTS)
        assert got == _ids_of_files(mine), (shard, total)
        seen.append(got)
    assert set().union(*seen) == every
    assert sum(len(s) for s in seen) == len(every)


def test_a_shard_selected_under_xdist_collects_what_it_does_alone(tree):
    alone = _ids(_session(tree, "2/3"))
    assert alone
    assert _ids(_session(tree, "2/3", "-n", "2")) == alone


@pytest.mark.parametrize("selection", ["0/3", "4/3", "x", "", "1/0", "1/3/5"])
def test_a_malformed_selection_fails_the_session_and_collects_nothing(tree, selection):
    out = _session(tree, selection)
    assert out.returncode != 0, out.stdout
    assert not [line for line in out.stdout.splitlines() if "::" in line]
    assert "ASTRODECK_TEST_SHARD" in out.stdout + out.stderr


def test_a_selection_in_a_root_with_no_tests_directory_stops_the_session(tmp_path):
    # Nothing to partition there: without the guard the session would run every
    # test while claiming to be shard 2 of 3.
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_here.py").write_text(_test_source(1), encoding="utf-8")
    out = _session(tmp_path, "2/3", target=".")
    assert out.returncode != 0, out.stdout
    assert not [line for line in out.stdout.splitlines() if "::" in line]
    assert str(tmp_path / "tests") in out.stdout + out.stderr
