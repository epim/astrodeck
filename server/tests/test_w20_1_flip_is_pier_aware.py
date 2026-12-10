# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The idle flip hold and the setup flip latch read the pier side (#1071, the
code half).

THE DEFECT. `schedule.flip_should_arm` answers on the countdown alone and its
window reaches past the meridian (the plan's lead plus a five minute margin),
so a mount that had ALREADY flipped and was set up again (an auto-resume after
a failed guider calibration, a cloud hold's re-point) read as owing a flip: the
latch armed, and the idle hold said "has reached its meridian flip point" about
a mount on the far side of the pier. On 2026-10-16 that line appeared after a
flip that had completed.

A target east of the meridian is shot with the tube on the WEST side and, once
crossed, on the EAST (`coords.pier_side_for_hour_angle`). A mount that reads
EAST while the target is inside the window has flipped.

The runaway of the post-flip guider needs rig data and is not touched here.

NAMED MUTANTS (scratch edits, never committed):
 * M1, in `schedule.flip_already_taken`: the side test `!= "east"` becomes
   `!= "nothing"` (the helper answers on the countdown alone, as the code did).
 * M2, in `_idle_flip_due`: the `flip_already_taken` early return is removed.
 * M3, in `_arm_meridian_flip`: the `and not flip_already_taken(...)` clause is
   removed.
 * M4, in `_side_for_flip_latch`: it returns None at once (the setup never
   reads the side).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import AppConfig
from astrodeck.devices.base import PierSide
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan, schedule
from astrodeck.sequence.models import ExposureStep, Target

LEAD = schedule.MERIDIAN_FLIP_LEAD_MIN
MARGIN = schedule.FLIP_ARM_MARGIN_MIN
#: A made-up site, not anybody's rig.
SITE = {"latitude": 40.0, "longitude": -74.0, "elevation_m": 10.0,
        "is_default": False}


# ------------------------------------------------------------ the pure rule

@pytest.mark.parametrize("hours,side,taken", [
    # inside the window (east of the meridian by less than lead + margin, or
    # past it): east is the flipped side, west is not
    (0.05, "east", True),
    (0.05, "west", False),
    (-0.05, "east", True),
    (-0.05, "west", False),
    # exactly at the window's edge
    ((LEAD + MARGIN) / 60.0, "east", True),
    # far east of the meridian: east is a mount on the wrong side, not a flip
    # that was taken
    (2.0, "east", False),
    # a side nobody can read says nothing
    (0.05, "unknown", False),
    (0.05, None, False),
    (0.05, "", False),
])
def test_a_mount_on_the_east_side_inside_the_window_has_flipped(
        hours, side, taken):
    assert schedule.flip_already_taken(hours, LEAD, side) is taken


def test_garbage_does_not_read_as_flipped():
    assert schedule.flip_already_taken("x", LEAD, "east") is False
    assert schedule.flip_already_taken(float("nan"), LEAD, "east") is False


# ---------------------------------------------------------------- the engine

@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    monkeypatch.setattr(Hub, "site", property(lambda self: SITE))
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _engine(hub):
    t = Target(name="T", ra_hours=0.0, dec_deg=20.0, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=3)])
    e = SequenceEngine(hub)
    e.plan = SequencePlan(targets=[t], meridian_flip=True, guide=False)
    e._cfg = AppConfig()
    return e, t


def _countdown(monkeypatch, hours):
    monkeypatch.setattr(engine_mod.schedule, "hours_to_meridian_flip",
                        lambda ra, lon, now=None: hours)


def _side(hub, monkeypatch, side: PierSide):
    async def pier():
        return side
    monkeypatch.setattr(hub.devices["telescope"], "pier_side", pier)


