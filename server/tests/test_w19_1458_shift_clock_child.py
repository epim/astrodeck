# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1458: the replay clock reaches a ``python -c`` child through ``child_prelude``.

``tests/tools/shift_clock.py`` shifts the pytest process's wall clock. A child
interpreter loads no plugin, so a test that stores a night in the parent and
has a child judge it against "now" saw two clocks, and
``test_h4_seed_session_allow_list`` failed at every offset that put the parent
and the child on different sides of a local noon (the same class as #1070: a
value the shift cannot reach). These tests pin the helper and the one test that
met the defect, with no dependence on the hour they run at:

* the child's clock reads the shift when the prelude is prepended, and the
  real clock when it is not (the control);
* an unset or blank variable gives an empty prelude;
* the h4 control test, run in an inner pytest a whole day ahead of the real
  clock, passes. A day ahead is the one offset that puts the parent on the
  night after the child's at any hour of any day, so it is red without the
  prelude and green with it, whatever the hour of this run.

Named mutant: ``child_prelude`` returns "" (never shifts the child). Killed by
test_a_child_with_the_prelude_reads_the_shifted_clock and by
test_the_h4_control_passes_a_day_ahead_of_the_real_clock.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_SERVER = Path(__file__).resolve().parents[1]
_TOOLS = Path(__file__).resolve().parent / "tools"

#: Seconds the child's reading may sit from the expected instant. The child
#: starts a Python interpreter between the parent's read and its own.
_SLACK_S = 30.0
_DAY_S = 86400


def _shift_clock():
    spec = importlib.util.spec_from_file_location(
        "w19_1458_shift_clock", _TOOLS / "shift_clock.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _child_time(prelude: str) -> float:
    done = subprocess.run(
        [sys.executable, "-c", prelude + "import time\nprint(repr(time.time()))\n"],
        capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-600:]
    return float(done.stdout.strip().splitlines()[-1])


def test_a_child_with_the_prelude_reads_the_shifted_clock():
    """The child's ``time.time()`` reads the shift ahead of the real clock.
    With the prelude gone (the named mutant) it reads real time and the
    first assertion fails by about half a day."""
    shift = 12 * 3600.0
    prelude = _shift_clock().child_prelude({"ASTRODECK_SHIFT_CLOCK_S": str(shift)})
    assert prelude.strip(), "no prelude for a shifted run"
    real = time.time()
    assert abs(_child_time(prelude) - (real + shift)) < _SLACK_S


def test_a_child_without_the_prelude_reads_the_real_clock():
    """CONTROL: the premise of #1458. Nothing shifts a bare child, so the
    prelude is what makes the first test's reading differ from this one's."""
    real = time.time()
    assert abs(_child_time("") - real) < _SLACK_S


@pytest.mark.parametrize("raw", [None, "", "   "], ids=["unset", "empty", "blank"])
def test_an_unset_or_blank_variable_gives_an_empty_prelude(raw):
    env = {} if raw is None else {"ASTRODECK_SHIFT_CLOCK_S": raw}
    assert _shift_clock().child_prelude(env) == ""


def test_a_malformed_value_is_refused_in_the_parent():
    with pytest.raises(pytest.UsageError):
        _shift_clock().child_prelude({"ASTRODECK_SHIFT_CLOCK_S": "3h"})


def test_the_h4_control_passes_a_day_ahead_of_the_real_clock():
    """Run the h4 control test in an inner pytest with the clock a day ahead.
    Without the prelude the parent stores its run on the night after the
    child's, ``--nights-ago 1`` puts it on the child's tonight, and
    seed_session refuses it ("a run ... still falls on tonight's observing
    night"). With it both processes read the same clock and the run moves
    back a night."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("PYTEST_") and k != "ASTRODECK_SHIFT_CLOCK_S"}
    env["PYTHONPATH"] = os.pathsep.join([str(_TOOLS), str(_SERVER)])
    env["ASTRODECK_SHIFT_CLOCK_S"] = str(_DAY_S)
    node = ("tests/test_h4_seed_session_allow_list.py::"
            "test_a_directory_server_ctl_marked_is_accepted_and_the_spy_sees_the_store")
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-n", "0",
         "-p", "shift_clock", node],
        cwd=_SERVER, env=env, capture_output=True, text=True, timeout=240)
    out = done.stdout[-1500:] + done.stderr[-500:]
    assert "shift_clock: wall clock +86400 s" in done.stdout, out
    assert done.returncode == 0 and "1 passed" in done.stdout, out
