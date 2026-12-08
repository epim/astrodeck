# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Plan 4 (#1350, point 2): the live stacker is handed the stars of the lit
part of an obstructed frame.

``Hub._publish_preview`` measures the published readouts on ``found.lit_stars``
when ``find_obstruction`` finds a foreground (WP 13.4), but fed the live
stacker the whole-frame list. The stacker registers each sub on the list it is
given, so on an obstructed frame it aligned on a list that misses the lit
side's faint stars. It is now handed ``measured``, the list the readouts use.

WHAT THE FIGURES SHOW, and no more: on ``behind_tree(m33field_G60, 0.5, 150)``
the whole-frame detector found 40 stars and the lit list 162; on
``faint_sky_and_tree(HALF_EDGE_ROW)`` 67 against 80. The other half of the
issue's claim, that the whole-frame list holds edge artefacts that never move
and so pull the alignment to zero, was not reproduced on these synthetic
trees: the sequence test below passes with either list and is kept as a
regression pin on the stacked result, not as the proof of the change. The
proof is the spy test, which sees the list the stacker is handed.

Every comparison is against a list computed in the same process (the star
counts above are a fact about one machine's numerics, #1359).
"""
from __future__ import annotations

import asyncio

import numpy as np
import pytest

from astrodeck.hub import Hub
from astrodeck.imaging.stars import detect_stars, find_obstruction
from test_w13_4_preview_reads_the_lit_part import (  # noqa: E402
    _Frame, _fits, behind_tree, HALF_EDGE_ROW)
from test_w8_5_regional_measurement import faint_sky_and_tree  # noqa: E402


def _marks(stars) -> list:
    return [(s.x, s.y, s.flux) for s in stars]


def _hub_with_a_spy_on_the_stacker(monkeypatch) -> tuple[Hub, list]:
    """A hub with Live View armed, whose stacker's ``add`` is wrapped
    call-through; the list handed as ``stars`` is recorded per call."""
    hub = Hub()
    hub.start_live_stack()
    handed: list = []
    real = hub.live_stacker.add

    def spy(data, exposure_s, **kwargs):
        handed.append(kwargs["stars"])
        return real(data, exposure_s, **kwargs)

    monkeypatch.setattr(hub.live_stacker, "add", spy)
    return hub, handed


def _obstructed_frames() -> list:
    return [
        pytest.param(lambda: behind_tree(_fits("m33field_G60"), 0.5, 150),
                     None, id="m33_behind_tree"),
        pytest.param(lambda: faint_sky_and_tree(HALF_EDGE_ROW)[0],
                     HALF_EDGE_ROW, id="faint_sky_and_tree"),
    ]


@pytest.mark.parametrize("build, edge_row", _obstructed_frames())
def test_the_live_stacker_is_handed_the_lit_stars_of_an_obstructed_frame(
        monkeypatch, build, edge_row):
    frame = build()
    whole = detect_stars(frame)
    found = find_obstruction(frame, whole)
    assert found is not None, "the fixture is not obstructed"
    hub, handed = _hub_with_a_spy_on_the_stacker(monkeypatch)
    asyncio.run(hub._publish_preview(_Frame(frame)))
    assert len(handed) == 1
    assert _marks(handed[0]) == _marks(found.lit_stars), (
        "the stacker was not handed the lit stars")
    assert len(handed[0]) > len(whole), (
        f"the lit list ({len(handed[0])}) is not larger than the whole-frame"
        f" list ({len(whole)})")
    if edge_row is not None:
        assert max(s.y for s in handed[0]) < edge_row, (
            "the stacker was handed a star on the foreground")


def test_an_unobstructed_frame_hands_the_stacker_the_whole_frame_list(
        monkeypatch):
    frame = _fits("clean_R60")
    whole = detect_stars(frame)
    assert find_obstruction(frame, whole) is None, "the control is obstructed"
    hub, handed = _hub_with_a_spy_on_the_stacker(monkeypatch)
    asyncio.run(hub._publish_preview(_Frame(frame)))
    assert len(handed) == 1
    assert whole, "the control has no stars"
    assert _marks(handed[0]) == _marks(whole)


def test_an_obstructed_sequence_stacks_and_aligns():
    """Two subs of one sky, the second shifted by 3 columns and 2 rows with the
    tree held still. ``register`` returns the translation that takes the
    reference field onto the current one, and ``np.roll(frame, (2, 3), axis=(0,
    1))`` moves a star by +3 in x and +2 in y, so the second sub reads dx +3 and
    dy +2 (``test_livestack.py`` pins the same convention)."""
    base = _fits("m33field_G60")
    first = behind_tree(base, 0.5, 150)
    second = behind_tree(np.roll(base, shift=(2, 3), axis=(0, 1)), 0.5, 150)
    hub = Hub()
    hub.start_live_stack()
    asyncio.run(hub._publish_preview(_Frame(first)))
    info = asyncio.run(hub._publish_preview(_Frame(second)))
    stack = info["livestack"]
    assert stack["accepted"] is True, stack
    assert stack["reason"] not in {"no_stars", "no_match", "drift"}, stack
    assert abs(stack["dx"] - 3.0) < 0.5, stack
    assert abs(stack["dy"] - 2.0) < 0.5, stack
