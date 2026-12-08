# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Say which server test files one shard of the CI `server` job runs (WP 8.11).

    python tools/ci/shard_tests.py --shard K --of N

prints the test files of shard K of N, one per line, relative to server/ (the
job's working directory).

    ASTRODECK_TEST_SHARD=K/N PYTHONPATH=../tools/ci pytest -p shard_tests tests

is what the job runs (WP 15.8, #1407): this file is also a pytest plugin that
skips the files of the other shards, so pytest walks the directory once. Handing
it the shard's ~420 files as arguments cost a directory walk per file (120 s of
collection against 10 s), on every xdist worker. The plugin asks the placement
function below, so the printed list and the skipped files cannot disagree. With
the variable unset (a plain `pytest`) nothing is skipped; a malformed value stops
the session.

    python tools/ci/shard_tests.py --record <pytest-output.txt>... --of N --label <text>

rewrites tools/ci/shard-weights.json from the `--durations` lists the job keeps
on main as the `server-durations-<shard>` artifacts (all the shards of one run
together). Do it when the shards have drifted apart: the three jobs' wall times
in a run show it, and the weights are the only thing that moves. It refuses
unless it is given the output of all N shards, each with its pytest summary line,
and unless fewer than 15% of the test files on disk are in none of them.

The scheme. A file is never split across shards (module-scoped fixtures), and
the shards are balanced by measured time:

  - A file in the weight table is placed by longest-first greedy packing over the
    TABLE's files: heaviest first, each onto the lightest shard so far, ties
    broken by the file name. The packing reads the table and N, never the tree,
    so adding, renaming or deleting a test file moves no recorded file.
  - A file the table does not know is placed by a hash of its path, which reads
    nothing but the path. A new file therefore never reshuffles anything and never
    fails the job; it is only balanced by luck until the table is re-recorded,
    and the tool says on stderr how many files that applies to.

The partition holds with any table, including none: every file is placed exactly
once, for any N. Standard library only: it runs before anything is installed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple, NoReturn

DEFAULT_TESTS_DIR = Path(__file__).resolve().parents[2] / "server" / "tests"
DEFAULT_WEIGHTS = Path(__file__).resolve().with_name("shard-weights.json")

# Seconds given to a file whose tests are all under pytest's 0.005 s duration
# cut-off: collecting and importing it is not free.
FLOOR_S = 0.1

# --record refuses when more than this share of the test files on disk are in none
# of the outputs. Measured 2026-12-01 on CI run 46481041066: 4.5% for the three
# outputs of a complete record, 35% to 37% for any two of them.
MAX_FLOOR_SHARE = 0.15

# The last line pytest prints, "6318 passed, 223 skipped in 496.14s (0:08:16)",
# with or without the "=" rule around it. A shard that was cut off has none.
SUMMARY = re.compile(r"^(?:=+ )?\d+ [A-Za-z][A-Za-z0-9 ,]* in \d+(?:\.\d+)?s\b", re.M)

PATTERNS = ("test_*.py", "*_test.py")

# The plugin reads its shard from here, as K/N: unset means no shard.
SELECTION_ENV = "ASTRODECK_TEST_SHARD"
SELECTION = re.compile(r"([1-9][0-9]*)/([1-9][0-9]*)")
DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)s (?:call|setup|teardown)\s+(tests/\S+?\.py)(?:::|\s|$)")


def test_files(tests_dir: Path) -> list[str]:
    """The files pytest collects under `tests_dir`, as `tests/...` paths, sorted."""
    found = {p for pattern in PATTERNS for p in tests_dir.rglob(pattern)
             if "__pycache__" not in p.parts}
    return sorted("tests/" + p.relative_to(tests_dir).as_posix() for p in found)


def load_weights(path: Path) -> dict[str, float]:
    """The recorded seconds per test file; none when the table is missing."""
    if not path.is_file():
        return {}
    return {f: float(w) for f, w in json.loads(path.read_text(encoding="utf-8"))["weights"].items()}


