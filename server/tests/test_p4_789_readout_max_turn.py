# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The Target modal's RUN readouts say how far the rotator turns between
hops (#789): ``max_turn_deg``, the spread of the live panels' own commanded
angles about the block's layout angle.

A corrected mosaic commands each panel its own angle, so every hop can turn
the rotator. The readout is pure geometry from the plan the compile built;
it prices nothing (the hop cost of a rotated hop needs a supervised night).

The graphs are the shipped default cycle on a 3x3 of 2.0 x 1.33 deg panels
at 25% overlap, laid out at a camera angle for the rotator, at a made-up RA.
The spread rests on trigonometry whose last bit differs between C libraries,
so each figure is graded to 0.05 deg after the readout rounds to one decimal.
"""
from __future__ import annotations

from astrodeck.flows.compile import compile_plan
from astrodeck.flows.models import FlowGraph
from astrodeck.flows.readouts import readouts
from astrodeck.flows.rig import RigFacts
from astrodeck.flows.to_plan import to_sequence_plan


def _target(dec: str = "+75 00 00", **over) -> dict:
    return {"id": "t", "type": "target", "x": 0, "y": 0,
            "params": {"name": "Test field", "ra": "03h 12m 00s", "dec": dec,
                       "rows": 3, "cols": 3, "overlap": 25, "fovX": 2.0,
                       "fovY": 1.33, "angle": "Rotate to PA", "rotation": 0,
                       **over}}


def _looped(dec: str = "+75 00 00", **over) -> dict:
    return {"nodes": [_target(dec, **over),
                      {"id": "c", "type": "cycle", "x": 0, "y": 0,
                       "params": {}}],
            "edges": [{"from": "t", "fromPort": "target", "to": "c",
                       "toPort": "run"},
                      {"from": "c", "fromPort": "pass", "to": "t",
                       "toPort": "next"}]}


def _sequential(dec: str = "+75 00 00", **over) -> dict:
    """The same block with no loop wire: the panels run to completion."""
    g = _looped(dec, **over)
    return {"nodes": g["nodes"], "edges": g["edges"][:1]}


def _block(graph: dict, rig: RigFacts | None = None) -> dict:
    g = FlowGraph.model_validate(graph)
    compiled = compile_plan(g, "x")
    plan, _ = to_sequence_plan(compiled, g, rig=rig)
    got = readouts(compiled, plan, rig)
    assert "t" in got, f"premise: block 't' has readouts, got {got}"
    return got["t"]


def test_a_corrected_block_reports_its_spread():
    """Nine panels at Dec 75 sit at -5.97, -5.58, -5.24, 0 (x3), 5.24, 5.58
    and 5.97 deg about the layout angle: a spread of 11.9 deg. At Dec 41 the
    spread is 2.6 deg."""
    high = _block(_looped("+75 00 00"))["max_turn_deg"]
    low = _block(_looped("+41 00 00"))["max_turn_deg"]
    assert abs(high - 11.9) < 0.051, high
    assert abs(low - 2.6) < 0.051, low


def test_the_spread_wraps_through_the_layout_angle():
    """A layout at 358 deg puts panels at 352, 358 and 4: the spread is 12,
    not the 348 a plain difference of the angles reads."""
    got = _block(_looped("+75 00 00", rotation=358))["max_turn_deg"]
    assert abs(got - 11.9) < 0.051, got


def test_no_rotator_means_no_turn():
    """A rig known to lack a rotator leaves every panel at the block's angle:
    the block still rotates its panels, and none of them turns."""
    got = _block(_looped("+75 00 00"), RigFacts(has_rotator=False))
    assert got["max_turn_deg"] == 0.0, got["max_turn_deg"]


def test_a_block_that_does_not_rotate_has_none():
    """A camera fixed at an angle, or measured at the first solve, turns
    nothing between panels, and a single target makes no hop: null, not 0."""
    fixed = _block(_looped("+75 00 00", angle="Camera fixed at PA"))
    measured = _block(_looped("+75 00 00", angle="Measure at the first solve"))
    single = _block(_looped("+75 00 00", rows=1, cols=1))
    assert fixed["max_turn_deg"] is None, fixed["max_turn_deg"]
    assert measured["max_turn_deg"] is None, measured["max_turn_deg"]
    assert single["max_turn_deg"] is None, single["max_turn_deg"]


def test_sequential_mode_reports_it_too():
    """With no loop wire each panel runs to completion, and still carries its
    own commanded angle."""
    got = _block(_sequential("+75 00 00"))["max_turn_deg"]
    assert abs(got - 11.9) < 0.051, got
