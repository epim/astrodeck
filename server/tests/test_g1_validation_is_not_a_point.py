# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1394: the validation frame at the end of a sweep is not a tenth point.

The engine ends a sweep by asking for one more frame at the position it chose,
labelled `validation`. The host used to publish it with the next point index, so
the focus panel read "point 10 of ~9" on every successful sweep. The frame is
still measured and still drawn on the chart; what it is not is a point of the
sweep's own count. It is published as an activity of its own, `validating`,
with no `point_index` and the position it is checking.

Two proofs. The first runs the host loop against a stand-in state machine, so
the ordinary shards prove it. The second runs the real Rust machine on the
clocked focus harness, where the real geometry makes the index reach the total
(the `native` marker is on that test alone).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import pytest

import _focus_clock as fc
from astrodeck.events import bus
from astrodeck.focus import native as N
from test_w14_6_host_follows_the_engine_cap import (  # noqa: F401
    _Heard, _engine, _install, _own_config_dir, _plant_the_night_slope, _rig,
    _sweep)

#: every offset the script visits has a measurable point
_TABLE = {56: (6.2, 30), 25: (4.2, 30), 0: (3.3, 30)}


async def test_the_validation_frame_is_its_own_activity(monkeypatch):
    """After the third point is accepted the script asks for the validation
    frame. Every event from then on is the validation frame's: no point index,
    the word `validating`, the position it checks, and never the words a point
    uses."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 56), ("move", 25), ("move", 0),
                      ("move", 0, "validation"), ("done", 0)])
    _install(monkeypatch, engine, cam, foc, _TABLE, start)
    heard = _Heard(monkeypatch)

    await _sweep(cam, foc)

    third = next(i for i, e in enumerate(heard.events)
                 if e[0] is None and e[4] == 3)
    later = heard.events[third + 1:]
    assert later, heard.events
    assert all(e[1] is None for e in later), (
        "the validation frame carries no point index: " f"{later}")
    assert [e for e in later if e[0] == "validating" and e[3] == start], (
        f"it says what it is and the position it checks: {later}")
    assert not [e for e in later if e[0] in ("exposing", "measuring")], (
        f"and none of the words a point uses: {later}")


START = 11170


@dataclass
class Field(fc.Scenario):
    """A field that measures everywhere (30 stars at any position)."""

    def stars(self, position):
        return 30.0


@pytest.mark.native
def test_a_centred_sweep_never_reads_past_its_total():
    """Nine planned points on a centred field: no event carries an index at or
    past 9, and the events of the validation frame (the ones after the ninth
    accepted point) have no index and say `validating`, then the accepted
    frame says nothing."""
    sc = Field(name="clear", start=START, focus=START,
               step=350, k=1.0 / 0.106, n0=433, hfr0=3.3, exposure_s=6.0)
    events: list[tuple] = []

    async def body():
        bill = fc.Bill()
        focuser = fc.ClockedFocuser(sc.start, sc.cost)
        camera = fc.ClockedCamera(focuser, sc.cost)
        detect, size_fn, _rust, _size, _measured = fc.measurement_stubs(sc, bill)
        real_publish = bus.publish

        def publish(kind, **data):
            if kind == "focus" and data.get("state") == "running" \
                    and "points_planned" in data:
                events.append((data.get("activity"), data.get("point_index"),
                               data["points_planned"]))
            return real_publish(kind, **data)

        with fc.installed((asyncio, "to_thread", fc.clocked_to_thread(bill)),
                          (N, "focus_size", size_fn),
                          (N._native, "detect_and_measure", detect),
                          (bus, "publish", publish)):
            return await N.run_native_autofocus(
                camera, focuser, exposure_s=sc.exposure_s, gain=sc.gain,
                step=350, steps_each_side=sc.steps_each_side,
                binning=sc.binning)

    result, _elapsed = fc.run_on_virtual_clock(body)

    assert result.success, result.message
    indexed = [(i, planned) for _a, i, planned in events if i is not None]
    assert indexed and all(i < planned for i, planned in indexed), indexed
    accepted = [n for n, e in enumerate(events) if e[0] is None]
    last_point = accepted[-2]
    validation = events[last_point + 1:]
    assert validation and validation[-1][0] is None, events
    assert all(i is None for _a, i, _p in validation), validation
    assert {a for a, _i, _p in validation} <= {"validating", None}, validation
    assert "validating" in {a for a, _i, _p in validation}, validation
