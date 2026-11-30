# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The progress answer's pool block and its set-aside rows, against
``ui/src/lib/flowsApi.ts`` (#1245; backlog wave 12, WP 12.3).

test_types_mirror_status.py mirrors the progress BLOCK's and PANEL's keys
against ``FlowProgressBlock`` and ``FlowProgressPanel``, from a fixture whose
only ``set_aside`` is a mosaic's, and it never reads the ROW of ``set_aside``
against ``FlowProgressSetAside`` at all. Since #1245 a POOL block carries
``set_aside`` and ``group_id`` too, so this file walks a real answer that has
both kinds of block with rows, and holds, both ways:

* every key either block sends is declared on ``FlowProgressBlock``, and the
  two a block sends only sometimes are marked optional;
* every key of a ``set_aside`` row, a mosaic's and a pool's, is one
  ``FlowProgressSetAside`` declares, and every declared key is sent, with
  values its TS type admits (``row`` and ``col`` null for a candidate).

Named mutants (each run from a byte backup of flowsApi.ts, restored and
sha256-compared): ``set_aside`` renamed on ``FlowProgressBlock``, ``group_id``
typed as a number, ``for_now`` renamed on ``FlowProgressSetAside``; each makes
a case below fail (quoted in the case).
"""
from __future__ import annotations

from test_types_mirror_status import _flows_api, _flows_api_optional, _wrong
from test_wp12_3_pool_set_aside_progress import (NOW, REASON, TONIGHT,
                                                 _answer, _pool_members,
                                                 _world)


def _blocks() -> list[dict]:
    """The blocks of a real answer: a pool with a candidate set aside and a
    mosaic with a panel set aside, JSON-rendered as the route serves it."""
    import json
    compiled, plan, session = _world()
    member = _pool_members(plan)[0]
    panel = next(t for t in plan.targets if t.panel_row is not None)
    session.note_set_aside(member.id, REASON, night=TONIGHT, kind="centring",
                           ts=NOW - 100.0)
    session.note_set_aside(panel.id, REASON, night=TONIGHT, kind="rejects")
    return json.loads(json.dumps(_answer(compiled, plan, session)))["blocks"]


def test_a_pool_block_with_set_aside_is_what_flowsapi_declares():
    """RED under mutant "drop set_aside from flowsApi.ts" (the optional member
    removed from ``FlowProgressBlock``), observed:

        AssertionError: FlowProgressBlock drifted: the route sends
        ['set_aside'], which flowsApi.ts does not declare

    RED under mutant "group_id typed number" (``group_id?: number | null;``),
    observed:

        AssertionError: flowsApi.ts types these otherwise: {'group_id':
        ('fb2ea655c8555a8f90e3863c25927c3f', 'number | null')}
    """
    blocks = _blocks()
    assert [b["kind"] for b in blocks] == ["pool", "target"], (
        "premise: a pool and a mosaic")
    assert all("set_aside" in b and b.get("group_id") for b in blocks), (
        "premise: both carry rows and a group id")
    ts = _flows_api("FlowProgressBlock")
    sent = set().union(*map(set, blocks))
    assert sent <= set(ts), (
        f"FlowProgressBlock drifted: the route sends "
        f"{sorted(sent - set(ts))}, which flowsApi.ts does not declare")
    assert {"set_aside", "group_id"} <= _flows_api_optional(
        "FlowProgressBlock"), "both are carried only sometimes"
    for b in blocks:
        wrong = _wrong(b, ts)
        assert not wrong, f"flowsApi.ts types these otherwise: {wrong}"


def test_the_set_aside_row_is_what_flowsapi_declares():
    """The row's keys equal ``FlowProgressSetAside``'s, for both blocks, and
    the candidate's null cell is admitted.

    RED under mutant "rename for_now on FlowProgressSetAside" (``zz``),
    observed:

        AssertionError: FlowProgressSetAside drifted: the route sends
        ['for_now'], which flowsApi.ts does not declare, and flowsApi.ts
        declares ['zz'], which the route never sends
    """
    ts = _flows_api("FlowProgressSetAside")
    rows = [(b["kind"], r) for b in _blocks() for r in b["set_aside"]]
    assert [k for k, _ in rows] == ["pool", "target"], (
        "premise: a candidate's row and a panel's")
    sent = set().union(*(set(r) for _, r in rows))
    assert sent == set(ts), (
        f"FlowProgressSetAside drifted: the route sends "
        f"{sorted(sent - set(ts))}, which flowsApi.ts does not declare, and "
        f"flowsApi.ts declares {sorted(set(ts) - sent)}, which the route "
        f"never sends")
    assert _flows_api_optional("FlowProgressSetAside") == set(), (
        "every row carries every key")
    pool_row = rows[0][1]
    assert (pool_row["row"], pool_row["col"]) == (None, None)
    for _kind, r in rows:
        wrong = _wrong(r, ts)
        assert not wrong, f"flowsApi.ts types these otherwise: {wrong}"
