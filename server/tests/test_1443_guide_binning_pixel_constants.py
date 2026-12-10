# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1443: pixel-valued native guider numbers keep their meaning at guide
binning 2 and above.

#1374 made the image scale follow the guide binning (arcsec per pixel of the
frame actually taken). Four pixel-valued numbers were chosen at binning 1 and
left as plain pixels, so each covered ``binning`` times the sky afterwards. Each
is now decided and pinned:

* dither distance: a SKY distance (the setting is in unbinned pixels), so the
  lock moves by the setting over the binning, in binned pixels;
* calibration distance floor: a SKY distance, 25 unbinned pixels, sent to the
  engine in binned pixels when it would bind;
* re-lock "same star" radius: a SENSOR distance (centroid jitter), unchanged
  binned pixels;
* search region: a SENSOR distance the host shares with the engine, unchanged
  binned pixels, forwarded to the engine verbatim.

Every binning-1 case is a control that was green before the change.
Pure Python: stub engine, no wheel, no clock.
"""
from __future__ import annotations

import math

import pytest

import astrodeck.guide.native as native_mod
from astrodeck.guide.native import NativeGuider

# 3.75 um pixel behind a 200 mm guide scope, per UNBINNED pixel.
U = 206.265 * 3.75 / 200.0
RATES = (0.0020833333333333333, 0.0020833333333333333)


class _Cam:
    pixel_size_um = 3.75


class _Tel:
    pass


def _guider(binning=1, *, known=True, scale=U, **extra) -> NativeGuider:
    cfg = {"image_scale_arcsec": scale, "image_scale_known": known,
           "binning": binning}
    cfg.update(extra)
    return NativeGuider(_Cam(), _Tel(), config=cfg)


# ------------------------------------------------------------------ dither --

class _DitherEngine:
    def __init__(self, guider: NativeGuider):
        self.guider = guider
        self.offsets: list[tuple[float, float]] = []

    def dither(self, dx, dy):
        self.offsets.append((dx, dy))
        self.guider._settle_done.set()


async def _dither(g: NativeGuider, pixels: float):
    g._engine = _DitherEngine(g)
    g._active = True
    await g.dither(pixels)
    return g._engine.offsets[0]


@pytest.mark.parametrize("binning,expected", [(1, 3.0), (2, 1.5), (3, 1.0)])
async def test_the_dither_is_a_sky_distance(binning, expected):
    g = _guider(binning)
    dx, dy = await _dither(g, 3.0)
    assert math.hypot(dx, dy) == pytest.approx(expected, rel=1e-12)
    # The re-lock radius is widened by what the engine was told, in the same
    # binned pixels.
    assert g._lock_moved_px == pytest.approx(expected, rel=1e-12)


async def test_the_same_dither_is_the_same_arcsec_at_binning_1_and_2():
    d1 = math.hypot(*await _dither(_guider(1), 3.0)) * _guider(1)._image_scale
    d2 = math.hypot(*await _dither(_guider(2), 3.0)) * _guider(2)._image_scale
    assert d2 == pytest.approx(d1, rel=1e-12)


async def test_an_unknown_scale_leaves_the_dither_in_pixels():
    g = _guider(2, known=False, scale=1.0)
    dx, dy = await _dither(g, 3.0)
    assert math.hypot(dx, dy) == pytest.approx(3.0, rel=1e-12)


# ---------------------------------------------------- calibration distance --

def test_binning_1_sends_no_calibration_distance_and_keeps_its_step():
    cfg = _guider(1)._build_engine_config(RATES)
    assert "calibration_distance" not in cfg
    assert cfg["calibration_duration_ms"] == 1074


@pytest.mark.parametrize("binning,floor", [(2, 13.0), (3, 9.0)])
def test_the_floor_is_25_unbinned_pixels_of_sky(binning, floor):
    cfg = _guider(binning)._build_engine_config(RATES)
    assert cfg["calibration_distance"] == floor
    # What the engine is told the leg crosses is the sky the step is sized for.
    g = _guider(binning)
    px_s = RATES[0] * 3600.0 / g._image_scale
    assert cfg["calibration_duration_ms"] == int(
        max(300, min(2500, floor / px_s / 12 * 1000.0)))


def test_the_twenty_arcsec_arm_still_wins_where_it_is_larger():
    # 0.5 arcsec per unbinned pixel, binned 2: 1.0 arcsec per binned pixel, so
    # 20 arcsec is 20 pixels, above the 13 pixel floor.
    cfg = _guider(2, scale=0.5)._build_engine_config(RATES)
    assert cfg["calibration_distance"] == 20.0


def test_a_pinned_calibration_distance_is_not_overridden():
    cfg = _guider(2, calibration_distance=40.0)._build_engine_config(RATES)
    assert cfg["calibration_distance"] == 40.0


def test_an_unknown_scale_keeps_the_pixel_floor():
    cfg = _guider(2, known=False, scale=1.0)._build_engine_config(RATES)
    assert "calibration_distance" not in cfg


# ------------------------------------------------- the sensor distances -----

class _LockEngine:
    def __init__(self, tracking):
        self._tracking = tracking

    def stats(self):
        return {"guiding": True, "lock": (100.0, 100.0),
                "tracking": self._tracking}

    def dump_calibration(self):
        return None


def _relock(monkeypatch, binning: int, moved_px: float) -> list[str]:
    lines: list[tuple[str, str]] = []
    monkeypatch.setattr(native_mod.bus, "log",
                        lambda level, message, source="": lines.append(
                            (level, message)))
    g = _guider(binning)
    g._engine = _LockEngine((100.0 + moved_px, 100.0))
    g._lock_xy = (100.0, 100.0)
    g._relock_pending = True
    g._find_stars = lambda frame: [(100.0 + moved_px, 100.0)]
    g.dump_flight_recorder = lambda *a, **k: None
    g._note_lock({"action": "idle"}, object(), False)
    return [m for _, m in lines]


@pytest.mark.parametrize("binning", [1, 2, 3])
def test_the_same_star_radius_is_binned_pixels_at_any_binning(
        monkeypatch, binning):
    inside = _relock(monkeypatch, binning, 1.4)
    assert any("re-acquired the same star" in m for m in inside), inside
    outside = _relock(monkeypatch, binning, 1.6)
    assert any("re-locked on a star" in m for m in outside), outside


@pytest.mark.parametrize("binning", [1, 2])
def test_the_search_region_is_binned_pixels_shared_with_the_engine(binning):
    g = _guider(binning)
    assert g._relock_radius_px() == 15.0
    pinned = _guider(binning, search_region=10.0)
    assert pinned._relock_radius_px() == 10.0
    assert pinned._build_engine_config(RATES)["search_region"] == 10.0


# ------------------------------------ gaps the issue names in the #1374 tests --

class _CappedTel:
    max_pulse_ms = 1000


@pytest.mark.parametrize("binning,floor", [(2, 13.0), (3, 9.0)])
def test_the_single_pulse_cap_clamp_holds_for_a_binned_calibration(
        binning, floor):
    g = NativeGuider(_Cam(), _CappedTel(),
                     config={"image_scale_arcsec": U, "image_scale_known": True,
                             "binning": binning})
    cfg = g._build_engine_config(RATES)
    px_s = RATES[0] * 3600.0 / g._image_scale
    step = int(max(300, min(2500, floor / px_s / 12 * 1000.0)))
    assert step > 1000           # the cap really binds in this configuration
    assert cfg["calibration_duration_ms"] == 1000
    need = math.ceil(12 * step / 1000)
    assert cfg["max_steps"] == int(need * 60 / 12)
    assert cfg["calibration_distance"] == floor


class _GuidingEngine:
    def stats(self):
        return {"guiding": True, "rms_ra": 0.5, "rms_dec": 0.4,
                "rms_total": 0.64, "snr": 30.0, "recent": [(1.0, 0.5, -0.4)]}


def test_refresh_leaves_a_guiding_guider_alone_even_with_no_phase_hint():
    from astrodeck.config import Optics
    g = NativeGuider(_Cam(), _Tel(), config={
        "image_scale_arcsec": U, "image_scale_known": True,
        "scale_from_optics": True, "binning": 1})
    g._engine = _GuidingEngine()
    g._active = True
    g._lost = False
    assert g.stats().guiding is True
    assert g._phase_hint is None
    g.refresh_guide_scale(Optics(guide_focal_length_mm=400.0))
    assert g._image_scale == U
