# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The progress ROUTE and a dormant session's set-aside POOL candidates
(#1245; backlog wave 12, WP 12.3): the seam the pure test
(test_wp12_3_pool_set_aside_progress.py) cannot see.

The real app over the real stores, the harness of
test_flows_progress_route.py and test_w16_dormant_set_aside_route.py: a flow
saved through the API, a dormant session seeded on disk under the ids that
flow's own compile mints, the app's clock pinned, GET
/api/flows/{id}/progress, then POST /api/sequence/retry-set-aside with what
the block names.

* THE ISSUE'S TEST: a dormant session with a pool whose candidate is set
  aside tonight shows one row and the retry clears it, and the next read
  shows none.
* THE LISTED CANDIDATES ARE CANDIDATES THE RETRY CLEARS, with a mosaic panel
  set aside beside them: a button drawn for a row never answers 409.
* THE ANSWER DOES NOT MOVE WITH THE SITE (#19): the row carries a name a
  person typed, a hash and a flag.

The clock is pinned to local 16:00 of a made-up day and the records carry
that day's night key, so the night rollover cannot move a record at any hour
or in any zone (#682).

Named mutant: the pool branch of ``progress._set_aside_tonight`` made a no-op
(the grid-only listing). Each case below says what it observed.
"""
from __future__ import annotations

import json

import pytest

import astrodeck.api.app as app_module
from astrodeck.auth import principal_for_role, set_active_provider
from astrodeck.config import Site
from astrodeck.events import night_key
from astrodeck.persist import write_json_atomic
from astrodeck.sequence.session import session_store
from test_flows_progress_route import (SITE_A, SITE_B, _Clock, _capture,  # noqa: F401
                                       _compiled, _Fixed, _frames, _local,
                                       _restore_provider, _seed, api)

REASON = "RSN-8802 hit the floor near the made-up marker"

#: A POOL of two catalogue names (neither is a name any other target of the
#: flow carries, so the compile keeps the pool in its group), then a 2x2
#: mosaic: both kinds of block in one answer.
POOL_AND_MOSAIC = {
    "nodes": [
        {"id": "p", "type": "pool", "x": 0, "y": 0,
         "params": {"members": "M42, M13", "minAlt": 0, "moonSep": 0,
                    "maxHA": 0}},
        _capture("c", "L", count=5),
        {"id": "m", "type": "target", "x": 150, "y": 0,
         "params": {"name": "M16", "ra": "18h 18m 48s", "dec": "-13 49 00",
                    "rotation": 30, "angle": "Rotate to PA", "rows": 2,
                    "cols": 2, "overlap": 25, "fovX": 2.0, "fovY": 1.33}},
        _capture("k", "Ha", exposure=300.0, count=2)],
    "edges": [{"from": "p", "fromPort": "target", "to": "c", "toPort": "run"},
              {"from": "c", "fromPort": "complete", "to": "m",
               "toPort": "arm"},
              {"from": "m", "fromPort": "target", "to": "k", "toPort": "run"}]}


async def _seeded(api, monkeypatch, *, pool_records=("floor",), mosaic=False,
                  owes_nothing=False):
    """A dormant session of POOL_AND_MOSAIC. ``pool_records`` are the kinds of
    whole-candidate record tonight, one per pool candidate in rank order; with
    ``owes_nothing`` the second candidate has banked its whole quota. Returns
    ``(flow id, session, plan, pool candidates, mosaic panel)``."""
    fid = await api.save_flow(POOL_AND_MOSAIC)
    _c, plan = _compiled(POOL_AND_MOSAIC, fid)
    members = [t for t in plan.targets
               if any(g.id == t.mosaic_group and g.kind == "pool"
                      for g in plan.groups)]
    panel = next(t for t in plan.targets if t.panel_row == 0
                 and t.panel_col == 0)
    assert len(members) == 2, "premise: the pool kept its group"
    clock = _Clock(_local(2026, 9, 20, 16, 0))
    monkeypatch.setattr(app_module, "time", clock)
    night = night_key(clock.t)
    frames = (_frames(members[1].id, members[1].steps[0].id,
                      members[1].steps[0].count) if owes_nothing else [])
    session = _seed(fid, plan, frames, created=100.0)
    for member, kind in zip(members, pool_records):
        session.note_set_aside(member.id, REASON, night=night, kind=kind,
                               ts=clock.t - 300.0)
    if mosaic:
        session.note_set_aside(panel.id, REASON, night=night, kind="rejects")
    write_json_atomic(session_store._path(session.id), session.model_dump(),
                      backup=False)
    return fid, session, plan, members, panel


def _pool(answer: dict) -> dict:
    return next(b for b in answer["blocks"] if b["kind"] == "pool")


def _mosaic(answer: dict) -> dict:
    return next(b for b in answer["blocks"] if "grid" in b)


async def test_a_dormant_pool_shows_one_row_and_its_retry_clears_it(
        api, monkeypatch):
    """The issue's test. The pool's first candidate is set aside tonight: its
    block lists that one candidate and names its group; a retry for that
    group and the session answers 200 with that candidate's name, the stored
    record is marked cleared, and the next read lists nothing.

    RED under mutant "grid-only listing" (the pool branch of
    ``_set_aside_tonight`` a no-op), observed:

        KeyError: 'set_aside'
    """
    fid, session, plan, (first, _second), _p = await _seeded(
        api, monkeypatch)
    answer = await api.ok(fid)
    block = _pool(answer)
    assert [e["target_id"] for e in block["set_aside"]] == [first.id]
    assert block["set_aside"][0]["name"] == first.name
    assert "RSN-8802" not in str(answer)
    assert answer["session"]["id"] == session.id
    assert answer["session"]["status"] == "dormant"

    res = await api.client.post("/api/sequence/retry-set-aside", json={
        "group": block["group_id"], "session_id": answer["session"]["id"]})
    assert res.status_code == 200, res.text
    assert res.json() == {"cleared": [first.name], "live": False}
    stored = session_store.load(session.id)
    assert [r["target_id"] for r in stored.set_aside
            if r.get("cleared")] == [first.id]

    again = _pool(await api.ok(fid))
    # The rows leave with the records. The block still names its group: since
    # #1336 a pool block carries ``group_id`` with or without a record, so a
    # live run's group can be joined to it.
    assert "set_aside" not in again
    assert again["group_id"] == block["group_id"]


async def test_every_listed_candidate_is_one_the_retry_clears(
        api, monkeypatch):
    """With a pool candidate AND a mosaic panel set aside, and a second pool
    candidate that has banked its whole quota, each block's listing is
    covered by what the retry for its own group clears: never a 409. The
    candidate that owes nothing is in neither the listing nor the labels."""
    fid, session, plan, (first, second), panel = await _seeded(
        api, monkeypatch, pool_records=("floor", "floor"), mosaic=True,
        owes_nothing=True)
    answer = await api.ok(fid)
    pool, mosaic = _pool(answer), _mosaic(answer)
    assert [e["target_id"] for e in pool["set_aside"]] == [first.id]
    assert [e["target_id"] for e in mosaic["set_aside"]] == [panel.id]
    res = await api.client.post("/api/sequence/retry-set-aside", json={
        "group": pool["group_id"], "session_id": session.id})
    assert res.status_code == 200, res.text
    assert res.json()["cleared"] == [first.name], (
        "the pool's group clears its own candidate, not the mosaic's panel, "
        "and leaves the complete one alone")
    assert second.name not in res.json()["cleared"]
    res = await api.client.post("/api/sequence/retry-set-aside", json={
        "group": mosaic["group_id"], "session_id": session.id})
    assert res.status_code == 200, res.text


@pytest.mark.parametrize("role", ["viewer", "admin"])
async def test_the_pool_answer_does_not_move_when_the_site_does(
        api, role, monkeypatch):
    """The same seeded session read under two synthetic sites: the bytes are
    identical, for a viewer (the caller spec 6.9 is about) and an admin. The
    site change is shown to reach the hub, so the equality is not the vacuum
    of a route that never saw the site move.

    The equality is over a body that really carries the row: under the named
    mutant (the grid-only listing) the premise fails first, observed:

        KeyError: 'set_aside'
    """
    fid, *_rest = await _seeded(api, monkeypatch)
    set_active_provider(_Fixed(principal_for_role(role)))
    bodies = []
    for lat, lon in (SITE_A, SITE_B):
        api.store.set_site(Site(name="fixture", latitude=lat, longitude=lon,
                                elevation_m=10.0, is_default=False))
        assert app_module.hub.site["latitude"] == lat, (
            "premise: the hub reads the site this test configured")
        r = await api.progress(fid)
        assert r.status_code == 200, r.text
        bodies.append(r.content)
    got = json.loads(bodies[0])
    assert _pool(got)["set_aside"], "premise: the row is in the body"
    assert bodies[0] == bodies[1], "the body moved with the site"
