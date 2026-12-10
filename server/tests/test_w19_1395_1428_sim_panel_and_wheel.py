# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The simulator's flat light follows the wheel and the gain (#1395), and its
filter wheel turns on the fast-test clock (#1428).

#1395: the simulated panel's term in ``SimCamera._render`` ignored the filter
and the gain, so the blackout carrier (slot 7, "Dark") passed the panel's full
light, and a lit panel read the same at gain 0 and gain 200. The sky term ignored
the filter too, so a light frame through slot 7 was not black on an unparked
mount. A twilight-sky flat could not meter either: the sky is 8 to 22 ADU/s at
gain 0 and the flat solver stops at 30 s, so no target of a few thousand ADU was
reachable. ``SimRig.sky_brightness_scale`` is the knob that lets a test make
the sky twilight-sized; its default leaves every frame as it was.

#1428: ``SimFilterWheel.set_position`` slept ``0.4 * slots`` seconds with a bare
``asyncio.sleep``, so every dark or filtered step of a simulated night paid
real time whatever ``ASTRODECK_FAST_TEST`` said. It now goes through
``_sim_delay`` like the mount slew and the rotator. The tests record the
duration handed to ``asyncio.sleep`` instead of timing it.

Levels are graded against bands, never exact floats: the noise draw is seeded
but no assertion depends on it.
"""
from __future__ import annotations

import asyncio

import numpy as np
import pytest

from astrodeck.devices.sim import SimFilterWheel, SimRig, build_sim_rig
from astrodeck.imaging.flats import FlatExposureSolver

pytestmark = pytest.mark.asyncio

OFFSET = 30
BIAS = 100.0 + OFFSET * 2.0      # 160 ADU, the sim's bias level
DARK_SLOT = 7


async def _rig(*, parked: bool, slot: int = 0):
    rig = build_sim_rig()
    cam, cc = rig["camera"], rig["covercalibrator"]
    await cam.connect()
    await cc.connect()
    rig["_rig"].parked = parked
    rig["_rig"].filter_slot = slot
    return rig["_rig"], cam, cc


async def _median(cam, seconds, gain, *, light=True) -> float:
    frame = await cam.expose(seconds, gain, OFFSET, 1, light=light)
    return float(np.median(frame.data))


# ------------------------------------------------------------------ #1395

@pytest.mark.parametrize("parked", [True, False], ids=["parked", "unparked"])
async def test_the_blackout_slot_passes_no_panel_light(parked):
    """A lit panel through slot 7 gives a black frame, parked or not. Slot 0
    is the control: the same panel through it lights the frame by thousands."""
    rig, cam, cc = await _rig(parked=parked, slot=0)
    await cc.calibrator_on(40)
    assert await _median(cam, 1.0, 100) - BIAS > 1000
    rig.filter_slot = DARK_SLOT
    assert abs(await _median(cam, 1.0, 100) - BIAS) < 3


async def test_the_blackout_slot_passes_no_sky():
    """On an unparked mount slot 7 is black too: the sky is light that comes
    through the wheel, as the stars do. A long exposure at slot 0 is the
    control, so a render with no sky at all cannot pass for this."""
    rig, cam, _cc = await _rig(parked=False, slot=0)
    assert await _median(cam, 10.0, 100) - BIAS > 100
    rig.filter_slot = DARK_SLOT
    assert abs(await _median(cam, 10.0, 100) - BIAS) < 3


async def test_the_panel_level_follows_the_slots_transmission():
    rig, cam, cc = await _rig(parked=True)
    await cc.calibrator_on(20)
    full = await _median(cam, 1.0, 0) - BIAS
    for slot, tx in ((1, 0.8), (4, 0.12), (5, 0.10)):
        rig.filter_slot = slot
        got = await _median(cam, 1.0, 0) - BIAS
        assert abs(got / full - tx) < 0.02, (slot, tx, got / full)


async def test_the_panel_level_follows_the_gain():
    """Gain 200 doubles the panel's ADU, as it does the sky's: the class
    comment that said "at gain 0" described a dependence the render lacked."""
    _rig_, cam, cc = await _rig(parked=True)
    await cc.calibrator_on(10)
    g0 = await _median(cam, 1.0, 0) - BIAS
    g200 = await _median(cam, 1.0, 200) - BIAS
    assert abs(g200 / g0 - 2.0) < 0.02, (g0, g200)


# The solver's longest exposure (imaging/flats.py ``max_exposure_s``).
_MAX_EXPOSURE_S = 30.0


async def _meter_sky(cam, target: float) -> tuple[str, float]:
    """Drive ``FlatExposureSolver`` against the simulated sky the way the
    twilight method does; returns its reason and the last median."""
    solver = FlatExposureSolver(target, initial_exposure_s=1.0,
                                max_exposure_s=_MAX_EXPOSURE_S, pedestal=BIAS)
    step = solver.first()
    measured = 0.0
    while True:
        measured = await _median(cam, step.exposure_s, 0)
        step = solver.update(measured)
        if step.done:
            return step.reason, measured


async def test_a_twilight_sky_cannot_meter_to_a_few_thousand_adu_at_the_default():
    """CONTROL, the defect as measured: at the default sky brightness a 30 s
    exposure tops out under 800 ADU and a target of 4000 can never converge."""
    _rig_, cam, _cc = await _rig(parked=False)
    reason, measured = await _meter_sky(cam, 4000.0)
    assert reason == "too_dim_at_max", (reason, measured)
    assert measured < 800


async def test_a_twilight_sized_sky_meters_to_a_few_thousand_adu():
    rig, cam, _cc = await _rig(parked=False)
    rig.sky_brightness_scale = 40.0
    reason, measured = await _meter_sky(cam, 4000.0)
    assert reason == "converged", (reason, measured)
    assert 3600 <= measured <= 4400, measured


async def test_the_default_sky_scale_leaves_the_render_as_it_was():
    """The knob defaults to 1.0, and a frame at the default is the one the
    pre-knob render drew (the unparked level pinned in
    test_p4_1395_sim_panel_lights_a_parked_frame at gain 100)."""
    rig, cam, _cc = await _rig(parked=False)
    assert rig.sky_brightness_scale == 1.0
    assert abs(await _median(cam, 1.0, 100) - 182.0) < 3


# ------------------------------------------------------------------ #1428

@pytest.fixture
def sleeps(monkeypatch):
    """Every duration handed to ``asyncio.sleep``; each sleep itself returns
    at once, so no test waits on what it records."""
    seen: list[float] = []
    real_sleep = asyncio.sleep

    async def record(delay, *a, **k):
        seen.append(float(delay))
        await real_sleep(0)
    monkeypatch.setattr(asyncio, "sleep", record)
    return seen


async def test_a_wheel_move_asks_for_no_dwell_under_the_fast_test_switch(
        monkeypatch, sleeps):
    monkeypatch.setenv("ASTRODECK_FAST_TEST", "1")
    fw = SimFilterWheel(SimRig())
    await fw.set_position(3)
    assert fw.rig.filter_slot == 3
    assert sleeps == [0.0], sleeps


async def test_a_wheel_move_keeps_its_dwell_without_the_switch(monkeypatch, sleeps):
    """CONTROL: the switch is what removes the dwell. Slot 0 to slot 3 is
    three moves, 0.4 s each."""
    monkeypatch.delenv("ASTRODECK_FAST_TEST", raising=False)
    fw = SimFilterWheel(SimRig())
    await fw.set_position(3)
    assert fw.rig.filter_slot == 3
    assert sleeps == [pytest.approx(1.2)], sleeps
