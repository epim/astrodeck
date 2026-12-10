# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1433: through the binding, `max_unmeasured_tries` also bounds the
validation move (engine API level 2). A host that asks for the validation
move and then calls `next()` without a measurement used to be handed the same
move for ever."""
from __future__ import annotations

import math

import pytest

START = 10000


def _field(pos: int) -> float:
    return math.sqrt(3.0 ** 2 + ((pos - START) * 0.05) ** 2)


def _to_the_validation(sweep) -> dict:
    """Measure every point the machine asks for until it hands out the
    validation move; return that step."""
    for _ in range(100):
        step = sweep.next()
        assert step["action"] == "move_to", step
        if step["kind"] == "validation":
            return step
        pos = step["position"]
        sweep.add_measurement(pos, _field(pos), 0.1, 30)
    raise AssertionError("the machine never asked for the validation")


@pytest.mark.native
def test_an_unmeasured_validation_move_ends_in_no_measurement():
    import astrodeck_native

    sweep = astrodeck_native.FocusSweep(
        {"step_size": 100, "offset_steps": 2, "r_squared_threshold": 0.7,
         "max_unmeasured_tries": 3}, START)
    v = _to_the_validation(sweep)["position"]

    steps = [sweep.next() for _ in range(4)]
    assert [s["action"] for s in steps] == [
        "move_to", "move_to", "move_to", "failed"], steps
    assert [s["position"] for s in steps[:2]] == [v, v]
    assert steps[2]["kind"] == "restore"
    assert steps[3]["reason"] == "no_measurement"
    assert steps[3]["detail"] == f"no measurement at {v} after 3 tries"


@pytest.mark.native
def test_without_the_option_an_unmeasured_validation_still_repeats():
    import astrodeck_native

    sweep = astrodeck_native.FocusSweep(
        {"step_size": 100, "offset_steps": 2, "r_squared_threshold": 0.7},
        START)
    v = _to_the_validation(sweep)["position"]
    for _ in range(20):
        step = sweep.next()
        assert step["action"] == "move_to" and step["position"] == v, step
