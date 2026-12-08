# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The rotate shortcut trusts only a fresh, measured angle (#1389).

``Hub._rotation_already_set`` skips the rotate solve when the rotator reads the
target and has not moved since the newest calibration. "Not moved" compares the
rotator's OWN mechanical reading with the one at the calibration, which is the
one quantity a camera that slips in its holder does not change, so the shortcut
vouched for an angle nobody had measured since. It now also requires:

* the calibration solve to be younger than ``ROTATE_SHORTCUT_MAX_AGE_S``, the
  camera-turn watch's own stale bound (a record with no usable time, or dated
  in the future, is no evidence);
* the watch (``hub.rotator_watch``) to hold neither a warning nor a stop.

A refusal hands the hop to the rotate branch, which measures the angle with a
solve, runs the rotator preflight when this connect has not run it, and turns
the rotator only if the measurement says the camera is off.

The age cases run on the real clock with every age taken relative to
``time.time()`` and a 30 second margin from the bound. The watch cases feed the
real watch through the real recorder under a virtual clock and call the
function directly (it reads only), as ``test_w14_1_hub_watch.py`` does.
"""
from __future__ import annotations

import calendar
import re
import time
from pathlib import Path

import pytest

import _sky
import astrodeck.hub as hub_module
from _simhub import sim_hub  # noqa: F401 (fixture import)
from _wall_clock import _WallClock
from astrodeck import rotator_watch
from astrodeck import sky_angle
from astrodeck.devices.base import PierSide
from astrodeck.devices.sim import sim_camera_sky_pa_deg
from astrodeck.solve.base import SolveResult
from astrodeck.solve.simsolver import SimSolver

RA, DEC = _sky.target()

_UNIQUE = re.compile(r"^(?P<kind>.+)-[0-9a-f]{12}\.fits$")


@pytest.fixture(autouse=True)
def _mount_on_the_target(sim_hub):
    """The sim mount starts on the goto target and the rotator's coupling is
    declared known-good, as ``test_rotate_shortcut.py`` does, so nothing graded
    here depends on the rotator preflight or on how far the mount travelled."""
    sim_hub.sim_rig.ra_hours = RA
    sim_hub.sim_rig.dec_deg = DEC
    sim_hub._rotation_trusted = True


def _kind_of(fits_path) -> str:
    name = Path(fits_path).name
    m = _UNIQUE.match(name)
    return f"{m.group('kind')}.fits" if m else name


@pytest.fixture
def solves(monkeypatch):
    """The kind of file every solver call was asked to solve, in order."""
    seen: list[str] = []
    real = SimSolver.solve

    async def spy(self, fits_path, **kw):
        seen.append(_kind_of(fits_path))
        return await real(self, fits_path, **kw)

    monkeypatch.setattr(SimSolver, "solve", spy)
    return seen


def _rotate_solves(seen: list[str]) -> int:
    return seen.count("rotate.fits")


async def _calibrate(hub, *, offset_deg: float, mech_deg: float) -> dict:
    """Put the sim camera at ``mech + offset`` true PA and calibrate the
    rotator from a real solve (the ``rotator sync`` path)."""
    rig = hub.sim_rig
    rig.rotator_pa_offset_deg = offset_deg
    rig.rotator_mech_deg = mech_deg
    await hub.sync_rotator_to_sky()
    rec = hub.last_sky_angle
    assert rec is not None and rec["calibrated"] is True, rec
    return rec


def _aged(hub, rec: dict, age_s: float) -> None:
    """The newest record, as if its exposure was ``age_s`` seconds ago."""
    hub.last_sky_angle = dict(rec, exposed_at=time.time() - age_s)


# --- the age of the evidence ------------------------------------------------


async def test_a_record_older_than_the_bound_is_not_trusted(sim_hub, solves):
    """The camera is truly at the angle, so the refusal costs exactly one
    rotate solve, and nothing is rotated.

    Before the change: 0 rotate solves and ``shortcut`` True."""
    rec = await _calibrate(sim_hub, offset_deg=20.0, mech_deg=10.0)
    _aged(sim_hub, rec, hub_module.ROTATE_SHORTCUT_MAX_AGE_S + 30.0)
    solves.clear()
    rot = sim_hub.devices.get("rotator")
    moves_before = len(rot.moves)

    result = await sim_hub.goto_and_center(RA, DEC, rotation_deg=30.5)

    assert _rotate_solves(solves) == 1, solves
    assert "shortcut" not in result["rotation"], result["rotation"]
    assert len(rot.moves) == moves_before, rot.moves


async def test_a_fresh_record_is_trusted(sim_hub, solves):
    """Control: a 30 second old calibration keeps the saving."""
    rec = await _calibrate(sim_hub, offset_deg=20.0, mech_deg=10.0)
    _aged(sim_hub, rec, 30.0)
    solves.clear()

    result = await sim_hub.goto_and_center(RA, DEC, rotation_deg=30.5)

    assert _rotate_solves(solves) == 0, solves
    assert result["rotation"]["shortcut"] is True, result["rotation"]


async def test_the_bound_is_the_watchs_stale_bound(sim_hub):
    """The bound is derived from the watch, not copied; a record 30 s inside
    it is trusted and one 30 s outside is not."""
    assert (hub_module.ROTATE_SHORTCUT_MAX_AGE_S
            == rotator_watch.STALE_OBSERVATION_S == 900.0)
    rec = await _calibrate(sim_hub, offset_deg=20.0, mech_deg=10.0)
    rot = sim_hub.devices.get("rotator")

    _aged(sim_hub, rec, hub_module.ROTATE_SHORTCUT_MAX_AGE_S - 30.0)
    inside = await sim_hub._rotation_already_set(rot, 30.5)
    _aged(sim_hub, rec, hub_module.ROTATE_SHORTCUT_MAX_AGE_S + 30.0)
    outside = await sim_hub._rotation_already_set(rot, 30.5)

    assert inside is not None and inside["shortcut"] is True, inside
    assert outside is None


_NO_TIME = "the remembered angle has no usable time"
_FUTURE = "the last solve is not dated before now"


@pytest.mark.parametrize("variant, said", [
    ("missing", _NO_TIME), ("none", _NO_TIME), ("string", _NO_TIME),
    ("nan", _NO_TIME), ("bool", _NO_TIME), ("future", _FUTURE)],
    ids=["missing", "none", "string", "nan", "bool", "future"])
async def test_a_record_with_no_exposed_at_or_a_nan_one_or_a_future_one_is_not_trusted(
        sim_hub, solves, bus_lines, variant, said):
    """A record with no usable time, or a time ahead of now, is no evidence of
    anything: the rotate loop measures (one solve, the camera being at the
    angle), no rotator move is made, and the refusal says why in the night
    log (once, in words, with nothing from the record in it)."""
    rec = await _calibrate(sim_hub, offset_deg=20.0, mech_deg=10.0)
    held = dict(rec)
    if variant == "missing":
        del held["exposed_at"]
    else:
        held["exposed_at"] = {"none": None, "string": "123.0",
                              "nan": float("nan"), "bool": True,
                              "future": time.time() + 600.0}[variant]
    sim_hub.last_sky_angle = held
    solves.clear()
    bus_lines.clear()
    rot = sim_hub.devices.get("rotator")
    moves_before = len(rot.moves)

    result = await sim_hub.goto_and_center(RA, DEC, rotation_deg=30.5)

    assert _rotate_solves(solves) == 1, (variant, solves)
    assert "shortcut" not in result["rotation"], result["rotation"]
    assert len(rot.moves) == moves_before, rot.moves
    refusals = [(lv, m) for lv, m, src in bus_lines
                if src == "rotator" and "shortcut is not taken" in m]
    assert len(refusals) == 1, bus_lines
    level, text = refusals[0]
    assert level == "info" and said in text, refusals
    assert "30.5" not in text and "PA" not in text, refusals


async def test_the_refusal_says_why_once(sim_hub, bus_lines):
    """The stale-record refusal: one info line from the rotator source, with
    the age in seconds and no angles or coordinates."""
    rec = await _calibrate(sim_hub, offset_deg=20.0, mech_deg=10.0)
    _aged(sim_hub, rec, hub_module.ROTATE_SHORTCUT_MAX_AGE_S + 30.0)
    bus_lines.clear()
    rot = sim_hub.devices.get("rotator")

    assert await sim_hub._rotation_already_set(rot, 30.5) is None

    said = [(lv, m) for lv, m, src in bus_lines
            if src == "rotator" and "shortcut is not taken" in m]
    assert len(said) == 1, bus_lines
    level, text = said[0]
    assert level == "info", said
    assert "the last solve is 930 s old, limit 900 s" in text, text
    assert "30.5" not in text and "PA" not in text, text


async def test_a_refusal_on_an_unprepared_connect_reaches_the_rotator_preflight(
        sim_hub, solves, monkeypatch):
    """The cost a refusal can have: on a connect that has not yet run the
    rotator preflight, the rotate branch the hop is handed to runs it
    (``ensure_rotator_ready``: sign calibration and follow test), which the
    shortcut would have spared. A stand-in answers as a ready rotator, so the
    spy costs no simulated move. The control: with a fresh record the
    shortcut is taken, the preflight is not called and nothing is measured."""
    rec = await _calibrate(sim_hub, offset_deg=20.0, mech_deg=10.0)
    sim_hub._rotator_sky_sign = None
    sim_hub._rotation_trusted = None
    called = []

    async def ready(**kw):
        called.append(kw)
        sim_hub._rotator_sky_sign = 1
        sim_hub._rotation_trusted = True
        return {"sign": 1, "trusted": True, "ran": []}

    monkeypatch.setattr(sim_hub, "ensure_rotator_ready", ready)

    _aged(sim_hub, rec, 30.0)
    solves.clear()
    fresh = await sim_hub.goto_and_center(RA, DEC, rotation_deg=30.5)
    assert fresh["rotation"]["shortcut"] is True, fresh["rotation"]
    assert called == [] and _rotate_solves(solves) == 0, (called, solves)
    assert sim_hub._rotator_sky_sign is None
    assert sim_hub._rotation_trusted is None

    _aged(sim_hub, rec, hub_module.ROTATE_SHORTCUT_MAX_AGE_S + 30.0)
    solves.clear()
    stale = await sim_hub.goto_and_center(RA, DEC, rotation_deg=30.5)
    assert len(called) == 1, called
    assert "shortcut" not in stale["rotation"], stale["rotation"]
    assert _rotate_solves(solves) == 1, solves


# --- the camera-turn watch --------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    # 00:30 UTC: one observing night in UTC and in US Pacific (rule 13).
    c = _WallClock(float(calendar.timegm((2026, 9, 2, 0, 30, 0))),
                   real_monotonic=True)
    monkeypatch.setattr(sky_angle, "time", c)
    monkeypatch.setattr(hub_module, "time", c)
    c.t0 = c.wall
    return c


def _west(hub, monkeypatch):
    """The pier side reads the same at every observation, so the watch does
    not re-anchor on a pier change."""
    tel = hub.require("telescope")

    async def pier_side():
        return PierSide("west")

    monkeypatch.setattr(tel, "pier_side", pier_side)
    hub._note_pier_side("west")


async def _observe(hub, clock, minutes, deg, *, source="saved-frame WCS"):
    """One solve ``minutes`` after the clock's start with the camera turned
    ``deg`` further in its holder; the rotator's mechanical angle does not
    change. Fed through the real recorder, so the watch gets what the hub
    builds."""
    clock.wall = clock.t0 + minutes * 60.0
    rig = hub.sim_rig
    rig.rotator_pa_offset_deg = (rig.rotator_pa_offset_deg + deg) % 360.0
    ctx = await sky_angle.exposure_context(hub, hub.require("camera"))
    res = SolveResult(success=True, ra_hours=rig.ra_hours, dec_deg=rig.dec_deg,
                      rotation_deg=sim_camera_sky_pa_deg(rig),
                      rotation_known=True)
    return await sky_angle.note_solved_rotation(hub, res, source=source,
                                                context=ctx)


@pytest.fixture
async def watched(sim_hub, monkeypatch, clock):
    """A hub whose watch is anchored by a calibrating observation, and the
    rotator object the shortcut reads."""
    _west(sim_hub, monkeypatch)
    sim_hub.sim_rig.rotator_mech_deg = 10.0
    sim_hub.sim_rig.rotator_pa_offset_deg = 20.0
    await _observe(sim_hub, clock, 0.0, 0.0, source="rotator sync")
    return sim_hub, sim_hub.devices.get("rotator")


def _kind(hub) -> str:
    return hub.rotator_watch.verdict(hub._observing_night()).kind


async def test_a_held_warning_refuses_the_shortcut(watched, clock):
    """A 2 degree turn of the camera in its holder, one solve a minute after
    the anchor, is a standing warning. The solve re-syncs the rotator to the
    drifted angle, so the three old conditions hold and only the watch can
    refuse."""
    hub, rot = watched
    await _observe(hub, clock, 1.0, 2.0)
    assert _kind(hub) == "warn"

    assert await hub._rotation_already_set(
        rot, hub.last_sky_angle["pa_deg"]) is None


async def test_a_latched_stop_refuses_the_shortcut(watched, clock):
    """Two consecutive solves at a 4.5 degree turn latch a stop."""
    hub, rot = watched
    await _observe(hub, clock, 1.0, 4.5)
    await _observe(hub, clock, 2.0, 0.0)
    assert _kind(hub) == "stop"

    assert await hub._rotation_already_set(
        rot, hub.last_sky_angle["pa_deg"]) is None


async def test_a_watch_with_no_verdict_trouble_does_not_refuse(watched, clock):
    """Control: a 0.1 degree turn is well under the warn bound and the
    shortcut is kept."""
    hub, rot = watched
    await _observe(hub, clock, 1.0, 0.1)
    assert _kind(hub) == "ok"

    got = await hub._rotation_already_set(rot, hub.last_sky_angle["pa_deg"])

    assert got is not None and got["shortcut"] is True, got
