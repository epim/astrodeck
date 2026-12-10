# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A failed dither's settle wait and a calibration target's hold are events,
not per-frame overhead (#1431, the two cases the first change left).

`_record_frame` leaves a frame out of `_overhead_ema` when `_frame_had_event` is
set. Package 17.10 set it for the guiding holds. Two waits still fed the average:

  1. the settle wait of a dither that FAILED. Only a dither that landed marked
     the frame, so up to the whole settle window (90 s on the native guider)
     of a failure went into the per-frame overhead;
  2. a hold on a CALIBRATION target (a cloud hold, a safety pause, a resumed
     pause). A light target's release runs `_setup_target`, whose end sets the
     flag; a calibration target has no setup, so nothing did. `_restart_frame_clock`
     (the helper every such wait ends with) now sets it too.

The tests read the flag at the moment the wait ends, which is what the next
banked frame reads. Named mutants:

* "failed dither unmarked" (the assignment after ``dither failed`` removed):
  ``test_a_failed_dither_marks_the_frame_as_carrying_an_event``.
* "the helper restarts only the clock" (``_restart_frame_clock`` without the
  flag): ``test_a_cloud_hold_on_a_calibration_target_marks_an_event`` and
  ``test_resuming_a_pause_marks_an_event``.
"""
from __future__ import annotations

import time

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import AppConfig
from astrodeck.devices.base import DeviceError
from astrodeck.guide.base import GuideStats
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.instructions import FiredAction
from astrodeck.sequence.models import ExposureStep, Target

pytestmark = pytest.mark.asyncio

SETTLE_FAILED = "native guider: dither settle failed (settle timed out)"


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    monkeypatch.setenv("ASTRODECK_SIM_LEGACY_GUIDER", "1")
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


class _Stop(Exception):
    """Ends `_run_step` once the observation has been made."""


def _target() -> Target:
    return Target(name="NGC 7331", ra_hours=1.0, dec_deg=40.0, center=False,
                  autofocus_first=False,
                  steps=[ExposureStep(filter="L", exposure_s=0.01, count=1)])


def _rig(sim_hub, monkeypatch, *, dither_fails: bool):
    """An engine on the sim hub with a guider that is guiding and whose dither
    either fails its settle or lands, and every gate stubbed that is not under
    test. ``seen["flag"]`` is `_frame_had_event` read right after the dither
    block (at `_maybe_hold_for_dither_failures`, the call that follows it)."""
    seen: dict = {"flag": None}
    g = sim_hub.guider

    async def is_active():
        return True

    async def dither(pixels=3.0, settle=None):
        e._frame_had_event = False          # nothing marked this frame yet
        if dither_fails:
            raise DeviceError(SETTLE_FAILED)

    monkeypatch.setattr(g, "is_active", is_active)
    monkeypatch.setattr(g, "dither", dither)

    def stats():
        now = time.time()
        return GuideStats(
            guiding=True, phase="guiding", is_arcsec=True,
            recent=[{"t": now - k, "ra": 0.1, "dec": 0.0} for k in range(4)])

    monkeypatch.setattr(g, "stats", stats)

    e = SequenceEngine(sim_hub)
    e.plan = SequencePlan(guide=True, recover_guiding=True, dither_every=1)
    cfg = AppConfig()
    cfg.guide.dither_settle_fail_limit = 0     # the walking-field hold off
    e._cfg = cfg
    e._done = {}
    e._frames_done = 0
    e._frames_since_dither = 1                 # a dither is due on frame 1

    async def _noop(*a, **k):
        return None

    for name in ("_safety_gate", "_enforce_altitude_floor",
                 "_maybe_meridian_flip", "_enforce_flip_owed"):
        monkeypatch.setattr(e, name, _noop)
    monkeypatch.setattr(e, "_enforce_stop_boundary", lambda target: None)

    async def observe(target=None):
        seen["flag"] = e._frame_had_event
        raise _Stop()

    monkeypatch.setattr(e, "_maybe_hold_for_dither_failures", observe)
    return e, seen


async def test_a_failed_dither_marks_the_frame_as_carrying_an_event(
        sim_hub, monkeypatch):
    """MUTANT "failed dither unmarked": RED, the flag is still False after a
    dither whose settle failed."""
    e, seen = _rig(sim_hub, monkeypatch, dither_fails=True)
    t = _target()
    with pytest.raises(_Stop):
        await e._run_step(0, 0, t, t.steps[0])
    assert seen["flag"] is True, (
        "a failed dither's settle wait left the frame unmarked, so its whole "
        "length is taken as per-frame overhead")


async def test_control_a_dither_that_landed_still_marks_the_frame(
        sim_hub, monkeypatch):
    """CONTROL, green before and after."""
    e, seen = _rig(sim_hub, monkeypatch, dither_fails=False)
    t = _target()
    with pytest.raises(_Stop):
        await e._run_step(0, 0, t, t.steps[0])
    assert seen["flag"] is True


async def test_a_cloud_hold_on_a_calibration_target_marks_an_event(
        sim_hub, monkeypatch):
    """The `hold_for_clear` instruction on a calibration target runs the one
    `_hold_for_clear`, whose release runs no setup. It must still leave the
    next banked frame marked.

    MUTANT "the helper restarts only the clock": RED, the flag is False."""
    e = SequenceEngine(sim_hub)
    e.plan = SequencePlan(guide=False, dither_every=0, autofocus_every=0,
                          meridian_flip=False)
    e._cfg = AppConfig()

    async def _noop(*a, **k):
        return None

    async def ticks(target, span):
        await engine_mod.asyncio.sleep(min(span, 0.01))

    for name in ("_checkpoint", "_safety_gate", "_frame_alerts_tick",
                 "_cooler_gate"):
        monkeypatch.setattr(e, name, _noop)
    monkeypatch.setattr(e, "_enforce_stop_boundary", lambda target: None)
    monkeypatch.setattr(e, "_hold_watch_ticks", ticks)
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.01)
    looks = {"n": 0}

    async def probe(target):
        looks["n"] += 1
        return looks["n"] <= 2                      # True = cloudy

    monkeypatch.setattr(e, "_cloud_probe", probe)
    dark = Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
                  autofocus_first=False,
                  steps=[ExposureStep(exposure_s=0.01, count=1,
                                      frame_type="Dark")])
    e._frame_had_event = False

    await e._dispatch_actions(
        [FiredAction("i1", "hold_for_clear", "clouds", "info")], dark, None)

    assert looks["n"] > 2, "premise: the hold waited out the cloud"
    assert e._frame_had_event is True, (
        "the hold on a calibration target left the next frame unmarked, so "
        "the whole hold is taken as per-frame overhead")


async def test_resuming_a_pause_marks_an_event(sim_hub):
    """The operator's pause is time nobody asked the camera for a frame: its
    exit restarts the frame clock, and now marks the frame too.

    MUTANT "the helper restarts only the clock": RED."""
    e = SequenceEngine(sim_hub)
    e._pause_started_at = time.time() - 30.0
    e._frame_had_event = False
    e.resume()
    assert e._frame_had_event is True
