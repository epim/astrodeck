# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The simulated flat panel lights a frame on a parked mount (#1395).

The panel is mounted on the scope, so its light does not depend on where the
tube points. ``SimCamera._render`` used to add the panel term inside the
"not parked" block together with the stars and the sky, so a lit panel on a
parked simulated mount rendered bias only: the ADU solver could never converge
there and a panel dusk-flats stage shot nothing.

The tests grade levels against bands, never exact floats: the noise draw is
seeded, but no assertion depends on it.
"""
from __future__ import annotations

import numpy as np
import pytest

import astrodeck.hub as hub_module
from astrodeck.devices.sim import build_sim_rig
from astrodeck.hub import Hub
from astrodeck.sequence.engine import SequenceEngine
from astrodeck.sequence.models import ExposureStep, SequencePlan, Target

pytestmark = pytest.mark.asyncio

GAIN = 100
OFFSET = 30
BIAS = 100.0 + OFFSET * 2.0      # 160 ADU, the sim's bias level


async def _rig(parked: bool):
    rig = build_sim_rig()
    cam, cc = rig["camera"], rig["covercalibrator"]
    await cam.connect()
    await cc.connect()
    rig["_rig"].parked = parked
    return cam, cc


async def _median(cam, seconds, *, light=True) -> float:
    frame = await cam.expose(seconds, GAIN, OFFSET, 1, light=light)
    return float(np.median(frame.data))


async def test_a_lit_panel_follows_the_exposure_on_a_parked_mount():
    cam, cc = await _rig(parked=True)
    await cc.calibrator_on(40)
    m1 = await _median(cam, 1.0)
    m2 = await _median(cam, 2.0)
    assert m1 - BIAS > 1000, f"the panel did not light a parked frame: {m1}"
    assert abs((m2 - BIAS) / (m1 - BIAS) - 2.0) < 0.02, (m1, m2)


async def test_a_parked_unlit_frame_is_still_bias_only():
    cam, cc = await _rig(parked=True)
    assert abs(await _median(cam, 1.0) - BIAS) < 3
    assert abs(await _median(cam, 4.0) - BIAS) < 3
    # A dark frame is never lit by the panel, whatever the mount is doing.
    await cc.calibrator_on(40)
    assert abs(await _median(cam, 1.0, light=False) - BIAS) < 3


async def test_the_unparked_render_is_unchanged():
    cam, cc = await _rig(parked=False)
    assert abs(await _median(cam, 0.5) - 171.0) < 3
    assert abs(await _median(cam, 1.0) - 182.0) < 3
    await cc.calibrator_on(40)
    # 40 * 60 ADU/s, times the gain's 1 + 100/200 (the panel follows the gain as
    # the sky does, #1395), plus the 182 ADU of bias and sky above: 3782.
    assert abs(await _median(cam, 1.0) - 3782.0) < 30


async def test_lit_against_unlit_is_a_wide_gap():
    cam, cc = await _rig(parked=False)
    unlit = await _median(cam, 1.0)
    await cc.calibrator_on(40)
    lit = await _median(cam, 1.0)
    assert lit / unlit > 10, (unlit, lit)


async def test_the_level_saturates_at_full_well():
    cam, cc = await _rig(parked=True)
    await cc.calibrator_on(255)
    frame = await cam.expose(10.0, GAIN, OFFSET, 1, light=True)
    assert cam.full_well == 65535
    assert int(frame.data.max()) == 65535
    assert int(np.median(frame.data)) == 65535, "the level wrapped"


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _plan(filters=("L", "R"), *, adu=8000, count=3, brightness=100):
    return SequencePlan(
        name="Flats", guide=False, dither_every=0, autofocus_every=0,
        meridian_flip=False,
        targets=[Target(
            name="flats", ra_hours=0.0, dec_deg=0.0, calibration=True,
            center=False, autofocus_first=False,
            steps=[ExposureStep(filter=f, exposure_s=1.0, gain=GAIN,
                                offset=OFFSET, count=count,
                                frame_type="Flat", adu_target=adu,
                                panel_brightness=brightness)
                   for f in filters])])


class Tap:
    """The filter of every SAVED flat the engine asks the hub for."""

    def __init__(self, hub, monkeypatch):
        self.saved: list[str] = []
        real = hub.capture

        async def capture(exposure_s, gain, offset, binning, **kw):
            if kw.get("frame_type", "Light") == "Flat" and kw.get("save", True):
                fw = hub.devices["filterwheel"]
                self.saved.append(fw.filter_names[await fw.get_position()])
            return await real(exposure_s, gain, offset, binning, **kw)
        monkeypatch.setattr(hub, "capture", capture)


async def test_dusk_flats_meter_and_shoot_with_the_mount_parked(
        sim_hub, monkeypatch, bus_lines):
    sim_hub.sim_rig.parked = True
    tap = Tap(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)
    eng.start(_plan())
    await eng._task
    assert eng._task.exception() is None, eng._task.exception()
    assert tap.saved == ["L", "L", "L", "R", "R", "R"], tap.saved
    said = [m for lvl, m, _src in bus_lines
            if lvl == "warning" and "did not converge" in m]
    assert not said, said
