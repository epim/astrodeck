# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A live retry of a POOL's set-aside candidate is idempotent (#1336).

The classic and #/next pool controls keep a local "retry queued" set so a
second press is not offered at rows the run has yet to take up. That set is
lost when the inspector is closed and reopened, and the button is live again;
this holds that a press then is harmless: the engine queues a candidate once
however many times it is asked, answers the same labels, and the route's
answer for it is the same.

RED under mutant "a second press queues it again" (``if pid not in
self._pending_retries:`` in `SequenceEngine.retry_set_aside` made ``if
True:``), observed:

    AssertionError: a second press queued the candidate again
"""
from __future__ import annotations

import types

from _simhub import sim_hub  # noqa: F401
from test_w5_pool_group import GID, pool_plan
from astrodeck.sequence import SequenceEngine
from astrodeck.sequence.group_rules import GroupRun
from astrodeck.sequence.session import Session


def test_pressing_a_pools_retry_twice_queues_the_candidate_once(sim_hub):
    eng = SequenceEngine(sim_hub)
    plan = pool_plan("priority")
    eng.plan = plan
    eng._session = Session(name="unit", plan=plan)
    eng._group_runs[GID] = GroupRun(
        {t.id: eng._panel_name(t) for t in plan.targets}, max_failed_visits=3)
    eng._group_runs[GID].set_aside_panel("high", "gave up", kind="rejects")
    eng._task = types.SimpleNamespace(done=lambda: False)
    assert eng.running, "premise"

    first = eng.retry_set_aside(GID)
    assert first == {"live": True, "queued": ["High"]}
    again = eng.retry_set_aside(GID)
    assert again == first, "the second answer names the same candidate"
    assert eng._pending_retries == ["high"], (
        "a second press queued the candidate again")


# ------------------------------------------------- the recorded running answer
import json  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402

import test_wp12_3_pool_set_aside_progress as wp12_3  # noqa: E402

RUNNING_FIXTURE = (Path(__file__).resolve().parent / "fixtures"
                   / "flow_progress_pool_running.json")


def _running_answer() -> dict:
    """The real answer for a RUNNING session of a flow with a pool: no
    ``set_aside`` (the progress route lists those for a dormant session
    only) and the pool block's ``group_id``, which the live control joins to
    ``state.group.id`` by."""
    compiled, plan, session = wp12_3._world(members="M42, M13, M31",
                                            status="active")
    return wp12_3._answer(compiled, plan, session)


def test_the_running_answer_the_ui_reads_is_the_real_answer():
    """``fixtures/flow_progress_pool_running.json`` is what the WP 13.7 UI
    tests read, so the live control finds its pool by the SERVER's own
    ``group_id``. Rewrite it by running this case with
    ``WP13_7_REWRITE_FIXTURE=1``.

    RED under mutant "group_id published only for a dormant session with a
    record" (the rule before #1336): the answer's pool block has no
    ``group_id``, the recording differs and the live UI test has no group to
    name.
    """
    answer = json.loads(json.dumps(_running_answer()))
    block = next(b for b in answer["blocks"] if b["kind"] == "pool")
    assert block["group_id"] and "set_aside" not in block
    if os.environ.get("WP13_7_REWRITE_FIXTURE") == "1":
        RUNNING_FIXTURE.write_text(json.dumps(
            {"note": "The real flow_progress answer for a RUNNING session of "
                     "a flow with a pool. Rewritten by running tests/"
                     "test_wp13_7_live_pool_retry_twice.py::test_the_running_"
                     "answer_the_ui_reads_is_the_real_answer with "
                     "WP13_7_REWRITE_FIXTURE=1; that case holds it equal to "
                     "the real answer.",
             "response": answer}, indent=1, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n")
    recorded = json.loads(RUNNING_FIXTURE.read_text(encoding="utf-8"))
    assert recorded["response"] == answer, (
        "the recording is stale: rewrite it by running this case with "
        "WP13_7_REWRITE_FIXTURE=1")
    assert "RSN-4410" not in RUNNING_FIXTURE.read_text(encoding="utf-8")
