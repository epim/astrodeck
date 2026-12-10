# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1432: every arm of the native guider's calibration-reuse gate says why it
refused a saved calibration.

Five of the seven refusal arms of ``NativeGuider._cal_reusable`` returned False
without a word; only the declination-rate arm (#18) and the orthogonality arm
(#111) logged. The operator saw a fresh 20 second calibration walk start with
no stated cause. Each silent arm now gives one announce-guarded warning in
words only (no declination, scale or pier value), and the dry-run call
(``announce=False``) stays quiet.

Pure Python: a stub camera and mount, the bus log captured.
"""
from __future__ import annotations

import pytest

import astrodeck.guide.native as native_mod
from astrodeck.guide.native import NativeGuider

SCALE = 2.0
PREFIX = "native guider: refusing a persisted calibration"


class _Cam:
    pixel_size_um = 3.75


class _Tel:
    pass


def _guider() -> NativeGuider:
    return NativeGuider(_Cam(), _Tel(),
                        config={"image_scale_arcsec": SCALE,
                                "image_scale_known": True, "binning": 1})


def _good() -> dict:
    return {"x_rate": 0.0035, "y_rate": 0.0035, "x_angle": 0.0,
            "y_angle": 1.5707963, "y_angle_error": 0.0,
            "declination": -0.0941, "pier_side": "west",
            "ra_parity": "unknown", "dec_parity": "unknown",
            "rotator_angle": 0.0, "binning": 1, "is_valid": True,
            "image_scale_arcsec": SCALE}


def _with(**changes) -> dict:
    cal = _good()
    for key, value in changes.items():
        if value is _DROP:
            del cal[key]
        else:
            cal[key] = value
    return cal


_DROP = object()

# (case id, the changed fields, a word the refusal must carry)
ARMS = [
    ("invalid", {"is_valid": False}, "invalid"),
    ("binning", {"binning": 2}, "binning"),
    ("declination_none", {"declination": None}, "declination"),
    ("declination_sentinel",
     {"declination": native_mod._UNKNOWN_DECLINATION}, "declination"),
    ("scale_missing", {"image_scale_arcsec": _DROP}, "image scale"),
    ("scale_not_positive", {"image_scale_arcsec": 0.0}, "image scale"),
    ("pier_none", {"pier_side": None}, "pier side"),
    ("pier_unknown", {"pier_side": "unknown"}, "pier side"),
    ("unreadable", {"binning": "not a number"}, "could not be read"),
]


@pytest.fixture
def lines(monkeypatch):
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(native_mod.bus, "log",
                        lambda level, message, source="": seen.append(
                            (level, message)))
    return seen


@pytest.mark.parametrize("name,changes,word", ARMS, ids=[a[0] for a in ARMS])
def test_each_refusal_arm_says_why_when_announced(lines, name, changes, word):
    g = _guider()
    assert g._cal_reusable(_with(**changes), announce=True) is False
    said = [m for lvl, m in lines if lvl == "warning" and m.startswith(PREFIX)]
    assert len(said) == 1, lines
    assert word in said[0], said[0]
    assert "calibrating afresh" in said[0]


@pytest.mark.parametrize("name,changes,word", ARMS, ids=[a[0] for a in ARMS])
def test_the_dry_run_call_stays_silent(lines, name, changes, word):
    g = _guider()
    assert g._cal_reusable(_with(**changes), announce=False) is False
    assert lines == []


def test_an_empty_calibration_is_refused_and_said(lines):
    assert _guider()._cal_reusable({}, announce=True) is False
    assert len([m for _, m in lines if m.startswith(PREFIX)]) == 1


def test_a_usable_calibration_is_reused_and_nothing_is_said(lines):
    assert _guider()._cal_reusable(_good(), announce=True) is True
    assert lines == []


def test_the_words_carry_no_value_from_the_calibration(lines):
    cal = _with(declination=-0.0941, binning=2)
    _guider()._cal_reusable(cal, announce=True)
    said = " ".join(m for _, m in lines)
    for value in ("0.0941", "2.0", "west"):
        assert value not in said
