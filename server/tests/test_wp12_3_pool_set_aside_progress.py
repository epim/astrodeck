# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A dormant session's set-aside POOL candidates reach the progress answer
(#1245; backlog wave 12, WP 12.3; #600, #727).

``POST /api/sequence/retry-set-aside`` clears tonight's set-aside CANDIDATES
of a pool as it clears the panels of a mosaic (WP 5.1c), but
``progress._set_aside_tonight`` listed rows for blocks with a ``grid`` only,
so a pool block listed none and no surface could draw the control. A POOL
block of a DORMANT session now carries ``set_aside`` too, and beside it
``group_id``, the pool group's id, which the retry needs (``group`` null would
retry every mosaic as well).

What is graded:

* the candidate is listed by name, with no cell (``row`` and ``col`` null, as
  the same candidate's entry in ``panels`` has them) and ``for_now``; the block
  names the pool's group;
* ONLY WHAT THE ROUTE WOULD CLEAR is listed: the rules of the mosaic listing
  carry over, plus one that is new for a pool: its candidate must be a member
  of a plan group (a pool the compile ungrouped, because a candidate name
  repeats, is a set of plain targets the route's ``t.mosaic_group in groups``
  skips, so a row for it would be a button that answers 409);
* a pool with nothing set aside is the answer it was: no ``set_aside`` and no
  ``group_id`` (every existing pin and allow-list stays as it is);
* the entry carries words and flags only (the route is ``CAP_VIEW_STATUS``);
* a mosaic block of the same flow is listed exactly as before.

THE CLOCK IS PINNED TWICE (#682): ``now`` is a constant and the night the
records are stamped with is ``night_key`` of that same constant.

Named mutant: the pool branch of ``_set_aside_tonight`` made a no-op (the
grid-only listing). Second mutant: ``group_id`` left off the pool block. Each
was run from a byte backup of ``astrodeck/flows/progress.py`` in the WP's
scratch directory, restored and sha256-compared; the failures are quoted in
the cases they turn red.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from astrodeck.events import night_key
from astrodeck.flows.compile import compile_plan
from astrodeck.flows.models import FlowEdge, FlowGraph, FlowNode
from astrodeck.flows.progress import flow_progress
from astrodeck.flows.to_plan import to_sequence_plan
from astrodeck.sequence.session import Session, SessionFrame

FLOW = "flow-wp12-3-pool-set-aside"
NOW = 1_790_000_000.0
TONIGHT = night_key(NOW)
LAST_NIGHT = night_key(NOW - 24 * 3600.0)
#: Made-up free text the answer must never carry.
REASON = "RSN-4410 hit the floor near the made-up marker"

assert TONIGHT != LAST_NIGHT


def _n(nid, ntype, x=0.0, y=0.0, **params):
    return FlowNode(id=nid, type=ntype, x=x, y=y, params=params)


def _e(a, ap, b, bp):
    return FlowEdge(**{"from": a, "fromPort": ap, "to": b, "toPort": bp})


def _graph(members: str = "M42, M13") -> FlowGraph:
    """A POOL of catalogue names with one capture, then a 2x2 mosaic with one
    capture, so a block that lists the same way as before sits beside it."""
    return FlowGraph(
        nodes=[_n("p", "pool", members=members, minAlt=0, moonSep=0,
                  maxHA=0),
               _n("pc", "capture", x=50, filter="L", exposure=60, gain=100,
                  bin="1", count=5, goal=0),
               _n("m", "target", x=100, name="M16", ra="18h 18m 48s",
                  dec="-13 49 00", rotation=30, angle="Rotate to PA",
                  rows=2, cols=2, overlap=25, fovX=2.0, fovY=1.33,
                  counts="Accepted subs"),
               _n("mc", "capture", x=150, filter="Ha", exposure=300,
                  gain=100, bin="1", count=4, goal=0)],
        edges=[_e("p", "target", "pc", "run"),
               _e("pc", "complete", "m", "arm"),
               _e("m", "target", "mc", "run")])


def _world(*, members="M42, M13", status="dormant", frames=()):
    graph = _graph(members)
    compiled = compile_plan(graph, "n")
    plan, _ = to_sequence_plan(compiled, graph, flow_id=FLOW)
    plan = plan.model_copy(update={"count_mode": "accepted"})
    session = Session(id="session-wp12-3", status=status, nights=[TONIGHT],
                      plan=plan, frames=list(frames), origin="flow",
                      origin_id=FLOW)
    return compiled, plan, session


def _is_pool_member(plan, target) -> bool:
    return any(g.id == target.mosaic_group and g.kind == "pool"
               for g in plan.groups)


def _pool_members(plan):
    return [t for t in plan.targets if _is_pool_member(plan, t)]


def _answer(compiled, plan, session, *, now=NOW):
    return flow_progress(compiled, plan, session, flow_id=FLOW, now=now)


def _pool_block(answer):
    return next(b for b in answer["blocks"] if b["kind"] == "pool")


def _mosaic_block(answer):
    return next(b for b in answer["blocks"] if "grid" in b)


def _fill(target, n):
    return [SessionFrame(target_id=target.id, step_id=target.steps[0].id,
                         auto_accepted=True) for _ in range(n)]


def test_a_pool_candidate_set_aside_tonight_is_listed():
    """M42 was struck out for rejects tonight and M13 was not. The pool block
    lists M42 alone: its id, its name, no cell, ``for_now`` false, and the
    block names the pool group the retry takes.

    RED under mutant "grid-only listing" (the pool branch of
    ``_set_aside_tonight`` a no-op), observed:

        KeyError: 'set_aside'
    """
    compiled, plan, session = _world()
    first, second = _pool_members(plan)
    session.note_set_aside(first.id, REASON, night=TONIGHT, kind="rejects",
                           ts=NOW - 600.0)
    block = _pool_block(_answer(compiled, plan, session))
    assert block["set_aside"] == [
        {"target_id": first.id, "name": first.name, "row": None,
         "col": None, "for_now": False}]
    assert block["group_id"] == first.mosaic_group == second.mosaic_group
    assert any(g.id == block["group_id"] and g.kind == "pool"
               for g in plan.groups), "the id is a group of the plan"


def test_the_pool_block_names_its_group():
    """RED under mutant "group_id omitted from the pool block" (rows listed,
    the ``group_id`` assignment removed), observed:

        KeyError: 'group_id'
    """
    compiled, plan, session = _world()
    member = _pool_members(plan)[0]
    session.note_set_aside(member.id, REASON, night=TONIGHT, kind="floor")
    block = _pool_block(_answer(compiled, plan, session))
    assert block["group_id"] == member.mosaic_group


def test_candidates_are_listed_in_rank_order():
    compiled, plan, session = _world()
    first, second = _pool_members(plan)
    for m in (second, first):
        session.note_set_aside(m.id, REASON, night=TONIGHT, kind="floor")
    block = _pool_block(_answer(compiled, plan, session))
    assert [e["target_id"] for e in block["set_aside"]] == [
        p["target_id"] for p in block["panels"]]


def test_for_now_follows_the_engines_flag():
    """A timed centring record with no expiry yet tonight is for now; a floor
    record is for the night; a centring record that expired and was set aside
    again is for the night; an expired one alone is not standing."""
    compiled, plan, session = _world(members="M42, M13, M31")
    a, b, c = _pool_members(plan)
    session.note_set_aside(a.id, REASON, night=TONIGHT, kind="centring",
                           ts=NOW - 100.0)
    session.note_set_aside(b.id, REASON, night=TONIGHT, kind="floor",
                           ts=NOW - 100.0)
    session.note_set_aside(c.id, REASON, night=TONIGHT, kind="centring",
                           ts=NOW - 5000.0)
    session.note_set_aside_expired(c.id, night=TONIGHT)
    got = {e["target_id"]: e["for_now"]
           for e in _pool_block(_answer(compiled, plan, session))["set_aside"]}
    assert got == {a.id: True, b.id: False}
    session.note_set_aside(c.id, REASON, night=TONIGHT, kind="centring",
                           ts=NOW - 100.0)
    got = {e["target_id"]: e["for_now"]
           for e in _pool_block(_answer(compiled, plan, session))["set_aside"]}
    assert got == {a.id: True, b.id: False, c.id: False}


def _nothing_listed(answer) -> bool:
    block = _pool_block(answer)
    return "set_aside" not in block


def test_with_no_clock_nothing_is_listed():
    compiled, plan, session = _world()
    session.note_set_aside(_pool_members(plan)[0].id, REASON, night=TONIGHT,
                           kind="floor")
    answer = flow_progress(compiled, plan, session, flow_id=FLOW)
    assert _nothing_listed(answer)


@pytest.mark.parametrize("status", ["active", "complete"])
def test_only_a_dormant_session_lists_a_candidate(status):
    compiled, plan, session = _world(status=status)
    session.note_set_aside(_pool_members(plan)[0].id, REASON, night=TONIGHT,
                           kind="floor")
    assert _nothing_listed(_answer(compiled, plan, session))


def test_a_record_that_does_not_stand_lists_nothing():
    """Another night's record, a cleared one and a step-level one."""
    compiled, plan, session = _world(members="M42, M13, M31")
    a, b, c = _pool_members(plan)
    session.note_set_aside(a.id, REASON, night=LAST_NIGHT, kind="floor")
    session.note_set_aside(b.id, REASON, night=TONIGHT, kind="floor")
    session.note_set_aside_cleared([b.id], night=TONIGHT)
    session.note_set_aside(c.id, REASON, night=TONIGHT, kind="rejects",
                           step_id=c.steps[0].id)
    assert _nothing_listed(_answer(compiled, plan, session))


def test_a_candidate_that_owes_nothing_is_left_out_as_the_route_leaves_it():
    compiled, plan, session = _world(members="M42, M13")
    done, owing = _pool_members(plan)
    session.frames = _fill(done, done.steps[0].count)
    for m in (done, owing):
        session.note_set_aside(m.id, REASON, night=TONIGHT, kind="floor")
    block = _pool_block(_answer(compiled, plan, session))
    assert [e["target_id"] for e in block["set_aside"]] == [owing.id]


def test_a_record_of_a_target_the_plan_no_longer_has_lists_nothing():
    compiled, plan, session = _world()
    session.note_set_aside("a-target-id-no-plan-has", REASON, night=TONIGHT,
                           kind="floor")
    assert _nothing_listed(_answer(compiled, plan, session))


def test_a_pool_the_compile_ungrouped_lists_nothing():
    """A candidate name repeated in the pool makes the compile take the pool
    out of its group, each candidate a plain target. The route's
    ``t.mosaic_group in groups`` skips them, so a row would be a button that
    answers 409.

    RED under mutant "group membership not asked" (the ``mosaic_group`` test
    of the pool listing dropped), observed:

        AssertionError: a plan group is what the retry takes
    """
    compiled, plan, session = _world(members="M42, M42")
    targets = [t for t in plan.targets if t.name == "M42"]
    assert targets and all(t.mosaic_group is None for t in targets), (
        "premise: the repeated name ungrouped the pool")
    for t in targets:
        session.note_set_aside(t.id, REASON, night=TONIGHT, kind="floor")
    assert _nothing_listed(_answer(compiled, plan, session)), (
        "a plan group is what the retry takes")
    assert "group_id" not in _pool_block(_answer(compiled, plan, session)), (
        "a pool in no plan group names none")


def test_a_pool_with_nothing_set_aside_is_the_answer_before():
    """The pool block's key set is what it was before #1245 plus the one key
    #1336 added, ``group_id``: no ``set_aside``, nothing else moves, with a
    standing record on the MOSAIC beside it."""
    compiled, plan, session = _world()
    panel = next(t for t in plan.targets if t.panel_row is not None)
    session.note_set_aside(panel.id, REASON, night=TONIGHT, kind="rejects")
    answer = _answer(compiled, plan, session)
    assert set(_pool_block(answer)) == {
        "node_id", "name", "kind", "banked", "owed", "total", "panels",
        "group_id"}
    assert [e["target_id"] for e in _mosaic_block(answer)["set_aside"]] == [
        panel.id]


@pytest.mark.parametrize("status", ["dormant", "active", "complete"])
@pytest.mark.parametrize("clock", [NOW, None])
def test_a_pool_block_names_its_group_whatever_the_session_or_clock(status,
                                                                   clock):
    """#1336: a RUNNING session's pool block has no ``set_aside`` and still
    names the group a live ``state.group.id`` is, so the control can find its
    pool by id. RED under mutant "group_id published only for a dormant
    session with a record" (the pre-#1336 rule), observed:

        KeyError: 'group_id'
    """
    compiled, plan, session = _world(status=status)
    answer = flow_progress(compiled, plan, session, flow_id=FLOW, now=clock)
    block = _pool_block(answer)
    member = _pool_members(plan)[0]
    assert block["group_id"] == member.mosaic_group
    assert "set_aside" not in block


def test_the_entry_carries_words_and_flags_only():
    """The route is ``CAP_VIEW_STATUS`` and a viewer reads it: the record's
    free-text reason, kind, night and time are nowhere in the JSON answer.

    RED under mutant "reason published" (``"reason": rec.get("reason")``
    added to the entry), observed:

        AssertionError: assert {'col', 'for_..., 'target_id'} == {'col',
        'for_..., 'target_id'}
    """
    compiled, plan, session = _world()
    member = _pool_members(plan)[0]
    session.note_set_aside(member.id, REASON, night=TONIGHT, kind="centring",
                           ts=NOW - 100.0)
    answer = _answer(compiled, plan, session)
    entry = _pool_block(answer)["set_aside"][0]
    assert set(entry) == {"target_id", "name", "row", "col", "for_now"}
    blob = json.dumps(answer, allow_nan=False)
    assert "RSN-4410" not in blob and TONIGHT not in blob
    assert json.loads(blob) == answer, "JSON-ready"


FIXTURE = (Path(__file__).resolve().parent / "fixtures"
           / "flow_progress_pool_set_aside.json")


def _recorded_answer() -> dict:
    """The real answer for a dormant session whose first candidate is set
    aside for now (a timed centring record) and whose second is set aside for
    the night (a floor record), the third untouched: what the UI test reads."""
    compiled, plan, session = _world(members="M42, M13, M31")
    a, b, _c = _pool_members(plan)
    session.note_set_aside(a.id, REASON, night=TONIGHT, kind="centring",
                           ts=NOW - 100.0)
    session.note_set_aside(b.id, REASON, night=TONIGHT, kind="floor",
                           ts=NOW - 100.0)
    return _answer(compiled, plan, session)


def _write_fixture() -> None:
    FIXTURE.write_text(json.dumps(
        {"note": "The real flow_progress answer for a dormant session with "
                 "two pool candidates set aside tonight, one for now. "
                 "Rewritten by running tests/test_wp12_3_pool_set_aside_"
                 "progress.py::test_the_recording_the_ui_reads_is_the_real_"
                 "answer with WP12_3_REWRITE_FIXTURE=1; that case holds it "
                 "equal to the real answer.",
         "response": json.loads(json.dumps(_recorded_answer()))},
        indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def test_the_recording_the_ui_reads_is_the_real_answer():
    """``fixtures/flow_progress_pool_set_aside.json`` is what
    ``wp12_3PoolSetAside.test.tsx`` reads, so the control the UI draws is
    drawn from the SERVER's bytes and not from a row someone typed. This case
    rebuilds the answer and compares, so the file cannot go stale: a change
    to ``progress.py`` that moves the answer fails here until the file is
    rewritten (this case run with ``WP12_3_REWRITE_FIXTURE=1``).

    RED under mutant "grid-only listing": the pool block has no ``set_aside``,
    so the recording no longer equals the real answer.
    """
    if os.environ.get("WP12_3_REWRITE_FIXTURE") == "1":
        _write_fixture()
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert recorded["response"] == json.loads(
        json.dumps(_recorded_answer())), (
        "the recording is stale: rewrite it by running this case with "
        "WP12_3_REWRITE_FIXTURE=1")
    assert "RSN-4410" not in FIXTURE.read_text(encoding="utf-8")