async def test_the_idle_hold_does_not_call_a_flipped_mount_due(
        sim_hub, monkeypatch):
    """Two minutes before the flip point on the countdown, the same target:
    the mount on the WEST side is due for its flip (the control, so the east
    case below cannot pass on a harness that never reaches the code), the
    mount on the EAST side has taken it."""
    e, t = _engine(sim_hub)
    _countdown(monkeypatch, (LEAD - 2.0) / 60.0)
    _side(sim_hub, monkeypatch, PierSide.WEST)
    assert await e._idle_flip_due(t, 0.0, ahead_s=600.0) is True
    _side(sim_hub, monkeypatch, PierSide.EAST)
    assert await e._idle_flip_due(t, 0.0, ahead_s=600.0) is False


async def test_the_idle_hold_does_not_call_a_flipped_mount_due_past_the_meridian(
        sim_hub, monkeypatch):
    """The 2026-10-16 shape: the flip completed, and the target is now a few
    minutes PAST the meridian, inside the arm window."""
    e, t = _engine(sim_hub)
    _countdown(monkeypatch, -3.0 / 60.0)
    _side(sim_hub, monkeypatch, PierSide.EAST)
    assert await e._idle_flip_due(t, 0.0, ahead_s=600.0) is False
    _side(sim_hub, monkeypatch, PierSide.WEST)
    assert await e._idle_flip_due(t, 0.0, ahead_s=600.0) is True


async def test_the_setup_latch_stays_disarmed_for_a_flipped_mount(
        sim_hub, monkeypatch):
    e, t = _engine(sim_hub)
    monkeypatch.setattr(e, "_flip_lead_s", lambda target: LEAD * 60.0)
    _countdown(monkeypatch, -3.0 / 60.0)
    e._arm_meridian_flip(t, side="west")
    assert e._flip_armed is True, "a mount that kept its side owes the flip"
    e._arm_meridian_flip(t, side="east")
    assert e._flip_armed is False, "a flipped mount owes nothing"
    e._arm_meridian_flip(t)
    assert e._flip_armed is True, "no side read: armed on the countdown alone"


async def test_a_setup_reads_the_side_for_the_latch(sim_hub, monkeypatch):
    """The setup's own read: a plan that flips, on a rig with a mount, asks the
    mount; a plan that does not flip never does."""
    e, _t = _engine(sim_hub)
    _side(sim_hub, monkeypatch, PierSide.EAST)
    assert await e._side_for_flip_latch(_t) == "east"
    e.plan = SequencePlan(targets=e.plan.targets, meridian_flip=False,
                          guide=False)
    assert await e._side_for_flip_latch(_t) is None


async def test_a_mosaic_panel_keeps_the_groups_own_rule(sim_hub, monkeypatch):
    """A panel of a mosaic is read as before: S2 ruled that a group's first
    hop past the meridian has nothing to compare its side with, so the latch
    stays armed for it (tests/test_group_pier_side_reference.py).

    MUTANT M6 (the `_group_of(target) is not None` clause removed from
    `_side_for_flip_latch`): RED."""
    e, t = _engine(sim_hub)
    _side(sim_hub, monkeypatch, PierSide.EAST)
    monkeypatch.setattr(e, "_group_of", lambda target: object())
    assert await e._side_for_flip_latch(t) is None
    monkeypatch.setattr(e, "_group_of", lambda target: None)
    assert await e._side_for_flip_latch(t) == "east"


def test_both_callers_of_the_latch_hand_it_the_side():
    """The setup that acquires a target and the cloud hold's re-point both arm
    the latch, and both read the side first (a text scan of the source, as the
    repo's wiring tests are).

    MUTANT M5 (either call loses its `side=` argument): RED."""
    src = (Path(__file__).resolve().parents[1] / "astrodeck" / "sequence"
           / "engine.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    calls = re.findall(r"self\._arm_meridian_flip\(\s*target,\s*side=await "
                       r"self\._side_for_flip_latch\(target\)\)", src)
    assert len(calls) == 2, calls
    bare = re.findall(r"self\._arm_meridian_flip\(target\)", src)
    assert bare == [], bare
