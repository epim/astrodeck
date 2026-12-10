# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A guide calibration taken while the mount is judged far off the pole is not
saved (#1448).

WHAT HAPPENED (2026-12-07). The resume ladder's first centring error was far
beyond any tolerance (a mount about 7 degrees off the pole), the run went on to
calibrate the guider, and ``native guider: saved calibration for profile ...``
kept that calibration for reuse. Wave 18 added the flag
(``first_error_far_off``, a boolean, never a figure) and the words.

WHAT IT DOES NOW. The arm tells the guider (``note_far_off_pole``): True after
a re-centre that reports the far-off flag, False only after one that centred
with no such flag. While it is tonight's, ``_persist_calibration`` writes
nothing and says why in words. A guider with no such method (PHD2) is not
asked.

THE POLAR-ERROR ESTIMATE of the same issue is not here: see the report.

MUTANTS: the arm not telling the guider; ``_persist_calibration`` ignoring the
latch.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import astrodeck.guide.native as nativemod
from astrodeck.guide.native import NativeGuider
from astrodeck.events import bus

from _simhub import sim_hub  # noqa: F401 (the fixture `rig` asks for it)
from test_w13_2_resume_set_target import (M31, _dark_clock, _session,  # noqa: F401
                                          _target, rig)

from astrodeck.sequence.session import session_store


# ----------------------------------------------------- the guider's side

def _guider(tmp_path):
    """A guider with just what ``_persist_calibration`` reads."""
    g = object.__new__(NativeGuider)
    g.profile_id = "p"
    g._cal_discarded = False
    g._far_off_pole_night = None
    g._image_scale = 2.0
    g._engine = SimpleNamespace(dump_calibration=lambda: {"x_rate": 1.0})
    path = tmp_path / "p.json"
    g._profile_path = lambda: path
    return g, path


def test_a_calibration_is_saved_when_the_pole_is_not_in_question(tmp_path):
    g, path = _guider(tmp_path)

    g._persist_calibration()

    assert json.loads(path.read_text(encoding="utf-8"))["x_rate"] == 1.0


def test_a_calibration_is_not_saved_while_the_mount_is_far_off_the_pole(
        tmp_path, monkeypatch):
    monkeypatch.setattr(nativemod, "_night_now", lambda: "2026-06-15")
    seen = []
    real = bus.log
    monkeypatch.setattr(bus, "log", lambda level, message, source="hub": (
        seen.append((level, str(message))), real(level, message, source))[1])
    g, path = _guider(tmp_path)

    g.note_far_off_pole(True)
    g._persist_calibration()

    assert not path.exists()
    said = [m for lv, m in seen if lv == "warning" and "far off the pole" in m]
    assert len(said) == 1, seen
    # A clean re-centre lifts it.
    g.note_far_off_pole(False)
    g._persist_calibration()
    assert path.exists()


def test_the_latch_is_for_the_night_it_was_set_on(tmp_path, monkeypatch):
    night = {"now": "2026-06-15"}
    monkeypatch.setattr(nativemod, "_night_now", lambda: night["now"])
    g, path = _guider(tmp_path)
    g.note_far_off_pole(True)

    night["now"] = "2026-06-16"
    g._persist_calibration()

    assert path.exists()


# ------------------------------------------------------- the arm's side

class _Guider:
    def __init__(self):
        self.told = []

    def note_far_off_pole(self, far_off):
        self.told.append(far_off)


async def test_the_arm_tells_the_guider_what_the_re_centre_said(
        rig, monkeypatch):
    """A centred re-centre with the far-off flag says True; the next one that
    centred clean says False; one that did not centre, and has no flag, says
    nothing."""
    site = rig.hub.site
    t = _dark_clock(site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))
    guider = _Guider()
    monkeypatch.setattr(rig.hub, "guider", guider, raising=False)
    answer = {"r": {"centered": True, "error_arcmin": 0.2, "attempts": 3,
                    "rotation": None, "first_error_far_off": True}}

    async def goto(ra, dec, **kwargs):
        return answer["r"]

    monkeypatch.setattr(rig.hub, "goto_and_center", goto)

    await rig.tick_at(t)
    assert guider.told == [True], guider.told

    answer["r"] = {"centered": False, "error_arcmin": 9.0, "attempts": 3,
                   "rotation": None}
    rig.arm._retry_at = 0.0
    await rig.tick_at(t + 700.0)
    assert guider.told == [True], guider.told

    answer["r"] = {"centered": True, "error_arcmin": 0.2, "attempts": 1,
                   "rotation": None}
    rig.arm._retry_at = 0.0
    await rig.tick_at(t + 1400.0)
    assert guider.told == [True, False], guider.told
