# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 (#1392): the three probe callers in the engine mark their frames.

``Hub.capture(probe=True)`` keeps a frame off the preview and the "save last
frame" buffer; it only helps if the callers say so. Each is driven through the
real engine method, with ``hub.capture`` replaced by a recorder that accepts
any keyword, and a control shows that a science frame never carries the
keyword (so no stub that predates it is disturbed).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from test_w14_sky_before_recovery import (  # noqa: E402,F401
    CLEAR, _rig, _target, sim_hub)

from astrodeck.sequence import SequenceEngine
from astrodeck.sequence.models import ExposureStep


async def test_the_sky_precheck_takes_a_probe_frame(sim_hub, monkeypatch):
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    await eng._maybe_recover_guiding(eng.plan.targets[0])
    assert len(rig.probes) == 1
    assert rig.probes[0].get("probe") is True
    assert rig.probes[0]["save"] is False


async def test_the_cloud_probe_takes_a_probe_frame(sim_hub, monkeypatch):
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    await eng._cloud_probe(eng.plan.targets[0])
    assert len(rig.probes) == 1
    assert rig.probes[0].get("probe") is True
    assert rig.probes[0]["save"] is False


async def test_flat_metering_takes_probe_frames(sim_hub, monkeypatch):
    eng, rig = _rig(sim_hub, monkeypatch, [{"stats": {"median": 25000.0}}])
    step = ExposureStep(filter="L", exposure_s=1.0, gain=125, offset=30,
                        binning=1, count=1, frame_type="Flat",
                        adu_target=25000)
    await eng._solve_flat_exposure(step, eng.plan.targets[0])
    assert rig.probes, "no metering frame was taken"
    assert all(p.get("probe") is True and p["save"] is False
               for p in rig.probes), rig.probes


async def test_a_science_frame_never_carries_the_probe_keyword(sim_hub,
                                                              monkeypatch):
    eng, rig = _rig(sim_hub, monkeypatch, [{"stats": {"median": 500.0}}])
    step = ExposureStep(filter="L", exposure_s=1.0, gain=125, offset=30,
                        binning=1, count=1)
    await eng._capture(step, eng.plan.targets[0])
    assert len(rig.probes) == 1
    assert "probe" not in rig.probes[0], rig.probes[0]
