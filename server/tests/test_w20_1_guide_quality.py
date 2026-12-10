# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Guiding that holds BADLY against the imaging scale is recalibrated once per
target, then said (#1299, the owner's ruling of 2026-12-10).

On 2026-11-10 the native guider held 3 to 4 arcsec RMS all night at an imaging
scale of about 0.97 arcsec per pixel, a smear of 3 to 4 pixels in every 30 s
sub. Every frame was under the fixed 5 arcsec reject ceiling and was accepted,
and the operator halved the sub length by hand (a restart: about eight minutes
of sky). The run now judges the guide RMS of each frame in imaging pixels:
over `GUIDE_QUALITY_PX` pixels on `GUIDE_QUALITY_FRAMES` frames in a row is bad
guiding, and then:

 * the first time for a target tonight, the guider is recalibrated once
   (stopped, its calibration cleared, started, settled);
 * after that, one warning per target per night, and the run carries on. The
   sub length is NOT changed.

The cases drive `_maybe_act_on_guide_quality` the way the frame loop does, one
call per frame, on a real engine and a real simulated hub, with a guider
double that counts what is done to it.

NAMED MUTANTS (scratch edits, never committed):
 * M1, in `_maybe_act_on_guide_quality`: `if n < GUIDE_QUALITY_FRAMES:` becomes
   `if n < 1:` (one bad frame recalibrates).
 * M2, in the same function: `self._guide_quality_recal.add(key)` is removed
   (the guider is recalibrated again and again).
 * M3, in the same function: `self._guide_quality_warned.add(key)` is removed
   (the warning is said on every run of bad frames).
 * M4, in the same function: `if rms <= limit:` becomes `if rms <= 1e9:` (the
   watch never sees bad guiding).
 * M5, in the same function: the `self._guide_quality_streak = None` that
   follows a good frame is removed (bad frames add up across good ones).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import AppConfig
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.engine import GuideVerdict
from astrodeck.sequence.models import ExposureStep, Target

SCALE = 1.0                                      # arcsec per pixel
BAD = engine_mod.GUIDE_QUALITY_PX * SCALE + 1.0  # arcsec RMS, over the limit
GOOD = 1.2


class _Guider:
    connected = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def stop_guiding(self):
        self.calls.append("stop")

    def clear_calibration(self):
        self.calls.append("clear")

    async def start_guiding(self):
        self.calls.append("start")


@pytest.fixture
async def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    g = _Guider()
    h.guider = g
    monkeypatch.setattr(h, "effective_optics",
                        lambda: {"image_scale_arcsec_px": SCALE})
    yield h, g
    await h.disconnect_all()


def _target(name="T") -> Target:
    return Target(name=name, ra_hours=0.0, dec_deg=20.0, center=False,
                  autofocus_first=False,
                  steps=[ExposureStep(filter="L", exposure_s=30.0, count=60)])


def _engine(hub, monkeypatch, lines):
    e = SequenceEngine(hub)
    t = _target()
    e.plan = SequencePlan(targets=[t], guide=True)
    e._cfg = AppConfig()

    async def sky_open(target, **kw):
        return False

    async def quiet(why, **kw):
        lines.append(("quiet", why))

    monkeypatch.setattr(e, "_sky_closed_before_recovery", sky_open)
    monkeypatch.setattr(e, "_await_guider_quiet", quiet)
    monkeypatch.setattr(e, "_set_state", lambda **kw: None)
    monkeypatch.setattr(engine_mod.bus, "log",
                        lambda lvl, msg, src="": lines.append((lvl, msg)))
    return e, t


async def _frames(e, t, rms_list, start=1000.0):
    """One call per frame, as the frame loop makes it: the last frame's
    verdict is in place, and the frame's start time says which frame it is."""
    for i, rms in enumerate(rms_list):
        e._frame_started_at = start + 40.0 * i
        e._frame_verdict = (None if rms is None
                            else GuideVerdict(rms, True, 12, 5.0))
        await e._maybe_act_on_guide_quality(t)


def _warnings(lines):
    return [m for lvl, m in lines if lvl == "warning"]


async def test_three_bad_frames_in_a_row_recalibrate_the_guider_once(
        rig, monkeypatch):
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    await _frames(e, t, [BAD, BAD])
    assert g.calls == [], "two frames are not a verdict"
    await _frames(e, t, [BAD], start=5000.0)
    assert g.calls == ["stop", "clear", "start"], g.calls
    said = _warnings(lines)
    assert len(said) == 1 and "recalibrating the guider once" in said[0], said
    assert "px of the 1.00\"/px imaging scale" in said[0], said
    assert ("quiet", "the next frame") in lines


async def test_the_recalibration_is_once_per_target_then_one_warning(
        rig, monkeypatch):
    """After the one recalibration the same target's bad guiding is SAID, once,
    and the run carries on: no second recalibration however long it lasts, and
    no sub-length change (the engine has no way here to make one)."""
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    await _frames(e, t, [BAD] * 3, start=1000.0)
    assert g.calls == ["stop", "clear", "start"]
    await _frames(e, t, [BAD] * 12, start=9000.0)
    assert g.calls == ["stop", "clear", "start"], "recalibrated a second time"
    said = _warnings(lines)
    assert len(said) == 2, said
    assert "recalibrating the guider once" in said[0]
    assert "after the recalibration; the run goes on and the sub length is " \
           "unchanged" in said[1], said[1]


async def test_a_good_frame_between_bad_ones_resets_the_run(rig, monkeypatch):
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    await _frames(e, t, [BAD, BAD, GOOD, BAD, BAD, GOOD, BAD, BAD])
    assert g.calls == [] and not _warnings(lines)


async def test_good_guiding_and_an_unjudged_frame_say_nothing(rig,
                                                              monkeypatch):
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    await _frames(e, t, [GOOD] * 6 + [None] * 4)
    assert g.calls == [] and not _warnings(lines)


async def test_a_frame_is_counted_once_however_often_the_loop_asks(
        rig, monkeypatch):
    """The frame loop's `continue` after a hold asks again with the same last
    frame in place: one frame is one count."""
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    e._frame_started_at = 1000.0
    e._frame_verdict = GuideVerdict(BAD, True, 12, 5.0)
    for _ in range(5):
        await e._maybe_act_on_guide_quality(t)
    assert g.calls == []


async def test_each_target_has_its_own_one_recalibration(rig, monkeypatch):
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    other = _target("U")
    other.id = "other-id"
    await _frames(e, t, [BAD] * 3, start=1000.0)
    await _frames(e, other, [BAD] * 3, start=9000.0)
    assert g.calls == ["stop", "clear", "start"] * 2, g.calls


async def test_an_unknown_imaging_scale_judges_nothing(rig, monkeypatch):
    hub, g = rig
    monkeypatch.setattr(hub, "effective_optics",
                        lambda: {"image_scale_arcsec_px": None})
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    await _frames(e, t, [BAD] * 5)
    assert g.calls == [] and not _warnings(lines)


async def test_an_unguided_plan_and_a_calibration_target_are_not_judged(
        rig, monkeypatch):
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    e.plan = SequencePlan(targets=[t], guide=False)
    await _frames(e, t, [BAD] * 5)
    e.plan = SequencePlan(targets=[t], guide=True)
    dark = Target(id="d", name="darks", ra_hours=0.0, dec_deg=0.0,
                  calibration=True, steps=[])
    await _frames(e, dark, [BAD] * 5, start=9000.0)
    assert g.calls == [] and not _warnings(lines)


async def test_a_closed_sky_spends_nothing(rig, monkeypatch):
    """A cloud is not a calibration: when the sky is closed the recalibration
    is neither made nor charged, and the next bad run can still make it."""
    hub, g = rig
    lines: list = []
    e, t = _engine(hub, monkeypatch, lines)
    closed = {"v": True}

    async def sky(target, **kw):
        return closed["v"]

    monkeypatch.setattr(e, "_sky_closed_before_recovery", sky)
    await _frames(e, t, [BAD] * 3, start=1000.0)
    assert g.calls == [] and not _warnings(lines)
    closed["v"] = False
    await _frames(e, t, [BAD] * 3, start=9000.0)
    assert g.calls == ["stop", "clear", "start"]


def test_the_frame_loop_asks_the_watch_after_the_pointing_re_check():
    """The watch is only worth its tests if the frame loop calls it (a text
    scan, as the repo's wiring tests are): one call, in `_run_step`'s frame
    loop, directly after the pointing re-check and before the guided-at-top
    read.

    MUTANT M6 (the call deleted from the frame loop): RED."""
    src = (Path(__file__).resolve().parents[1] / "astrodeck" / "sequence"
           / "engine.py").read_text(encoding="utf-8")
    src = src.replace("\r\n", "\n")
    calls = re.findall(r"^\s+await self\._maybe_act_on_guide_quality\(target\)$",
                       src, re.M)
    assert len(calls) == 1, calls
    assert re.search(
        r"await self\._maybe_recheck_pointing\(target\)\n(?:\s*#.*\n)*"
        r"\s+await self\._maybe_act_on_guide_quality\(target\)\n", src)
