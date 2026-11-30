# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A hung server test fails by name, inside a bound (#1310).

PR #1309 made ``ResumeArm.tick`` die of an AttributeError on a stand-in hub.
``test_control_continue_starts_first_and_resume_arm_is_refused`` awaited an
``asyncio.Event`` that only the dead tick would have set, so its shard hung
until CI cancelled it, and a cancelled shard names no test. ``conftest.py``'s
``_TestBound`` now fails a test that runs past ``TEST_BOUND_S`` with its own
node id in the report, and the session goes on.

The cases run a throwaway pytest session over a tiny suite whose conftest
loads the real ``_TestBound`` by path and gives it a bound of one or two
seconds, because a test that waits 180 s to prove a 180 s bound is the cost
this file exists to refuse. The two hang cases take about 4 and 6 real
seconds on a dev PC (child session start-up included).

MUTANT "the in-loop bound removed" (``pytest_runtest_call`` not wrapping the
test body, ``bounded = False``) -- RED, observed verbatim, case
``test_an_async_test_awaiting_nobody_fails_by_name``:

    AssertionError: a hung async test must fail, by name, and the run must go
    on: exit 70, ...

(The watchdog is what ends the run then, with its stacks and no report.)

MUTANT "the watchdog removed" (``_watching`` starting no thread) -- RED,
observed verbatim, case ``test_a_blocked_test_takes_its_worker_down_by_name``:

    Failed: the child run did not finish in 60 s: the bound did not fire

MUTANT "the waiter waits on the Event only" (``test_flows_continue_race.
_until_held`` awaiting ``held`` instead of ``asyncio.wait({held, tick}, ...)``)
-- RED, observed verbatim, case ``test_a_waiter_sees_the_exception_that_ended_
the_task_it_waits_on`` (the Event nobody sets, until the test's own 5 s guard):

    TimeoutError

Each mutant was applied to a byte backup of the file it changes and the file
was restored byte-identical (SHA-256 compared) afterwards.
"""
from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest

_CONFTEST = Path(__file__).resolve().parent / "conftest.py"

#: The outer limit of a child run. A healthy one ends in a few seconds; one
#: whose bound never fires ends here, and the test fails instead of hanging.
_OUTER_LIMIT_S = 60

_HUNG_ASYNC = '''\
import asyncio


async def _wait_for_nobody(event):
    await event.wait()


async def test_waits_for_nobody():
    await _wait_for_nobody(asyncio.Event())


async def test_slow_but_healthy():
    await asyncio.sleep(1.0)


async def test_whose_cleanup_raises_another_error():
    try:
        await _wait_for_nobody(asyncio.Event())
    finally:
        raise RuntimeError("cleanup failed")


def test_runs_after_it():
    pass
'''

_BLOCKED = '''\
import threading


def test_blocks_for_ever():
    threading.Event().wait()


def test_runs_beside_it():
    pass
'''


def _suite(tmp_path: Path, source: str, *, bound_s: float,
           grace_s: float) -> Path:
    """A suite of one file whose conftest registers the real ``_TestBound``
    with ``bound_s`` and ``grace_s``."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "pytest.ini").write_text(
        "[pytest]\naddopts =\nasyncio_mode = auto\n", encoding="utf-8")
    (suite / "conftest.py").write_text(
        "import importlib.util\n"
        "import pytest\n"
        "_spec = importlib.util.spec_from_file_location("
        f"'_astrodeck_suite_conftest', {str(_CONFTEST)!r})\n"
        "_mod = importlib.util.module_from_spec(_spec)\n"
        "_spec.loader.exec_module(_mod)\n"
        "\n"
        "@pytest.hookimpl(tryfirst=True)\n"
        "def pytest_configure(config):\n"
        "    config.pluginmanager.register(\n"
        f"        _mod._TestBound({bound_s!r}, {grace_s!r}), 'bound')\n",
        encoding="utf-8")
    (suite / "test_hang.py").write_text(source, encoding="utf-8")
    return suite


def _run(suite: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run pytest over ``suite``; a run that outlives ``_OUTER_LIMIT_S`` is
    killed with its workers and fails the calling test."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    child = subprocess.Popen(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
         *args, str(suite)],
        cwd=suite, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, start_new_session=(os.name != "nt"))
    try:
        out, _ = child.communicate(timeout=_OUTER_LIMIT_S)
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(child.pid)],
                           capture_output=True)
        else:
            os.killpg(child.pid, signal.SIGKILL)
        child.communicate()
        pytest.fail(f"the child run did not finish in {_OUTER_LIMIT_S} s: "
                    f"the bound did not fire")
    return subprocess.CompletedProcess(child.args, child.returncode, out)