def assignment(weights: dict[str, float], n: int) -> dict[str, int]:
    """Shard (1..n) of every file in the table: heaviest first onto the lightest shard.

    Weights are packed as whole tenths of a second so the sums are exact.
    """
    totals = [0] * n
    placed = {}
    for tenths, name in sorted((-round(w * 10), f) for f, w in weights.items()):
        lightest = min(range(n), key=lambda i: (totals[i], i))
        totals[lightest] -= tenths
        placed[name] = lightest + 1
    return placed


def fallback_shard(path: str, n: int) -> int:
    """Shard (1..n) of a file the table does not know: a hash of the path alone."""
    digest = hashlib.sha1(path.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % n + 1


def shard_files(files: Iterable[str], shard: int, n: int, weights: dict[str, float]) -> list[str]:
    """The files of shard `shard` of `n`, sorted."""
    placed = assignment(weights, n)
    return sorted(f for f in files
                  if (placed[f] if f in placed else fallback_shard(f, n)) == shard)


def ignored_files(files: list[str], shard: int, n: int, weights: dict[str, float]) -> list[str]:
    """The files pytest must skip so that it runs shard `shard` of `n`: all the others, sorted."""
    mine = set(shard_files(files, shard, n, weights))
    return sorted(f for f in files if f not in mine)


def parse_selection(text: str) -> tuple[int, int]:
    """(shard, n) from the `K/N` of SELECTION_ENV; ValueError unless 1 <= K <= N, written plainly."""
    m = SELECTION.fullmatch(text)
    if not m or int(m.group(1)) > int(m.group(2)):
        raise ValueError("%r is not a shard selection: write K/N with 1 <= K <= N, for example 2/3" % text)
    return int(m.group(1)), int(m.group(2))


# pytest plugin half (`-p shard_tests`, with this directory on PYTHONPATH). The
# job hands pytest the tests directory and this selection instead of ~420 explicit
# file paths, which pytest collects a directory walk apiece (#1407). The files a
# shard skips come from the same placement function as the printed list above.
_ignored: frozenset[Path] = frozenset()


def _refuse(message: str) -> NoReturn:
    import pytest
    raise pytest.UsageError("%s: %s" % (SELECTION_ENV, message))


def pytest_configure(config) -> None:
    """Read the selection; a malformed one, or one with no test files to partition, stops the session.

    An absent selection ignores nothing. A selection that finds no files under
    `<rootdir>/tests` would skip nothing and run the whole suite as "shard K".
    """
    global _ignored
    text = os.environ.get(SELECTION_ENV)
    if text is None:
        _ignored = frozenset()
        return
    try:
        shard, n = parse_selection(text)
    except ValueError as e:
        _refuse(str(e))
    tests_dir = Path(config.rootpath) / "tests"
    files = test_files(tests_dir)
    if not files:
        _refuse("%s selects shard %d of %d but there are no test files under %s"
                % (text, shard, n, tests_dir))
    skipped = ignored_files(files, shard, n, load_weights(DEFAULT_WEIGHTS))
    _ignored = frozenset(tests_dir.parent / f for f in skipped)


def pytest_ignore_collect(collection_path: Path) -> bool | None:
    return True if collection_path in _ignored else None


def parse_durations(text: str) -> dict[str, float]:
    """Seconds per test file from a pytest `--durations` list (call, setup and teardown added)."""
    totals: dict[str, float] = {}
    for line in text.splitlines():
        m = DURATION.match(line)
        if m:
            totals[m.group(2)] = totals.get(m.group(2), 0.0) + float(m.group(1))
    return {f: round(s, 2) for f, s in totals.items()}


def merge_durations(parts: Iterable[dict[str, float]]) -> dict[str, float]:
    """The shards of one run ran disjoint files, so merging is adding."""
    merged: dict[str, float] = {}
    for part in parts:
        for f, s in part.items():
            merged[f] = merged.get(f, 0.0) + s
    return merged


def weights_from(files: Iterable[str], durations: dict[str, float]) -> dict[str, float]:
    """A weight for every file in the tree, to a tenth of a second, at least FLOOR_S."""
    return {f: max(FLOOR_S, round(durations.get(f, 0.0), 1)) for f in files}


def write_weights(path: Path, label: str, weights: dict[str, float], outputs: int) -> None:
    body = {"recorded_from": label, "outputs": outputs, "weights": dict(sorted(weights.items()))}
    text = json.dumps(body, indent=0, ensure_ascii=True) + "\n"
    path.write_bytes(text.encode("ascii"))


class RecordRefused(Exception):
    """--record was given less than a whole run; the message says what is missing."""


class RecordResult(NamedTuple):
    outputs: int
    floor_files: int
    total_files: int


def check_outputs(texts: list[str], names: list[str], n: int) -> None:
    """Refuse unless exactly `n` outputs were given and every one holds a pytest summary line."""
    if len(texts) != n:
        raise RecordRefused("--of %d: got %d output files; give the output of every shard" % (n, len(texts)))
    bare = [name for text, name in zip(texts, names) if not SUMMARY.search(text)]
    if bare:
        raise RecordRefused("%s has no pytest summary line (a cut-off or cancelled shard?); %d of %d outputs are complete"
                            % (", ".join(bare), n - len(bare), n))


def record(logs: list[Path], label: str, tests_dir: Path, weights_path: Path,
           n: int, max_floor_share: float) -> RecordResult:
    texts = [p.read_text(encoding="utf-8", errors="replace") for p in logs]
    check_outputs(texts, [p.name for p in logs], n)
    durations = merge_durations(parse_durations(text) for text in texts)
    files = test_files(tests_dir)
    unseen = [f for f in files if f not in durations]
    if files and len(unseen) / len(files) > max_floor_share:
        raise RecordRefused("%d of %d test files (%.1f%%) are in none of the %d outputs and would get the %.1f s floor; "
                            "the limit is %.0f%%; pass --max-floor-share to accept"
                            % (len(unseen), len(files), 100.0 * len(unseen) / len(files), n, FLOOR_S, 100.0 * max_floor_share))
    write_weights(weights_path, label, weights_from(files, durations), n)
    return RecordResult(n, len(unseen), len(files))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shard", type=int, help="the shard to print, 1..N")
    parser.add_argument("--of", type=int, dest="total", help="N, the number of shards")
    parser.add_argument("--record", type=Path, nargs="+", metavar="PYTEST_OUTPUT",
                        help="rewrite the weight table from these --durations lists")
    parser.add_argument("--label", help="what --record was taken from (a CI run), kept in the table")
    parser.add_argument("--max-floor-share", type=float, default=MAX_FLOOR_SHARE,
                        help="--record: the share of test files allowed in no output; 1 accepts any share")
    parser.add_argument("--tests-dir", type=Path, default=DEFAULT_TESTS_DIR)
    parser.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
    args = parser.parse_args(argv)

    if args.record:
        if not args.label:
            parser.error("--record needs --label")
        if args.total is None:
            parser.error("--record needs --of N, the number of shards the run had")
        try:
            result = record(args.record, args.label, args.tests_dir, args.weights,
                            args.total, args.max_floor_share)
        except RecordRefused as e:
            print("shard_tests: refused: %s" % e, file=sys.stderr)
            return 2
        print("recorded %d test files from %d outputs; %d got the %.1f s floor (%.1f%%)"
              % (result.total_files, result.outputs, result.floor_files, FLOOR_S,
                 100.0 * result.floor_files / max(result.total_files, 1)), file=sys.stderr)
        return 0
    if args.shard is None or args.total is None:
        parser.error("give --shard K --of N, or --record")
    if args.total < 1 or not 1 <= args.shard <= args.total:
        parser.error("--shard must be between 1 and --of, and --of at least 1")

    files = test_files(args.tests_dir)
    weights = load_weights(args.weights)
    mine = shard_files(files, args.shard, args.total, weights)
    if not mine:
        print("shard %d of %d has no test files" % (args.shard, args.total), file=sys.stderr)
        return 1
    unrecorded = sum(1 for f in files if f not in weights)
    if unrecorded:
        print("%d of %d test files have no recorded weight and are placed by hash; "
              "re-record with --record" % (unrecorded, len(files)), file=sys.stderr)
    sys.stdout.write("".join(f + "\n" for f in mine))
    return 0


if __name__ == "__main__":
    sys.exit(main())
