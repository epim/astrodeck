# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The camera-turn watch through a REAL hub, the REAL ``note_solved_rotation``
and the REAL simulated rotator (#1333, WP 14.1).

The solved angle walks with no rotator command by moving the simulator's hidden
ground truth ``rig.rotator_pa_offset_deg``: ``sim_camera_sky_pa_deg(rig)`` is
what the solver reports, while ``SimRotator.get_mechanical_position`` stays
put. Each solve is a ``SolveResult`` carrying exactly what the sim solver would
give (angle and field centre), handed to the real recorder with a real
``exposure_context``. The clock is a virtual ``time.time`` shared by
``sky_angle`` and ``hub`` so the walk's minutes cost nothing.

NGC 7331 (catalogue, RA 22.62 h, Dec +34.42) is the field; the angles are the
issue's table for 2026-11-11.
"""
from __future__ import annotations

import calendar
import re
from pathlib import Path

import pytest

import astrodeck.hub as hub_module
from _simhub import sim_hub  # noqa: F401 (fixture import)
from _wall_clock import _WallClock
from astrodeck import rotator_watch as rw
from astrodeck import sky_angle
from astrodeck.devices.base import PierSide
from astrodeck.devices.sim import sim_camera_sky_pa_deg
from astrodeck.events import bus
from astrodeck.hub import Hub
from astrodeck.solve.base import SolveResult

pytestmark = pytest.mark.asyncio

RA_H, DEC = 22.62, 34.42
MECH = 61.4

ROWS = [(57, 39.6), (83, 39.0), (103, 38.3), (119, 36.7), (124, 34.9),
        (139, 316.1), (149, 314.1)]


class Lines:
    """Everything the night log would get, as (level, message, source)."""

    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def of(self, source: str, level: str | None = None) -> list[str]:
        return [m for lv, m, s in self.rows
                if s == source and (level is None or lv == level)]


@pytest.fixture
def lines(monkeypatch):
    got = Lines()

    def log(level, message, source="", **kw):
        got.rows.append((level, message, source))

    monkeypatch.setattr(bus, "log", log)
    return got


@pytest.fixture
def clock(monkeypatch):
    # A fixed instant, 00:30 UTC: 17:30 the evening before in US Pacific. The
    # walks below stay inside one observing night (local noon to noon) in UTC
    # and in Pacific, so the night key never rolls under a test (rule 13).
    c = _WallClock(float(calendar.timegm((2026, 9, 2, 0, 30, 0))),
                   real_monotonic=True)
    monkeypatch.setattr(sky_angle, "time", c)
    monkeypatch.setattr(hub_module, "time", c)
    c.t0 = c.wall
    return c


def _west(sim_hub, monkeypatch, side="west"):
    holder = {"v": side}
    tel = sim_hub.require("telescope")

    async def pier_side():
        return PierSide(holder["v"])

    monkeypatch.setattr(tel, "pier_side", pier_side)
    sim_hub._note_pier_side(side)
    return holder


async def _solve(hub, clock, minutes, pa, *, dec=DEC, source="saved-frame WCS"):
    """One imaging solve ``minutes`` after the clock's start, with the camera
    at ``pa`` and the rotator's mechanical angle where it is."""
    clock.wall = clock.t0 + minutes * 60.0
    rig = hub.sim_rig
    rig.rotator_pa_offset_deg = (pa - rig.rotator_mech_deg) % 360.0
    ctx = await sky_angle.exposure_context(hub, hub.require("camera"))
    res = SolveResult(success=True, ra_hours=RA_H, dec_deg=dec,
                      rotation_deg=sim_camera_sky_pa_deg(rig),
                      rotation_known=True)
    return await sky_angle.note_solved_rotation(hub, res, source=source,
                                                context=ctx)


@pytest.fixture
async def rig(sim_hub, monkeypatch, clock, lines):
    _west(sim_hub, monkeypatch)
    sim_hub.sim_rig.rotator_mech_deg = MECH
    return sim_hub


# ----------------------------------------------------- the wiring is checked

async def test_the_real_hub_has_the_watch_and_the_real_recorder_reaches_it(
        rig, monkeypatch):
    """A renamed method must turn a test red, not silently stop the watch.

    MUTATION (the hook in ``sky_angle.note_solved_rotation`` deleted, or
    ``Hub.note_sky_angle`` renamed): the spy sees no call."""
    assert callable(getattr(Hub, "note_sky_angle", None))
    seen = []
    real = Hub.note_sky_angle

    def spy(self, rec, **kw):
        seen.append((dict(rec), kw))
        return real(self, rec, **kw)

    monkeypatch.setattr(Hub, "note_sky_angle", spy)
    await _solve(rig, sky_angle.time, 0, 40.2)
    assert len(seen) == 1, "the recorder never reached the hub's watch"
    rec, kw = seen[0]
    assert kw["ra_hours"] == pytest.approx(RA_H)
    assert kw["dec_deg"] == pytest.approx(DEC)
    # the centre is an argument, never part of the published record
    assert not {"ra_hours", "dec_deg", "ra_deg"} & set(rec)
    assert set(rec) == {"pa_deg", "exposed_at", "solved_at", "source",
                        "pier_side", "camera", "calibrated", "reason",
                        "mechanical_deg", "rotator_before_deg", "offset_deg"}


async def test_a_hub_stand_in_with_no_watch_is_tolerated():
    class Bare:
        devices: dict = {}

    res = SolveResult(success=True, ra_hours=1.0, dec_deg=1.0,
                      rotation_deg=10.0)
    assert await sky_angle.note_solved_rotation(Bare(), res, source="x",
                                                context=None) is None


async def test_a_watch_that_raises_is_said_and_never_reaches_the_solve(
        rig, monkeypatch, lines):
    def boom(obs):
        raise RuntimeError("boom")

    monkeypatch.setattr(rig.rotator_watch, "observe", boom)
    rec = await _solve(rig, sky_angle.time, 0, 40.2)
    assert rec is not None and rec["pa_deg"] == pytest.approx(40.2)
    said = [m for _lv, m, _s in lines.rows if "camera-turn watch" in m]
    assert len(said) == 1 and "RuntimeError" in said[0] and "boom" not in said[0]
    await _solve(rig, sky_angle.time, 5, 40.2)
    assert len([m for _lv, m, _s in lines.rows if "camera-turn watch" in m]) == 1


# -------------------------------------------------- the 2026-11-11 walk

async def test_the_walk_is_warned_at_22_18_and_stopped_at_22_59_and_not_absorbed(
        rig, lines):
    """The issue's rows through the real recorder. The rotator never moved
    (mechanical 61.4 in every row), the info line still says "rotator
    calibrated" on every one (main's behaviour, unchanged), and the watch adds
    one warning at the first row past 1.0 deg + allowance and one ERROR line
    when two solves confirm 3.0 deg + allowance.

    MUTATION M3 (``Hub.note_sky_angle`` returns at once): no warning, no error.
    MUTATION M2 (the anchor moves on every observation): neither, until the
    78.8 deg step."""
    await _solve(rig, sky_angle.time, 0, 40.2)
    rot = rig.require("rotator")
    before_offset = None
    first_warn = first_stop = None
    for minutes, pa in ROWS:
        await _solve(rig, sky_angle.time, minutes, pa)
        v = rig.rotator_watch.verdict()
        if v.kind == "warn" and first_warn is None:
            first_warn = minutes
        if v.kind == "stop" and first_stop is None:
            first_stop = minutes
    assert first_warn == 83, first_warn       # the 22:18 row
    assert first_stop == 124, first_stop      # confirmed at the 22:59 row
    warnings = lines.of("rotator", "warning")
    errors = lines.of("rotator", "error")
    assert len(warnings) == 1 and "something is turning the camera" in warnings[0]
    assert len(errors) == 1 and "Imaging is stopped for tonight" in errors[0]
    assert "PA 40.2 -> 34.9" in errors[0], errors[0]
    # main's info line is still there for every solve
    infos = [m for m in lines.of("rotator", "info") if "rotator calibrated" in m]
    assert len(infos) == 8
    # the rotator's mechanical angle never moved and the watch moved no offset
    assert rig.sim_rig.rotator_mech_deg == pytest.approx(MECH)
    assert rot.sync_offset_deg == pytest.approx(
        (MECH - 314.1) % 360.0, abs=0.01)     # main's calibration, untouched
    # the stop is latched and survives a later quiet solve
    await _solve(rig, sky_angle.time, 160, 40.2)
    assert rig.rotator_watch.verdict().kind == "stop"
    assert len(lines.of("rotator", "error")) == 1


async def test_an_ordinary_night_says_nothing(rig, lines):
    await _solve(rig, sky_angle.time, 0, 40.2)
    for i in range(1, 40):
        await _solve(rig, sky_angle.time, i * 4, 40.2 + 0.1 * (-1) ** i)
    assert rig.rotator_watch.verdict().kind == "ok"
    assert not lines.of("rotator", "warning") and not lines.of("rotator", "error")


async def test_the_lines_carry_no_site_and_the_centre_is_not_logged(rig, lines):
    await _solve(rig, sky_angle.time, 0, 40.2)
    await _solve(rig, sky_angle.time, 83, 39.0)
    watch_lines = lines.of("rotator", "warning")
    assert len(watch_lines) == 1
    text = watch_lines[0]
    assert str(RA_H) not in text and str(DEC) not in text
    assert not re.search(r"(altitude|azimuth|hour angle)", text, re.I)
    assert text.isascii()


# ---------------------------------------------------------- the events

async def test_a_commanded_rotation_re_anchors_silently_and_an_uncommanded_one_warns(
        rig, lines):
    """MUTATION M1 (the re-anchor on a mechanical change removed)."""
    await _solve(rig, sky_angle.time, 0, 40.2)
    rot = rig.require("rotator")
    rcfg = hub_module.config_store.cfg().rotator
    epoch = rig._motion_epoch
    n0 = rig._rotator_cmd_epoch
    sky_angle.time.wall += 30.0
    # a real commanded move of the rotator: +30 deg mechanical
    await rig._approach_rotator_mechanical(rot, MECH + 30.0, MECH, rcfg, epoch,
                                           direct=True)
    assert rig._rotator_cmd_epoch == n0 + 1
    assert rig._rotator_cmd_at == pytest.approx(sky_angle.time.wall)
    assert rig.sim_rig.rotator_mech_deg == pytest.approx(MECH + 30.0)
    # the camera followed 26 of the 30 degrees (play, or a loose train): a
    # move the watch must not call drift
    await _solve(rig, sky_angle.time, 5, 40.2 + 26.0)
    await _solve(rig, sky_angle.time, 8, 40.2 + 26.0 + 0.1)
    assert rig.rotator_watch.verdict().kind == "ok"
    assert not lines.of("rotator", "warning"), lines.rows
    # and a move NOBODY here asked for warns once, never stops
    rig.sim_rig.rotator_mech_deg += 15.0
    await _solve(rig, sky_angle.time, 12, 40.2 + 26.0 + 15.0)
    unc = [m for m in lines.of("rotator", "warning") if "no rotation asked" in m]
    assert len(unc) == 1
    assert rig.rotator_watch.verdict().kind == "ok"


async def test_a_meridian_flip_is_not_reported(rig, lines, monkeypatch):
    """MUTATION M5 (the pier comparison dropped)."""
    holder = _west(rig, monkeypatch, "east")
    await _solve(rig, sky_angle.time, 0, 40.2)
    holder["v"] = "west"
    rig._note_pier_side("west")
    await _solve(rig, sky_angle.time, 5, 226.2)
    await _solve(rig, sky_angle.time, 8, 226.3)
    assert rig.rotator_watch.verdict().kind == "ok"
    assert not lines.of("rotator", "warning") and not lines.of("rotator", "error")
    # and the re-anchor wrote no line of its own
    assert not [m for m in lines.of("rotator") if "flip" in m.lower()
                and "calibrated" not in m]
    assert not [m for m in lines.of("rotator") if "pier side" in m]


async def test_a_pier_side_that_cannot_be_read_is_said_once_per_night(
        rig, lines, monkeypatch):
    """R10: None at one end re-anchors the watch and the hub says so ONCE per
    observing night (info, source rotator); a real flip says nothing; a second
    night says it again.

    MUTATION (the hub's pier-unread notice removed): no line."""
    holder = _west(rig, monkeypatch, "east")
    said = lambda: [m for m in lines.of("rotator", "info")      # noqa: E731
                    if "pier side could not be read" in m]
    await _solve(rig, sky_angle.time, 0, 40.2)
    holder["v"] = "unknown"                    # the cache is stale by then
    await _solve(rig, sky_angle.time, 10, 40.2)
    assert len(said()) == 1, lines.rows
    holder["v"] = "east"
    rig._note_pier_side("east")
    await _solve(rig, sky_angle.time, 20, 40.2)    # None at one end again
    assert len(said()) == 1, "once per night"
    await _solve(rig, sky_angle.time, 30, 40.2)
    await _solve(rig, sky_angle.time, 24 * 60, 40.2)   # another night
    holder["v"] = "unknown"
    await _solve(rig, sky_angle.time, 24 * 60 + 10, 40.2)
    assert len(said()) == 2, lines.rows
    assert not lines.of("rotator", "warning")


async def test_sync_clears_a_latched_stop(rig, lines):
    """The operator's Sync to sky (a real solve through the real route) clears
    a latched stop. (What a reconnect does is the next test: this one used to
    claim it and could not tell the rebase from the rotator-id re-anchor.)"""
    await _solve(rig, sky_angle.time, 0, 40.2)
    for minutes, pa in ROWS[:5]:
        await _solve(rig, sky_angle.time, minutes, pa)
    assert rig.rotator_watch.verdict().kind == "stop"
    rig.sim_rig.rotator_pa_offset_deg = (34.9 - MECH) % 360.0
    sky_angle.time.wall = sky_angle.time.t0 + 200 * 60.0
    await rig.sync_rotator_to_sky(0.05)
    assert rig.rotator_watch.verdict().kind == "ok"


async def test_a_rig_disconnect_clears_a_latched_stop_and_the_anchor(rig, lines):
    """A rig disconnect clears a LATCHED stop with no Sync, so a night stopped
    for a turned camera can be resumed by reconnecting, and leaves no anchor:
    the next observation with the SAME rotator id, mechanical angle and pier
    side is the first (so it cannot pass through the rotator-id or the moved
    branch).

    MUTATION (``self.rotator_watch.rebase("the rig disconnected")`` in
    ``Hub._teardown`` -> ``pass``): the stop survives the disconnect."""
    await _solve(rig, sky_angle.time, 0, 40.2)
    for minutes, pa in ROWS[:5]:
        await _solve(rig, sky_angle.time, minutes, pa)
    night = rig._observing_night()
    assert rig.rotator_watch.verdict(night).kind == "stop"
    rot_id = id(rig.devices["rotator"])
    await rig.disconnect_all()                  # no Sync in between
    assert rig._observing_night() == night
    assert rig.rotator_watch.verdict(night).kind == "ok"
    v = rig.rotator_watch.observe(rw.Observation(
        exposed_at=sky_angle.time.t0 + 1e6, pa_deg=34.9, mechanical_deg=MECH,
        pier_side="west", rotator_id=rot_id, source="saved-frame WCS",
        ra_deg=RA_H * 15.0, dec_deg=DEC, night=night))
    assert v.kind == "anchored" and v.reason == "the first observation", v


async def test_one_solve_with_no_rotator_only_anchors_and_says_nothing(
        rig, lines):
    # (#1387: a rig with no rotator IS watched, from its second solve; see
    # tests/test_w20_1_no_rotator_watch.py. One solve is an anchor.)
    rig.devices.pop("rotator")
    ctx = await sky_angle.exposure_context(rig, rig.require("camera"))
    res = SolveResult(success=True, ra_hours=RA_H, dec_deg=DEC,
                      rotation_deg=40.0, rotation_known=True)
    await sky_angle.note_solved_rotation(rig, res, source="x", context=ctx)
    assert rig.rotator_watch.verdict().kind == "ok"
    assert not lines.of("rotator", "warning")


async def test_close_to_the_pole_says_so_once_per_night_and_never_stops(
        rig, lines):
    await _solve(rig, sky_angle.time, 0, 40.2, dec=89.0)
    await _solve(rig, sky_angle.time, 400, 10.0, dec=89.0)
    await _solve(rig, sky_angle.time, 560, 80.0, dec=89.0)
    said = [m for m in lines.of("rotator", "info")
            if "not watched for turning on this field" in m]
    assert len(said) == 1
    assert rig.rotator_watch.verdict().kind == "ok"
    assert not lines.of("rotator", "error")


# ----------------------------------------- every rotator move bumps the epoch

ROOT = Path(__file__).resolve().parents[1] / "astrodeck"
_MOVE = re.compile(r"(\w+)\.move_mechanical\(")
_ROT_MOVE_TO = re.compile(r"(\w*rot\w*)\.move_to\(", re.I)


async def test_every_rotator_move_the_hub_commands_bumps_the_command_epoch():
    """R7: a source scan (a text scan: a syntax-tree walk in a test is
    ratcheted). Outside ``devices/`` the only caller of a rotator's
    ``move_mechanical`` is ``hub.py``, each call is directly preceded by
    ``self._note_rotator_command()``, and nothing calls ``move_to`` on a
    rotator (``Rotator.move_to`` has no hub caller and would bypass the
    epoch). A KNOWN POSITIVE guards the scan: it must find the two hub sites.

    MUTATION (a ``self._note_rotator_command()`` line deleted, or a new
    ``rot.move_to(...)`` call anywhere): this turns red."""
    sites = 0
    offenders = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith("devices/"):
            continue
        rows = path.read_text(encoding="utf-8").splitlines()
        for n, row in enumerate(rows):
            code = row.split("#", 1)[0]
            if _ROT_MOVE_TO.search(code):
                offenders.append(f"{rel}:{n + 1} rotator move_to")
            if _MOVE.search(code):
                sites += 1
                prev = rows[n - 1].strip()
                if rel != "hub.py" or prev != "self._note_rotator_command()":
                    offenders.append(f"{rel}:{n + 1} move_mechanical")
    assert sites == 2, f"the scan lost its known positives ({sites})"
    assert not offenders, offenders
