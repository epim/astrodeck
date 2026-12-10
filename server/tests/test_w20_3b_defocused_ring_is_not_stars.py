# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 (#1350 point 1, #1364): a defocused ring does not read as STARS.

``imaging.frame_class.classify`` counts the pieces of a defocused star's ring
(and a field of donuts) as bright stars, so five committed frames read STARS.
The owner's ruling is to pass the focuser's state into ``classify`` as input,
with no new class: ``FrameContext`` carries where the focuser sat and where it
was last in focus, and a frame taken ``DEFOCUS_MIN_STEPS`` or more from the
focus is never STARS (it reads UNKNOWN, which no consumer proceeds on). The
unused ``frame_context`` of the sweep entry points (#1364) now carries it: the
sweep fills the focuser state in per point, and the hub fills it in for the
frame a failed solve ran on.

Every expectation about a fixture is compared against what the same process
computes for it (star counts are numerics and move between platforms), and the
controls use the three frames whose bright-star count clears the line by six
or more.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from _simhub import sim_hub  # noqa: F401 (fixture import)
from test_w13_4_preview_reads_the_lit_part import _fits, _sweep  # noqa: E402

import astrodeck.focus.native as native_mod
from astrodeck.devices.sim import build_sim_rig
from astrodeck.focus import run_autofocus
from astrodeck.imaging.frame_class import (DEFOCUS_MIN_STEPS, FrameClass,
                                           FrameContext, classify)

TRUE_FOCUS = 9900

#: name, loader, the focuser position that frame was taken at.
RING_FRAMES = [
    pytest.param(lambda: _sweep("focus_8900"), 8900, id="focus_8900"),
    pytest.param(lambda: _sweep("focus_10500"), 10500, id="focus_10500"),
    pytest.param(lambda: _fits("donutfield_L60"), 12000, id="donutfield_L60"),
]


@pytest.mark.parametrize("load, position", RING_FRAMES)
def test_without_the_focuser_a_ring_still_reads_stars(load, position):
    """The control, and the defect the issue names: no focuser state, no
    change (callers that know nothing get what they always got)."""
    assert classify(load()) is FrameClass.STARS


@pytest.mark.parametrize("load, position", RING_FRAMES)
def test_a_ring_taken_far_from_focus_does_not_read_stars(load, position):
    context = FrameContext(focuser_position=position,
                           focus_position=TRUE_FOCUS)
    assert context.defocused is True
    assert classify(load(), context) is FrameClass.UNKNOWN


def test_a_focused_frame_with_the_focuser_at_focus_still_reads_stars():
    """The focuser state must not take STARS off a frame it describes as in
    focus."""
    frame = _fits("donutfield_L60")
    assert classify(frame) is FrameClass.STARS
    here = FrameContext(focuser_position=TRUE_FOCUS, focus_position=TRUE_FOCUS)
    assert here.defocused is False
    assert classify(frame, here) is FrameClass.STARS


def test_the_defocus_line_is_exact_and_an_unknown_state_is_not_defocus():
    just_in = FrameContext(focuser_position=1000 + DEFOCUS_MIN_STEPS - 1,
                           focus_position=1000)
    just_out = FrameContext(focuser_position=1000 - DEFOCUS_MIN_STEPS,
                            focus_position=1000)
    assert just_in.defocused is False
    assert just_out.defocused is True
    assert FrameContext(focuser_position=5000).defocused is False
    assert FrameContext(focus_position=5000).defocused is False
    assert FrameContext().defocused is False


def test_the_other_classes_do_not_depend_on_the_focuser():
    """Only the STARS verdict is withheld: a starless cloud frame reads what
    it read with no context."""
    flat = np.full((200, 200), 500, dtype=np.uint16)
    far = FrameContext(focuser_position=0, focus_position=TRUE_FOCUS)
    assert classify(flat, far) is classify(flat)


# ---------------------------------------------------------------- #1364: wired


def test_the_sweep_fills_in_the_focuser_state_for_each_point():
    context = native_mod.point_context(None, 8900, 9900)
    assert context.focuser_position == 8900
    assert context.focus_position == 9900
    assert context.defocused is True


def test_the_sweep_keeps_a_reference_the_caller_gave_and_the_callers_fields():
    reference = object()
    given = FrameContext(reference=reference, focus_position=9000)
    context = native_mod.point_context(given, 9100, 9900)
    assert context.focus_position == 9000, "the caller's reference was replaced"
    assert context.reference is reference
    assert context.focuser_position == 9100
    assert context.defocused is False


@pytest.mark.native
async def test_run_autofocus_notes_where_it_left_the_rig_in_focus(monkeypatch):
    parts = build_sim_rig()
    cam, foc = parts["camera"], parts["focuser"]

    async def native(camera, focuser, **kw):
        return types.SimpleNamespace(success=True, best_position=9876)

    monkeypatch.setattr(native_mod, "run_native_autofocus", native)
    noted: list = []
    hub = types.SimpleNamespace(note_focus_position=noted.append)

    await run_autofocus(cam, foc, hub=hub,
                        provider=types.SimpleNamespace(kind="astrodeck"))
    assert noted == [9876]


@pytest.mark.native
async def test_a_failed_autofocus_does_not_move_the_reference(monkeypatch):
    parts = build_sim_rig()
    cam, foc = parts["camera"], parts["focuser"]

    async def native(camera, focuser, **kw):
        return types.SimpleNamespace(success=False, best_position=9876)

    monkeypatch.setattr(native_mod, "run_native_autofocus", native)
    noted: list = []
    hub = types.SimpleNamespace(note_focus_position=noted.append)

    await run_autofocus(cam, foc, hub=hub,
                        provider=types.SimpleNamespace(kind="astrodeck"))
    assert noted == []


class _Failure(Exception):
    """What a failed solve raises: the frame rides on it."""

    def __init__(self, frame):
        super().__init__("not enough stars")
        self.solve_frame = frame


class _FrameOf:
    """The few attributes of a ``CameraFrame`` that ``classify`` reads."""

    def __init__(self, data):
        self.data = data
        self.data_is_linear = True


async def _word_for(hub, frame) -> str | None:
    out = await hub._solve_frame_keys(_Failure(_FrameOf(frame)))
    return out.get("solve_frame_class")


async def test_the_hub_judges_a_failed_solves_frame_with_the_focuser(sim_hub):
    hub = sim_hub
    foc = hub.require("focuser")
    ring = _sweep("focus_8900")
    here = int(await foc.get_position())

    hub.note_focus_position(None)
    assert await _word_for(hub, ring) == "stars", "no reference, no change"

    hub.note_focus_position(here + 5 * DEFOCUS_MIN_STEPS)
    assert await _word_for(hub, ring) == "unknown"

    hub.note_focus_position(here)
    assert await _word_for(hub, ring) == "stars", "at its focus, still stars"


async def test_a_focuser_that_cannot_be_read_is_not_a_verdict(sim_hub,
                                                              monkeypatch):
    hub = sim_hub
    foc = hub.require("focuser")

    async def broken():
        raise RuntimeError("serial timeout")

    monkeypatch.setattr(foc, "get_position", broken)
    hub.note_focus_position(0)
    assert await hub._frame_context() is None
    assert await _word_for(hub, _sweep("focus_8900")) == "stars"



@pytest.mark.native
async def test_the_sweep_hands_the_classifier_each_points_focuser_state(
        monkeypatch):
    """The wiring itself (#1364): a starved point's frame is classified with
    the focuser where THAT point was exposed and the sweep's start as the
    reference, the caller's own context fields kept."""
    import test_w2_2_autofocus_lightless_points as lightless
    from astrodeck.focus.autofocus import resolve_sweep

    lightless._plant_a_calibration()
    cam, foc = await lightless._rig()
    step = resolve_sweep(foc, None, 4).step
    p1, p2 = lightless.START + 2 * step, lightless.START + step
    field = lightless.synth.stars_frame()
    await lightless._wire(monkeypatch, cam, foc, {p1: field, p2: field}, {})
    lightless._script(monkeypatch, p1, p2,
                      then={"action": "failed", "reason": "not_enough_spread"})
    seen: list = []
    real = native_mod.classify

    def spy(frame, context=None):
        seen.append(context)
        return real(frame, context)

    monkeypatch.setattr(native_mod, "classify", spy)

    await lightless._sweep(cam, foc, frame_context=lightless.CONTEXT)

    assert [c.focuser_position for c in seen][:2] == [p1, p2], seen
    assert {c.focus_position for c in seen} == {lightless.START}
    assert all(c.reference is lightless.CONTEXT.reference for c in seen)