def test_the_real_bound_is_registered_and_far_above_the_slowest_test(request):
    """The plugin conftest registers is the 180 s one: more than twice the
    80.9 s the slowest healthy test took on a runner (#1292), and on unless
    ``ASTRODECK_TEST_BOUND_S`` says otherwise."""
    plugin = request.config.pluginmanager.get_plugin("astrodeck-test-bound")
    assert plugin is not None, "conftest registers no per-test bound"
    if "ASTRODECK_TEST_BOUND_S" not in os.environ:
        assert plugin.bound_s == 180.0
        assert plugin.bound_s >= 2 * 80.9
        assert plugin.grace_s >= 2 * 30.0
        assert plugin.enabled


def test_the_environment_can_turn_the_bound_off_for_a_debugger(request):
    """``ASTRODECK_TEST_BOUND_S=0`` disables both bounds, and an unset
    variable leaves the default."""
    plugin = request.config.pluginmanager.get_plugin("astrodeck-test-bound")
    type_of_plugin = type(plugin)
    assert type_of_plugin(0).enabled is False
    assert type_of_plugin(0.5).enabled is True
    conftest = sys.modules[type_of_plugin.__module__]
    assert conftest._test_bound_s({}) == conftest.TEST_BOUND_S
    assert conftest._test_bound_s({"ASTRODECK_TEST_BOUND_S": "0"}) == 0.0


def test_an_async_test_awaiting_nobody_fails_by_name(tmp_path):
    """An async test awaits an Event nobody sets, with the bound at 2 s for
    this run. The outer run finishes, the report names the test and the
    await it hung on, the exit code is a failure, a test that takes half the
    bound passes, and the test after the hung one still runs."""
    suite = _suite(tmp_path, _HUNG_ASYNC, bound_s=2.0, grace_s=30.0)
    run = _run(suite, "-n0")
    out = run.stdout
    assert run.returncode == 1 and "2 failed, 2 passed" in out, (
        f"a hung async test must fail, by name, and the run must go on: "
        f"exit {run.returncode}, {out[-1200:]}")
    assert "FAILED test_hang.py::test_waits_for_nobody" in out, out[-1200:]
    assert "HungTest" in out and "was still running 2 s after it started" in out
    assert re.search(r'line 5, in _wait_for_nobody\n.*locks\.py", line \d+, '
                     r'in wait', out), (
        f"the report must name the await the test hung on: {out[-1200:]}")
    assert "RuntimeError: cleanup failed" in out
    assert out.count("Captured stderr call") == 2 and out.count(
        "TEST BOUND: test_hang.py::test_whose_cleanup_raises_another_error"
    ) == 1, (f"a test that raises another error in its cleanup must still "
             f"report what hung, under its captured stderr: {out[-2500:]}")
    assert "FAILED test_hang.py::test_slow_but_healthy" not in out, (
        "a slow healthy test must not be failed by the bound")


def test_a_blocked_test_takes_its_worker_down_by_name(tmp_path):
    """A sync test blocks on a lock nobody releases, which the in-loop bound
    cannot reach. Under xdist the watchdog prints every thread's stack and
    takes the worker down, the controller names the test as failed, and the
    other test passes."""
    suite = _suite(tmp_path, _BLOCKED, bound_s=1.0, grace_s=1.0)
    run = _run(suite, "-n", "2")
    out = run.stdout
    assert run.returncode == 1, f"exit {run.returncode}, {out[-1500:]}"
    assert re.search(r"FAILED test_hang.py::test_blocks_for_ever", out), (
        f"the report must name the hung test: {out[-1500:]}")
    assert "1 passed" in out, out[-1500:]
    assert "TEST BOUND: test_hang.py::test_blocks_for_ever (call)" in out, (
        f"the stacks must say which test and phase: {out[-1500:]}")
    assert "test_blocks_for_ever" in out.split("TEST BOUND:")[1], (
        f"the thread stacks must show the test's own line: {out[-1500:]}")


async def test_a_waiter_sees_the_exception_that_ended_the_task_it_waits_on():
    """``test_flows_continue_race._until_held`` waits for a tick to reach a
    hook, and when the tick dies of an AttributeError first it raises that
    AttributeError, at once, instead of waiting for an Event only the dead
    tick would have set."""
    from test_flows_continue_race import _until_held

    async def dies() -> None:
        raise AttributeError("'_ArmHub' object has no attribute 'new_method'")

    tick = asyncio.create_task(dies())
    with pytest.raises(AttributeError, match="no attribute 'new_method'"):
        await asyncio.wait_for(_until_held(asyncio.Event(), tick), 5.0)


async def test_a_waiter_returns_when_the_tick_reaches_the_hook():
    """The healthy case: the tick sets the Event, the waiter returns, and the
    tick goes on."""
    from test_flows_continue_race import _until_held

    inside = asyncio.Event()
    release = asyncio.Event()

    async def holds() -> None:
        inside.set()
        await release.wait()

    tick = asyncio.create_task(holds())
    await asyncio.wait_for(_until_held(inside, tick), 5.0)
    assert not tick.done(), "the waiter must not wait for the tick to end"
    release.set()
    await asyncio.wait_for(tick, 5.0)
