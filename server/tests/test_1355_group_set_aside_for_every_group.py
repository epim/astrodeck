# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""``state.group_set_aside`` lists the set-aside panels and candidates of EVERY
group, whichever group the scheduler is on (#1355).

``state.group`` describes the one group the scheduler is on, so a flow of a
mosaic and a pool showed the pool's set-aside candidates only while the
scheduler was in the pool. The new key is a list with one entry per group that
holds a set-aside: ``{id, kind, set_aside: [{panel, kind, for_now}]}``, words
and flags only (no reason, no time: spec 6.9), absent when nothing is set
aside, and gone with the run. ``state.group`` is unchanged.

These are engine-level cases (no night is run): the engine's records are set
directly and the state is published, so nothing here reads a clock, the Sun or
a time zone, and the site is made up.

MUTANT "only the active group is listed" (``_group_set_aside_state`` looping
over the active group's run alone): RED -
    AssertionError: the scheduler on the pool lists both groups
"""
from __future__ import annotations

import json
import re

import astrodeck.api.redact as redact_mod
from _simhub import sim_hub  # noqa: F401
from astrodeck.api import app as app_module
from astrodeck.auth import principal_for_role
from astrodeck.config import config_store
from astrodeck.sequence import SequenceEngine
from astrodeck.sequence.group_rules import CENTRING, GroupRun
from astrodeck.sequence.models import TargetGroup

#: A made-up site, not the observatory's.
LAT, LON = 43.7123, -81.4561
SITE_LABEL = "Testville Fixture Field"
VIEWER = principal_for_role("viewer")

MOSAIC, POOL = "g-m", "g-p"
EXPECTED = [
    {"id": MOSAIC, "kind": "mosaic",
     "set_aside": [{"panel": "1-1", "kind": "centring", "for_now": True}]},
    {"id": POOL, "kind": "pool",
     "set_aside": [{"panel": "B", "kind": "rejects", "for_now": False}]},
]


def _engine(sim_hub) -> SequenceEngine:
    """An engine holding a mosaic with 1-1 set aside (a centring set-aside
    that may still expire tonight) and a pool with candidate B set aside (a
    rejects set-aside, which never expires)."""
    eng = SequenceEngine(sim_hub)
    eng._groups = {MOSAIC: TargetGroup(id=MOSAIC, name="Mosaic"),
                   POOL: TargetGroup(id=POOL, name="Pool", kind="pool")}
    eng._group_runs = {
        MOSAIC: GroupRun({"t1": "1-1", "t2": "1-2"}, max_failed_visits=3),
        POOL: GroupRun({"c1": "A", "c2": "B"}, max_failed_visits=3),
    }
    eng._group_runs[MOSAIC].set_aside["t1"] = "dew on the panel"
    eng._group_runs[MOSAIC].set_aside_kind["t1"] = CENTRING
    eng._group_runs[POOL].set_aside["c2"] = "rejects every frame"
    eng._group_runs[POOL].set_aside_kind["c2"] = "rejects"
    eng._set_aside_meta = {"t1": (CENTRING, 1.0)}
    return eng


async def test_both_groups_are_listed_while_the_scheduler_is_on_one(sim_hub):
    eng = _engine(sim_hub)
    eng._group_active = POOL
    eng._set_state(state="running")
    assert eng.state["group"]["id"] == POOL, "state.group changed"
    assert eng.state["group_set_aside"] == EXPECTED, (
        "the scheduler on the pool lists both groups")
    eng._group_active = MOSAIC
    eng._set_state(state="running")
    assert eng.state["group"]["id"] == MOSAIC, "state.group changed"
    assert eng.state["group_set_aside"] == EXPECTED, (
        "the scheduler on the mosaic lists both groups")
    eng._group_active = None
    eng._set_state(state="running")
    assert "group" not in eng.state
    assert eng.state["group_set_aside"] == EXPECTED, (
        "the scheduler on no group lists both groups")


async def test_the_key_is_absent_when_nothing_is_set_aside_and_after_the_run(sim_hub):
    eng = _engine(sim_hub)
    eng._set_state(state="running")
    assert "group_set_aside" in eng.state, "premise"
    eng._set_state(state="complete")
    assert "group_set_aside" not in eng.state, "a finished run kept the list"

    eng._set_state(state="running")
    assert "group_set_aside" in eng.state, "premise"
    for run in eng._group_runs.values():
        run.set_aside.clear()
    eng._set_state(state="running")
    assert "group_set_aside" not in eng.state, (
        "nothing is set aside, so the key is absent and not an empty list")


async def test_entries_carry_no_reason_and_no_time(sim_hub):
    eng = _engine(sim_hub)
    eng._set_state(state="running")
    listed = eng.state["group_set_aside"]
    for entry in listed:
        assert set(entry) == {"id", "kind", "set_aside"}, entry
        for record in entry["set_aside"]:
            assert set(record) == {"panel", "kind", "for_now"}, record
    whole = json.dumps(listed)
    assert "dew" not in whole and "rejects every frame" not in whole
    labels = {r["panel"] for e in listed for r in e["set_aside"]}
    bare = re.sub("|".join(re.escape(x) for x in labels), "", whole)
    assert not re.search(r"\d", bare), f"a number outside a label: {bare}"


#: Every string this scene can publish in the list: the group ids, their
#: kinds, the panel label and candidate name, and the set-aside kind words.
SCENE_WORDS = {MOSAIC, POOL, "mosaic", "pool", "1-1", "B", "centring",
               "rejects"}


def _leaf_problems(node, path="group_set_aside") -> list[str]:
    """Every leaf of ``node`` that is not a bool or a scene word, by path."""
    if isinstance(node, dict):
        return [p for k, v in node.items()
                for p in _leaf_problems(v, f"{path}.{k}")]
    if isinstance(node, list):
        return [p for i, v in enumerate(node)
                for p in _leaf_problems(v, f"{path}[{i}]")]
    if isinstance(node, bool):
        return []
    if isinstance(node, str) and node in SCENE_WORDS:
        return []
    return [f"{path} = {node!r}"]


async def test_a_viewer_is_served_the_list_and_no_site_value(sim_hub,
                                                             monkeypatch):
    """The made-up site is the one the server holds, and the list a viewer is
    served carries no value of it: every leaf is a bool or one of the scene's
    own words, so a number of any kind, or a string that is not a word of
    the scene (a label with a coordinate in it), fails naming its path."""
    site = config_store.cfg().site
    monkeypatch.setattr(site, "name", SITE_LABEL)
    monkeypatch.setattr(site, "latitude", LAT)
    monkeypatch.setattr(site, "longitude", LON)
    monkeypatch.setattr(site, "is_default", False)
    eng = _engine(sim_hub)
    eng._group_active = POOL
    eng._set_state(state="running")
    served = app_module._redact_sequence_for(
        app_module._sequence_envelope(eng), VIEWER)
    assert served["group_set_aside"] == EXPECTED
    problems = _leaf_problems(served["group_set_aside"])
    assert not problems, f"leaves that are not scene words: {problems}"
    whole = json.dumps(served, default=str)
    for token in (str(LAT), str(LON), "43.71", "81.45", SITE_LABEL):
        assert token not in whole, f"a site value reached the list: {token}"


def _boom(*_a, **_k):
    raise RuntimeError("redaction failed")


async def test_a_failing_redaction_drops_the_key_for_a_viewer(sim_hub, monkeypatch):
    eng = _engine(sim_hub)
    eng._group_active = POOL
    eng._set_state(state="running")
    payload = app_module._sequence_envelope(eng)
    assert "group_set_aside" in redact_mod._redact_sequence_for(
        payload, VIEWER), "premise: a viewer reads the list when nothing fails"
    monkeypatch.setattr(redact_mod, "_withhold_hop_timing", _boom)
    out = redact_mod._redact_sequence_for(payload, VIEWER)
    assert "group" not in out, "premise: the fail-closed branch ran"
    assert "group_set_aside" not in out


def test_a_failing_ws_redaction_drops_the_key_for_a_viewer(monkeypatch):
    ev = {"type": "sequence",
          "data": {"state": "running", "group": {"id": POOL},
                   "group_set_aside": [{"id": MOSAIC, "kind": "mosaic",
                                        "set_aside": []}]}}
    assert redact_mod._redact_ws_event(ev, VIEWER)["data"][
        "group_set_aside"] == ev["data"]["group_set_aside"], (
        "premise: a viewer reads the list when nothing fails")
    monkeypatch.setattr(redact_mod, "_withhold_group_timing", _boom)
    out = redact_mod._redact_ws_event(ev, VIEWER)
    assert "group" not in out["data"], "premise: the fail-closed branch ran"
    assert "group_set_aside" not in out["data"]
    assert "group_set_aside" in ev["data"], "the shared event was mutated"
