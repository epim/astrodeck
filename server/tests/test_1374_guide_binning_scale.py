# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1374: the native guider's image scale follows the guide binning.

``image_scale_arcsec`` in the guider's config is arcsec per UNBINNED guide
pixel; the guider keeps it as ``_unbinned_scale`` and derives the effective
``_image_scale`` (arcsec per pixel of the frame it really takes) from the
current binning. Every reader of the scale (the arcsec RMS, the runaway gate's
noise, the calibration step) then moves with the binning.

Pure Python: stub devices, no native wheel, no clock. Every pinned figure is
IEEE multiply, divide, ``math.ceil`` and ``math.sqrt``.
"""
from types import SimpleNamespace

import pytest

import astrodeck.config as configmod
import astrodeck.devices.backends.native_backend as nb
import astrodeck.guide.native as native_mod
from astrodeck.config import Optics
from astrodeck.devices.base import DeviceError
from astrodeck.guide.native import NativeGuider

# 3.75 um pixel behind a 200 mm guide scope, per UNBINNED pixel.
U = 206.265 * 3.75 / 200.0
RATES = (0.0020833333333333333, 0.0020833333333333333)


class _Cam:
    pixel_size_um = 3.75


class _Tel:
    pass


def _guider(binning=None, *, known=True, scale=U):
    cfg = {"image_scale_arcsec": scale, "image_scale_known": known}
    if binning is not None:
        cfg["binning"] = binning
    return NativeGuider(_Cam(), _Tel(), config=cfg)


class _StubEngine:
    """Engine stub returning pixel-space errors, like the Rust engine."""

    def __init__(self, px_err: float, rms_total: float | None = None):
        self._px = px_err
        self._rms = px_err if rms_total is None else rms_total

    def stats(self):
        return {"guiding": True, "rms_ra": self._px, "rms_dec": self._px,
                "rms_total": self._rms, "snr": 30.0,
                "recent": [(1.0, self._px, -self._px)]}


def _with_engine(g, engine):
    g._engine = engine
    g._active = True
    g._lost = False
    return g


# ---------------------------------------------------------------- the pin ---

@pytest.mark.parametrize("binning", [None, 1])
def test_an_unbinned_guider_is_bit_identical(binning):
    """Figures taken on the tree before the change: bin 1 (and no binning key)
    must not move by one bit."""
    g = _guider(binning)
    assert g._image_scale == 3.86746875
    assert g._noise_px() == 0.7757011611276755
    assert g._growth_px("ra") == 3.291021307245949
    cfg = g._build_engine_config(RATES)
    assert cfg["image_scale_arcsec"] == 3.86746875
    assert cfg["calibration_duration_ms"] == 1074

    class _Engine:
        def stats(self):
            return {"guiding": True, "rms_ra": 0.5, "rms_dec": 0.4,
                    "rms_total": 0.64, "snr": 30.0,
                    "recent": [(1.0, 0.5, -0.4)]}

    st = _with_engine(g, _Engine()).stats()
    assert st.recent[-1]["ra"] == 1.934
    assert st.recent[-1]["dec"] == -1.547
    assert st.rms_total == 2.48


# ------------------------------------------------------------- the scale ----

def test_a_binned_guider_scales_by_the_binning():
    assert _guider(2)._image_scale == 7.7349375
    assert _guider(3)._image_scale == pytest.approx(11.60240625, rel=1e-12)


def test_the_runaway_gate_noise_follows_the_binned_pixel():
    g = _guider(2)
    assert g._noise_px() == pytest.approx(0.38785058056383775)
    assert g._growth_px("ra") == pytest.approx(1.6455106536229744)


def test_calibration_steps_are_sized_for_the_binned_pixel():
    cfg2 = _guider(2)._build_engine_config(RATES)
    assert cfg2["image_scale_arcsec"] == 7.7349375
    # #1443: the 25 pixel distance floor is 25 UNBINNED pixels of sky, so it is
    # 13 binned pixels here (the step was 2148 ms for a leg of twice the sky).
    assert cfg2["calibration_distance"] == 13.0
    assert cfg2["calibration_duration_ms"] == 1117
    # bin 3: a 9 pixel leg, 1160 ms; inside the 300..2500 ms clamp.
    cfg3 = _guider(3)._build_engine_config(RATES)
    assert cfg3["calibration_distance"] == 9.0
    assert cfg3["calibration_duration_ms"] == 1160


@pytest.mark.parametrize("binning", [1, 2])
def test_the_reported_rms_equals_the_injected_arcsec_error(binning):
    injected = 4.0  # arcsec on the sky
    px = injected / (binning * U)  # what the engine sees in binned pixels
    g = _with_engine(_guider(binning), _StubEngine(px))
    st = g.stats()
    assert st.rms_total == pytest.approx(injected, abs=0.01)
    assert st.recent[-1]["ra"] == pytest.approx(injected, abs=0.01)
    assert st.recent[-1]["dec"] == pytest.approx(-injected, abs=0.01)


def test_an_unknown_scale_stays_a_pixel_unit_at_any_binning():
    g = _guider(2, known=False, scale=1.0)
    assert g._image_scale == 1.0
    assert _with_engine(g, _StubEngine(0.5)).stats().is_arcsec is False


# ------------------------------------------------------ changing binning ----

def test_changing_the_binning_when_idle_rescales_and_changing_it_back_restores():
    g = _guider(1)
    g.set_camera_settings(binning=2)
    assert g._image_scale == 7.7349375
    g.set_camera_settings(binning=1)
    assert g._image_scale == 3.86746875


def test_a_binning_change_is_still_refused_while_guiding_and_keeps_the_scale():
    g = _guider(1)
    g._phase_hint = "calibrating"
    with pytest.raises(DeviceError):
        g.set_camera_settings(binning=2)
    assert g._image_scale == 3.86746875
    assert g.camera_settings()["binning"] == 1


# ------------------------------------------------------------ the factory ---

def _built_guider(monkeypatch, binning):
    monkeypatch.setattr(nb, "NATIVE_AVAILABLE", True, raising=False)
    cfg = SimpleNamespace(
        optics=Optics(focal_length_mm=530.0, guide_focal_length_mm=200.0),
        guide=SimpleNamespace(exposure_s=2.0, gain=100, offset=30,
                              binning=binning))
    monkeypatch.setattr(configmod.config_store, "cfg", lambda: cfg)
    import astrodeck.providers as providers
    monkeypatch.setattr(providers, "NATIVE_AVAILABLE", True, raising=False)
    sess = nb.NativeSession("127.0.0.1")
    sess._devices["guide_camera"] = _Cam()
    sess._devices["telescope"] = _Tel()
    return sess.native_guider()


def test_build_native_guider_applies_the_configured_binning(monkeypatch):
    assert _built_guider(monkeypatch, 2)._image_scale == pytest.approx(2 * U)
    assert _built_guider(monkeypatch, 1)._image_scale == U


# ------------------------------------------------- the saved calibration ----

def _good_cal_dict(scale: float, binning: int) -> dict:
    """A persisted-calibration dict that passes every _cal_reusable arm but,
    possibly, the scale (the shape ``_persist_calibration`` writes)."""
    return {"x_rate": 0.0035, "y_rate": 0.0035, "x_angle": 0.0,
            "y_angle": 1.5707963, "y_angle_error": 0.0,
            "declination": -0.0941, "pier_side": "west",
            "ra_parity": "unknown", "dec_parity": "unknown",
            "rotator_angle": 0.0, "binning": binning, "is_valid": True,
            "image_scale_arcsec": scale}


def test_a_calibration_from_another_scale_is_refused_and_said(monkeypatch):
    lines = []
    monkeypatch.setattr(native_mod.bus, "log",
                        lambda level, message, source="": lines.append(
                            (level, message, source)))
    g = _guider(2)
    # Saved before the change: binned, but with the unbinned scale on record.
    assert g._cal_reusable(_good_cal_dict(U, 2), announce=True) is False
    said = [m for lvl, m, _ in lines
            if lvl == "warning" and "refusing a persisted calibration measured at" in m]
    assert len(said) == 1
    # Saved at this binning after the change: reused, nothing said.
    lines.clear()
    assert g._cal_reusable(_good_cal_dict(2 * U, 2), announce=True) is True
    assert not [m for _, m, _ in lines
                if "refusing a persisted calibration measured at" in m]
