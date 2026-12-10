# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A rig with no rotator is watched for the camera turning (#1387, a
follow-up to #1333), and what clears its latched stop (the owner's ruling of
2026-12-10).

Until now the watch returned "unwatched" for every solve of a rig with no
rotator, so a camera fixed to a focuser that unscrewed, or was dragged by a
cable, was reported by nothing until the frames trailed. Now the mechanical
angle is a constant there and the solved sky angle alone is judged, with the
same anchor, the same pier-side re-anchor, the same polar allowance, the same
two levels and the same latch.

There is no "Sync rotator to sky" on such a rig, so the latched stop clears on
a later solve that AGREES with the angle held before the turn (the camera put
back), or on the operator's acknowledgement.

NAMED MUTANTS (scratch edits, never committed):
 * M1, in `RotatorWatch.observe`: `mech = 0.0 if obs.no_rotator else
   _finite(obs.mechanical_deg)` becomes `mech = _finite(obs.mechanical_deg)`
   (the watch returns "not watched" when no rotator is connected).
 * M2, in `RotatorWatch.observe`: the agree-clear block's `obs.no_rotator`
   test is removed (a rotator rig's stop clears on a solve too).
 * M3, in the same block: `drift < WARN_CLEAR_DEG + allowance` becomes
   `True` (any solve clears the stop).
 * M4, in `Hub.note_sky_angle`: `no_rotator=rot is None` becomes
   `no_rotator=False`.
 * M5, in `RotatorWatch.acknowledge`: `self._latched = None` is removed.
"""
from __future__ import annotations

import calendar

import pytest

import astrodeck.hub as hub_module
from _simhub import sim_hub  # noqa: F401 (fixture import)
from _wall_clock import _WallClock
from astrodeck import rotator_watch as rw
from astrodeck import sky_angle
from astrodeck.devices.base import PierSide
from astrodeck.devices.sim import sim_camera_sky_pa_deg
from astrodeck.events import bus
from astrodeck.rotator_watch import Observation, RotatorWatch
from astrodeck.solve.base import SolveResult

RA, DEC = 339.27, 34.42          # a catalogue field, degrees
T0 = 1_000_000.0


def obs(t_min: float, pa: float, *, pier="west", dec=DEC, night="n1",
        no_rotator=True, mech=None, rot=None,
        source="saved-frame WCS") -> Observation:
    return Observation(exposed_at=T0 + t_min * 60.0, pa_deg=pa,
                       mechanical_deg=mech, pier_side=pier, rotator_id=rot,
                       source=source, ra_deg=RA, dec_deg=dec, night=night,
                       no_rotator=no_rotator)


# ------------------------------------------------------------------ the walk

def test_a_camera_that_turns_with_no_rotator_warns_then_stops():
    w = RotatorWatch()
    assert w.observe(obs(0, 40.2)).kind == "anchored"
    assert w.observe(obs(20, 39.9)).kind == "ok"
    warn = w.observe(obs(40, 38.7))
    assert warn.kind == "warn" and warn.changed
    first = w.observe(obs(60, 36.0))
    assert first.kind == "warn", first          # one wild solve is not a stop
    second = w.observe(obs(70, 35.0))
    assert second.kind == "stop" and second.changed, second
    assert second.no_rotator is True
    assert w.verdict("n1").kind == "stop"


def test_a_healthy_fixed_camera_at_high_declination_is_not_stopped():
    """The polar allowance applies unchanged: a camera that never turns, whose
    solved angle wanders by what a polar axis 0.25 deg off the pole turns the
    field by at dec +70 over an hour, never warns or stops."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0, dec=70.0))
    allowed = rw.polar_allowance_deg(obs(0, 40.0, dec=70.0),
                                     obs(60, 40.0, dec=70.0))
    assert 0.0 < allowed < rw.STOP_DRIFT_DEG
    for k in range(1, 7):
        v = w.observe(obs(k * 10, 40.0 + 0.8 * allowed, dec=70.0))
        assert v.kind == "ok", (k, v)


def test_a_flip_re_anchors_a_rig_with_no_rotator():
    """The solved angle turns half a turn at a meridian flip: the pier side
    changes, the watch re-anchors and says nothing."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0, pier="west"))
    v = w.observe(obs(30, 220.0, pier="east"))
    assert v.kind == "anchored" and v.reason == "the pier side changed", v
    assert w.observe(obs(40, 220.1, pier="east")).kind == "ok"


def test_a_rotator_connected_later_is_a_new_anchor_not_a_turn():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    v = w.observe(obs(10, 100.0, no_rotator=False, mech=10.0, rot="rot-1"))
    assert v.kind == "anchored" and v.reason == "a different rotator", v


def test_a_rotator_rig_whose_angle_was_unread_is_still_unwatched():
    """Only the ABSENCE of a rotator makes the mechanical angle a constant.
    A rotator that is there and was not read is not guessed at."""
    w = RotatorWatch()
    v = w.observe(obs(0, 40.0, no_rotator=False, mech=None, rot="rot-1"))
    assert v.kind == "unwatched"


# ------------------------------------------------------------ what clears it

def _latched(w: RotatorWatch) -> None:
    w.observe(obs(0, 40.2))
    w.observe(obs(60, 34.0))
    assert w.observe(obs(70, 33.0)).kind == "stop"


def test_a_solve_that_agrees_with_the_held_angle_clears_the_stop():
    w = RotatorWatch()
    _latched(w)
    still = w.observe(obs(80, 33.5))
    assert still.kind == "stop" and not still.cleared
    v = w.observe(obs(90, 40.3))
    assert v.cleared is True and v.kind == "anchored", v
    assert w.verdict("n1").kind == "ok"
    # and the watch is live again: a new turn warns afresh
    assert w.observe(obs(100, 40.2)).kind == "ok"
    assert w.observe(obs(110, 38.5)).kind == "warn"


def test_a_solve_that_still_disagrees_does_not_clear_the_stop():
    w = RotatorWatch()
    _latched(w)
    for k, pa in enumerate((38.0, 37.0, 36.5)):
        v = w.observe(obs(80 + 10 * k, pa))
        assert v.kind == "stop" and not v.cleared, (pa, v)
    assert w.verdict("n1").kind == "stop"


def test_a_rotator_rig_is_not_cleared_by_a_solve_only_by_sync():
    """The agree-clear is for a rig that has no Sync rotator to sky. A rig
    with a rotator keeps its latch until the sync, a reconnect or the next
    night (#1333)."""
    w = RotatorWatch()
    kw = dict(no_rotator=False, mech=61.4, rot="rot-1")
    w.observe(obs(0, 40.2, **kw))
    w.observe(obs(60, 34.0, **kw))
    assert w.observe(obs(70, 33.0, **kw)).kind == "stop"
    v = w.observe(obs(90, 40.3, **kw))
    assert v.kind == "stop" and not v.cleared
    sync = w.observe(obs(100, 40.3, source="rotator sync", **kw))
    assert sync.kind == "anchored"
    assert w.verdict("n1").kind == "ok"


def test_the_operators_acknowledgement_clears_the_stop_and_the_anchor():
    w = RotatorWatch()
    _latched(w)
    assert w.acknowledge() is True
    assert w.verdict("n1").kind == "ok"
    assert w.acknowledge() is False
    # the next solve is the angle the camera is meant to hold, whatever it is
    v = w.observe(obs(120, 33.0))
    assert v.kind == "anchored"
    assert w.observe(obs(130, 33.1)).kind == "ok"


def test_the_stop_words_name_what_a_rig_with_no_rotator_can_do():
    w = RotatorWatch()
    w.observe(obs(0, 40.2))
    w.observe(obs(60, 34.0))
    stop = w.observe(obs(70, 33.0))
    words = rw.stop_words(stop)
    assert "Sync rotator to sky" not in words
    assert "acknowledge" in words and "tracking is stopped" in words
    rot_stop = rw.stop_words(rw.Verdict(
        kind="stop", drift_deg=5.0, minutes=60.0, from_pa=40.0, to_pa=35.0,
        from_offset=1.0, to_offset=6.0))
    assert "Sync rotator to sky" in rot_stop


# ------------------------------------------------------- through a real hub

@pytest.fixture
def lines(monkeypatch):
    rows: list[tuple[str, str, str]] = []

    def log(level, message, source="", **kw):
        rows.append((level, message, source))

    monkeypatch.setattr(bus, "log", log)
    return rows


@pytest.fixture
def clock(monkeypatch):
    # 00:30 UTC: inside one observing night in UTC and in US Pacific.
    c = _WallClock(float(calendar.timegm((2026, 9, 2, 0, 30, 0))),
                   real_monotonic=True)
    monkeypatch.setattr(sky_angle, "time", c)
    monkeypatch.setattr(hub_module, "time", c)
    c.t0 = c.wall
    return c


async def _solve(hub, clock, minutes, pa):
    clock.wall = clock.t0 + minutes * 60.0
    # the status poller keeps the cached pier side fresh on a real rig
    hub._note_pier_side("west")
    rig = hub.sim_rig
    rig.rotator_pa_offset_deg = (pa - rig.rotator_mech_deg) % 360.0
    ctx = await sky_angle.exposure_context(hub, hub.require("camera"))
    res = SolveResult(success=True, ra_hours=22.62, dec_deg=DEC,
                      rotation_deg=sim_camera_sky_pa_deg(rig),
                      rotation_known=True)
    return await sky_angle.note_solved_rotation(
        hub, res, source="saved-frame WCS", context=ctx)


@pytest.fixture
async def bare(sim_hub, monkeypatch, clock, lines):
    """A hub with its rotator taken out, west of the meridian."""
    tel = sim_hub.require("telescope")

    async def pier_side():
        return PierSide("west")

    monkeypatch.setattr(tel, "pier_side", pier_side)
    sim_hub._note_pier_side("west")
    sim_hub.devices.pop("rotator")
    return sim_hub


async def test_the_real_hub_watches_a_rig_with_no_rotator(bare, lines):
    """A camera that turns 6 degrees over an hour on a rig with NO rotator:
    one warning, then ONE error line that names the rig's own way out, and a
    latched stop the engine reads."""
    for minutes, pa in [(0, 40.2), (20, 39.8), (40, 38.7), (60, 36.0),
                        (70, 34.2)]:
        await _solve(bare, sky_angle.time, minutes, pa)
    rotator = [(lv, m) for lv, m, s in lines if s == "rotator"]
    assert [lv for lv, m in rotator if lv == "warning"] == ["warning"], rotator
    errors = [m for lv, m in rotator if lv == "error"]
    assert len(errors) == 1 and "no rotator to explain it" in errors[0], errors
    assert bare.rotator_watch.verdict(bare._observing_night()).kind == "stop"


async def test_the_real_hub_clears_the_stop_on_an_agreeing_solve_and_on_ack(
        bare, lines):
    for minutes, pa in [(0, 40.2), (60, 34.0), (70, 33.0)]:
        await _solve(bare, sky_angle.time, minutes, pa)
    night = bare._observing_night()
    assert bare.rotator_watch.verdict(night).kind == "stop"
    await _solve(bare, sky_angle.time, 90, 40.3)
    assert bare.rotator_watch.verdict(night).kind == "ok"
    assert any(rw.CLEARED_WORDS == m for lv, m, s in lines if s == "rotator")
    # and the acknowledgement, from a fresh stop
    for minutes, pa in [(100, 33.0), (110, 32.0)]:
        await _solve(bare, sky_angle.time, minutes, pa)
    assert bare.rotator_watch.verdict(night).kind == "stop"
    assert bare.acknowledge_camera_turn() is True
    assert bare.rotator_watch.verdict(night).kind == "ok"
    assert bare.acknowledge_camera_turn() is False
