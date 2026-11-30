# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The group harness camera returns what the simulator camera returns, and one
flow-rig night shoots a panel flat set (#1324, WP 15.5).

THE CLASS: a test double that returns less than the real thing hides the code
under test. The harness replaces ``Hub.capture`` with a stub whose result
carried five keys; the real result (``Hub._publish_preview``'s ``info``)
carries more than thirty, and the flat metering reads ``info["stats"]["median"]``.
A flow with a DUSK FLATS node run on the harness therefore failed inside the
stage with ``KeyError: 'stats'``, and the stage's tests ran on the real
``sim_hub`` instead, so no night on the harness ever shot a flat.

What these tests keep:

* the stub's result and the real result cannot drift apart unnoticed: every
  key the real result has that the stub lacks is named in ``NOT_CARRIED``,
  with who reads it and why the stub may go without; a key the real result
  gains, or one the stub loses, fails the comparison;
* the stub's ``stats`` are measured from the pixels the stub returns, so a
  metering loop converging on them is converging on something;
* a flow with a DUSK FLATS node, run through ``POST /api/flows/{id}/run``,
  meters a panel flat, shoots the set at the metered exposure, and goes on to
  its first light.

Both clocks are the night's (``Night`` pins ``engine.time`` and the schedule's)
and the flow rig pins the local zone; nothing sleeps.

NAMED MUTANTS, each from a byte backup of ``tests/_group_harness.py``, sha256
compared after the restore:

  M1  the ``stats`` block taken out of the stub's result: the night's stage
      fails with ``KeyError: 'stats'`` (the issue's error).
  M2  ``stats`` a constant instead of measured from the frame: the test that
      ties the median to the pixels fails.
  M3  a key taken out of the stub's result (``saved_path``): the key-set
      comparison fails.
"""
from __future__ import annotations

import numpy as np
import pytest

from astrodeck.imaging.processing import frame_stats
from astrodeck.sequence.engine import FLAT_METER_MAX_S

from _flow_night import FlowRig, flow_rig, mosaic_flow  # noqa: F401 (fixture)
from _group_harness import (FRAME_FULL_WELL, Night, group_hub,  # noqa: F401
                            group_store, ra_at)

#: The real capture result's keys that the stub does not carry, each with the
#: reader (or "none") and why the stub can go without. A new key in the real
#: result is not in this table, so the comparison fails until someone decides.
#: ``filter``, ``ecc``, ``star_list``, ``star_flux_median`` and ``cloud`` are
#: read by the engine with ``.get`` and mean "not measured" when absent, which
#: is what the stub's frames are (no wheel, no star field to grade).
NOT_CARRIED = {
    "filter": "engine._resolved_filter: falls back to the step's filter",
    "ecc": "engine frame ledger: absent means not measured",
    "star_list": "engine frame metrics: absent means no marks",
    "star_flux_median": "none in the engine; the preview's flux figure",
    "cloud": "cloudstate.verdict_from_info: absent feeds no verdict",
    "id": "preview history id; the stub publishes no preview",
    "ts": "preview timestamp; the stub publishes no preview",
    "exposure_s": "none in the engine; the preview contract's echo",
    "gain": "none in the engine; the preview contract's echo",
    "binning": "none in the engine; the preview contract's echo",
    "source": "preview contract: which camera path made the frame",
    "is_stretched": "preview contract: NINA's pre-rendered frame flag",
    "data_is_linear": "preview contract: linear versus stretched",
    "full_well": "preview contract: the well depth",
    "pixel_scale_arcsec": "preview contract: the scale bar",
    "bayer_pattern": "preview contract: the colour filter array",
    "saved_local": "preview contract: the file is on this machine",
    "field": "preview contract: the plate-solved field",
    "histogram": "preview contract: the display histogram",
    "histogram_linear": "preview contract: the linear histogram",
    "histogram_domain": "preview contract: which domain the histogram is",
    "display_width": "preview contract: the rendered image's width",
    "display_height": "preview contract: the rendered image's height",
    "mime": "preview contract: the rendered image's type",
    "has_lossless": "preview contract: a lossless copy is held",
    "auto_levels": "preview contract: the stretch handles",
}

ADU_TARGET = 8000
BAND = (ADU_TARGET * 0.9, ADU_TARGET * 1.1)
FLATS = 3
ANCHOR_MECH, ANCHOR_OFFSET = 100.0, 10.0

#: The flow: the S5 probe's mosaic with a DUSK FLATS node armed ahead of the
#: TARGET, so the stage runs once, before the first light.
def flats_mosaic() -> dict:
    graph = mosaic_flow(ra_hours=ra_at(-2.0), plan="L 10", cycles=1)
    graph["nodes"].append(
        {"id": "nF", "type": "duskflats", "x": 30, "y": 0,
         "params": {"method": "Flat panel",
                    "window": "Sun 0\u00b0 \u2026 \u22126\u00b0",
                    "filters": "Tonight's plan only", "adu": ADU_TARGET,
                    "count": FLATS}})
    graph["edges"].append({"id": "e0", "from": "nF", "fromPort": "done",
                           "to": "n2", "toPort": "arm"})
    return graph


def calibrate_the_rotator(hub) -> None:
    """The rotator is synced and its last sky-angle record is calibrated, the
    state a night that has solved and synced once is in: the stage turns the
    rotator to each panel's angle only when it can name the metal's angle, and
    shoots no flat otherwise (test_w4_1b_flat_angles.py's ``_calibrate``)."""
    rot = hub.devices["rotator"]
    rot.synced = True
    rot.sync_offset_deg = ANCHOR_OFFSET
    hub.last_sky_angle = {
        "pa_deg": 90.0, "exposed_at": 1.0, "solved_at": 1.0,
        "source": "plate solve + sync", "pier_side": None,
        "camera": "Sim Camera", "calibrated": True, "reason": None,
        "mechanical_deg": ANCHOR_MECH, "rotator_before_deg": None,
        "offset_deg": ANCHOR_OFFSET}
    hub._rotator_sky_sign = 1


async def test_the_stub_and_the_real_result_differ_by_exactly_the_named_keys(
        group_hub, monkeypatch):
    """Every key the real camera path returns is in the stub's result or in
    ``NOT_CARRIED``, and nothing in ``NOT_CARRIED`` is in the stub: the two
    results cannot drift apart without this failing.

    RED on the unchanged harness (no ``stats``) and under M3 (``saved_path``
    taken out of the stub), observed:

        AssertionError: the real capture result has keys the stub neither
        carries nor names in NOT_CARRIED: ['saved_path']
    """
    real = await group_hub.capture(0.2, 100, 30, 1, save=True, target="M31",
                                   frame_type="Light")
    night = Night(group_hub, monkeypatch)
    try:
        stub = await group_hub.capture(0.2, 100, 30, 1, save=True,
                                       target="M31", frame_type="Light")
    finally:
        await night.close()
    unnamed = sorted(set(real) - set(stub) - set(NOT_CARRIED))
    assert not unnamed, (
        f"the real capture result has keys the stub neither carries nor "
        f"names in NOT_CARRIED: {unnamed}")
    stale = sorted(set(NOT_CARRIED) & set(stub))
    assert not stale, f"NOT_CARRIED names keys the stub now carries: {stale}"
    gone = sorted(set(NOT_CARRIED) - set(real))
    assert not gone, f"NOT_CARRIED names keys the real result lost: {gone}"
    extra = sorted(set(stub) - set(real))
    assert not extra, f"the stub carries keys the real result does not: {extra}"


async def test_the_stub_measures_its_stats_from_the_pixels_it_returns(
        group_hub, monkeypatch):
    """The ``stats`` of each frame are the frame's own: the median the flat
    metering reads is the median of the stub's pixels, and a brighter flat
    reads brighter.

    RED under M2 (the median a constant), observed:

        AssertionError: the reported stats are not the stats of the frame's
        pixels: {'min': 8000, 'max': 8000, 'mean': 8000.0, 'median': 8000,
        'std': 0.0, 'clipped': 0}
    """
    night = Night(group_hub, monkeypatch)
    try:
        for exposure in (0.5, 1.0, 2.0):
            await group_hub.capture(exposure, 100, 30, 1, save=False,
                                    frame_type="Flat")
    finally:
        await night.close()
    assert len(night.frames) == 3, "premise: one frame record per capture"
    medians = []
    for frame in night.frames:
        stats = frame.result["stats"]
        assert stats == frame_stats(frame.data, FRAME_FULL_WELL), (
            f"the reported stats are not the stats of the frame's pixels: "
            f"{stats}")
        assert stats["median"] == int(np.median(frame.data)), (
            f"the reported median {stats['median']} is not the median of "
            f"the frame's pixels ({int(np.median(frame.data))})")
        medians.append(stats["median"])
    assert medians == sorted(set(medians)), (
        f"a longer flat exposure did not read brighter: {medians}")


async def test_a_dusk_flats_flow_shoots_a_panel_flat_set_and_goes_to_its_light(
        flow_rig):
    """A flow with a DUSK FLATS node, run through ``POST /api/flows/{id}/run``
    on the harness, meters the panel, shoots the set at the metered exposure
    and then takes its first light.

    RED on the unchanged harness (M1), observed:

        AssertionError: the stage shot no flat set; it said: [..., "DUSK
        FLATS stopped after 0 set(s): 'stats' - the night goes on without
        the rest", 'DUSK FLATS: 0 set(s) shot, 0 skipped (the library had
        them)']

    (the stage's own handler logs the ``KeyError: 'stats'`` the issue
    reports; the engine's run survives it, as it should)
    """
    night = await flow_rig.night()
    calibrate_the_rotator(night.hub)
    fid = await flow_rig.save_flow(flats_mosaic())
    r = await flow_rig.run(fid)
    assert r.status_code == 200, r.text
    await night.finish()

    said = night.said("DUSK FLATS")
    frames = night.frames
    flats = [f for f in frames if f.frame_type == "Flat"]
    trials = [f for f in flats if not f.save]
    shot = [f for f in flats if f.save]
    assert shot, f"the stage shot no flat set; it said: {said}"
    assert len(shot) == FLATS, (
        f"{FLATS} flats were asked for on the one set: {len(shot)}")
    assert {f.frame_type for f in shot} == {"Flat"}

    # The metering is real: it started off the band and moved to it.
    assert len(trials) >= 2, f"the metering took {len(trials)} trial(s)"
    assert not BAND[0] <= trials[0].result["stats"]["median"] <= BAND[1], (
        "premise: the seed exposure already sat in the band, so nothing "
        "was metered")
    assert len(trials) <= FLAT_METER_MAX_S
    settled = trials[-1]
    assert BAND[0] <= settled.result["stats"]["median"] <= BAND[1], (
        f"the last trial is not in the target band: "
        f"{settled.result['stats']}")

    # The set was shot at the exposure the metering settled on, and each
    # frame sits in the band.
    assert {f.exposure_s for f in shot} == {settled.exposure_s}, (
        f"the set was not shot at the settled exposure "
        f"{settled.exposure_s}: {[f.exposure_s for f in shot]}")
    for f in shot:
        median = f.result["stats"]["median"]
        assert BAND[0] <= median <= BAND[1], (
            f"a settled flat is outside the target band {BAND}: {median}")

    # The flats come first, then the first light.
    lights = [f for f in frames if f.frame_type == "Light"]
    assert lights, "the night did not go on to its first light"
    assert frames.index(shot[-1]) < frames.index(lights[0]), (
        "a light was taken before the last flat")
    assert any(" set(s) shot" in line and "1 set(s)" in line for line in said), said
