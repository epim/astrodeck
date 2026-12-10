# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 18 package 18.1: the polar alignment's refusal, its coarse answer, and
its live update (#1449, #1456, #1457).

2026-12-07 on the rig (0.3.49): five three-point attempts with the axis about
seven degrees out gave no number, the refusal told the operator three guessed
causes and a verdict on the mount, and the live update failed 60 times in 29
minutes while the operator turned the bolts, leaving a stale number on screen.

What is pinned here, and why each is a separate behaviour:

  * the panel text of the circle-check refusal says what happened and what to
    do, carries its figures in the LOG line, names a cause only where the
    server read the evidence (a run, the guider, a camera refusal inside this
    arc, a declination move the driver commanded), and says so when it is the
    second refusal in a row (#1457);
  * the rigid-mount fit (``polar/rigid.py``) turns the mount's own positions
    into a coarse, honest answer, with the same sense as the engine's, and the
    refusal carries it (#1449);
  * every live update is logged, a failed one is explained against the
    session's own frames, kept for inspection, retried without the mount's
    position hint, and the stale number says how old it is (#1456).
"""
from __future__ import annotations

import asyncio
import math
import time

import numpy as np
import pytest

from _deadline import wait_until
from _simhub import sim_hub  # noqa: F401 (fixture import)

from astrodeck import events
from astrodeck.catalog.coords import lst_hours
from astrodeck.devices.base import DeviceError
from astrodeck.polar import native as nat
from astrodeck.polar import rigid
from astrodeck.polar.session import PolarAlignSession

# An invented northern site, not anybody's rig.
_LAT = 45.0
_LON = -116.0
_DEC = 40.0
_REAL_ENGINE = nat._native


def _ra_at_hour_angle(ha_hours: float) -> float:
    return (lst_hours(_LON) - ha_hours) % 24.0


# --------------------------------------------------------------------- doubles

class _Frame:
    def __init__(self, timestamp: float):
        self.timestamp = timestamp


class _Solve:
    success = True
    message = "solved"
    pixel_scale_arcsec = 1.55

    def __init__(self, ra_hours, dec_deg, rotation_deg=0.0):
        self.ra_hours = ra_hours
        self.dec_deg = dec_deg
        self.rotation_deg = rotation_deg


class _Cam:
    name = "cam"


class _Tel:
    def __init__(self, hub, ra_hours, dec_deg):
        self._hub = hub
        self.ra = ra_hours
        self.dec = dec_deg
        self.tracking = True
        #: degrees the mount ends up away from the commanded declination
        self.dec_drift_per_slew = 0.0

    async def get_position(self):
        return self.ra, self.dec

    async def get_tracking(self):
        return self.tracking

    async def set_tracking(self, on):
        self.tracking = bool(on)

    async def slew(self, ra_hours, dec_deg):
        self.ra = ra_hours % 24.0
        self.dec = dec_deg + self.dec_drift_per_slew


class _Engine:
    """A sequence engine as the refusal reads it: ``running`` and ``state``."""

    def __init__(self, running=True, target="NGC 7331"):
        self.running = running
        self.state = {"target": target}


class _Hub:
    mode = "sim"

    def __init__(self, ra_hours, dec_deg):
        self._motion_epoch = 0
        self.site = {"latitude": _LAT, "longitude": _LON, "elevation_m": 0.0,
                     "is_default": False}
        self.tel = _Tel(self, ra_hours, dec_deg)
        self.engine = None
        self.lanes: list[str] = []

    def require(self, role):
        return self.tel if role == "telescope" else _Cam()

    async def yield_camera_for(self, what):
        return True

    def busy_lanes(self):
        return list(self.lanes)

    def _check_solar(self, ra_hours, dec_deg):
        return None

    def effective_optics(self):
        return {"fov_h_deg": 1.2, "image_scale_arcsec_px": 1.55}


class _Session(PolarAlignSession):
    def __init__(self, hub):
        super().__init__(hub)
        self.published: list[dict] = []

    def _publish(self, **kw):
        self.published.append(dict(kw))
        super()._publish(**kw)


_INITIAL_ERR = {"az_arcmin": 1.44, "alt_arcmin": 1.92, "total_arcmin": 2.4,
                "az_direction": "left_west", "alt_direction": "up",
                "flags": [], "position_angle_spread_deg": 0.0}
_CLEAN_ERR = {"az_arcmin": 0.24, "alt_arcmin": 0.32, "total_arcmin": 0.4,
              "az_direction": "left_west", "alt_direction": "up",
              "flags": [], "position_angle_spread_deg": 0.0}


class _FakeEngine:
    def __init__(self):
        self.from_three_calls = 0

    def tppa_from_three(self, solves, site, opts):
        self.from_three_calls += 1
        return {"model": {"fake": True}, "error": dict(_INITIAL_ERR)}

    def tppa_update(self, model, solve):
        return dict(_CLEAN_ERR)


class _Rig:
    """One stubbed native run. ``capture`` stands in for the camera and the
    solver and reports where the mount actually is."""

    def __init__(self, hub):
        self.hub = hub
        self.session = _Session(hub)
        self.n = 0
        self.t0 = time.time()
        self.solved_dec_by_point: dict[int, float] = {}
        #: raise this DeviceError on the capture with this 1-based ordinal
        self.raise_on: dict[int, str] = {}
        self.blind_seen: list[bool] = []

    async def capture(self, hub, solver, session=None):
        self.n += 1
        n = self.n
        self.blind_seen.append(bool(getattr(session, "_blind_next_solve", False)))
        if n in self.raise_on:
            raise DeviceError(self.raise_on[n])
        ra, dec = await hub.tel.get_position()
        dec = self.solved_dec_by_point.get(n, dec)
        return (_Frame(self.t0 + 10.0 * n), _Solve(ra, dec),
                (1.55, 1024.0, 768.0))

    async def run(self):
        await nat.run_native(self.session, self.hub)


@pytest.fixture
def make_rig(monkeypatch):
    monkeypatch.setattr(nat, "NATIVE_AVAILABLE", True)
    monkeypatch.setattr(nat, "_ADJUST_INTERVAL_S", 0.0)
    monkeypatch.setattr(nat, "_SETTLE_AFTER_SLEW_S", 0.0)
    monkeypatch.setattr(nat, "_SOLVE_RETRY_S", 0.0)
    import astrodeck.providers as _pv
    monkeypatch.setattr(_pv, "pick_solver", lambda hub: object())

    def _make(start_ha=-2.0, dec=_DEC):
        hub = _Hub(_ra_at_hour_angle(start_ha), dec)
        rig = _Rig(hub)
        monkeypatch.setattr(nat, "_capture_and_solve", rig.capture)
        monkeypatch.setattr(nat, "_native", _FakeEngine())
        return rig

    return _make


async def _run_collecting_log(rig) -> list[str]:
    sub = events.bus.subscribe()
    try:
        await rig.run()
        out = []
        while not sub.empty():
            e = sub.get_nowait()
            if e.type == "log":
                out.append(e.data.get("message", ""))
    finally:
        events.bus.unsubscribe(sub)
    return out


# ------------------------------------------------- the circle check's panel text
#
# A bend of 150' in the third declination step, the same shape the owner saw.

def _bent_solves(decs=(_DEC, _DEC, _DEC + 2.5)):
    return [{"ra_hours": 4.0 + 0.8 * i, "dec_deg": d,
             "timestamp_unix_s": 1_800_000_000.0 + 45.0 * i}
            for i, d in enumerate(decs)]


def _refusal(evidence=None, *, session=None, hub=None, decs=None) -> str:
    solves = _bent_solves(*( (decs,) if decs else () ))
    with pytest.raises(DeviceError) as ei:
        nat._refuse_if_the_axis_moved(solves, evidence, session=session,
                                      hub=hub)
    return str(ei.value)


def test_the_default_text_leads_with_what_happened_carries_no_figure_and_ends_with_an_instruction():
    msg = _refusal()
    first = msg.split(".")[0]
    assert not any(ch.isdigit() for ch in first), (
        f"the first sentence carries a figure: {first!r}")
    assert msg.startswith("Measurement thrown out: the telescope moved"), msg
    assert msg.rstrip().endswith("it says 'adjust the mount'."), msg
    # the old geometry, the guessed causes and the verdict on the mount are gone
    for gone in ("wreck", "confident number", "cable", "tripod leg",
                 "not holding declination across gotos", "no fixed axis"):
        assert gone not in msg, (gone, msg)


def test_the_figures_moved_to_the_log_line():
    sub = events.bus.subscribe()
    try:
        _refusal()
        lines = []
        while not sub.empty():
            e = sub.get_nowait()
            if e.type == "log":
                lines.append(e.data.get("message", ""))
    finally:
        events.bus.unsubscribe(sub)
    one = [m for m in lines if "do not lie on one circle" in m]
    assert len(one) == 1, lines
    assert "+0.0'" in one[0] and "+150.0'" in one[0] and "150'" in one[0], one[0]


def test_a_live_run_is_named_first():
    hub = _Hub(1.0, 40.0)
    hub.engine = _Engine(running=True, target="NGC 7331")
    msg = _refusal(hub=hub)
    assert msg.startswith("Measurement thrown out: a run is using the mount "
                          "and the camera (NGC 7331)."), msg
    assert "Stop the run, then start the alignment again." in msg, msg
    assert "Press Start Alignment" not in msg, msg


def test_an_idle_engine_is_not_blamed():
    hub = _Hub(1.0, 40.0)
    hub.engine = _Engine(running=False)
    assert "a run is using" not in _refusal(hub=hub)


def test_a_guiding_guider_is_named():
    hub = _Hub(1.0, 40.0)
    hub.lanes = ["guide"]
    msg = _refusal(hub=hub)
    assert "the guider is guiding" in msg and "Stop guiding" in msg, msg


def test_a_camera_refusal_inside_the_arc_is_named():
    ev = nat._ArcEvidence()
    ev.note_failure(DeviceError(
        "camera is busy (capture light); polar solve refused"))
    ev.note_failure(DeviceError(
        "camera is busy (capture light); polar solve refused"))
    msg = _refusal(ev)
    assert "something else was using the camera (capture light)" in msg, msg
    assert msg.count("capture light") == 1, msg
    assert "Stop that exposure" in msg, msg


def test_a_declination_move_the_driver_commanded_says_it_is_ours():
    ev = nat._ArcEvidence()
    ev.note_point({"ra_hours": 4.0, "dec_deg": 40.0, "timestamp_unix_s": 1.0},
                  (4.0, 40.0), 40.0, 0)
    ev.note_point({"ra_hours": 4.8, "dec_deg": 41.0, "timestamp_unix_s": 2.0},
                  (4.8, 41.0), 40.0, 1)   # believed 1 degree off the pinned Dec
    msg = _refusal(ev)
    assert "the goto moved the declination axis by itself" in msg, msg
    assert "Starting again will not change that" in msg, msg
    assert "Press Start Alignment" not in msg, msg


def test_a_goto_that_commanded_no_declination_move_is_not_blamed():
    ev = nat._ArcEvidence()
    ev.note_point({"ra_hours": 4.0, "dec_deg": 40.0, "timestamp_unix_s": 1.0},
                  (4.0, 40.0), 40.0, 0)
    ev.note_point({"ra_hours": 4.8, "dec_deg": 40.0, "timestamp_unix_s": 2.0},
                  (4.8, 40.0), 40.0, 1)
    assert "by itself" not in _refusal(ev)


def test_the_second_refusal_in_a_row_says_it_repeated():
    session = _Session(_Hub(1.0, 40.0))
    first = _refusal(session=session)
    second = _refusal(session=session)
    assert "thrown out last time too" not in first, first
    assert "The same measurement was thrown out last time too." in second, second
    # a measurement that passes the circle check starts the count again
    nat._note_axis_moved_refusals(session, 0)
    assert "last time too" not in _refusal(session=session)


# ------------------------------------------------------------- the rigid fit

def _rigid_points(east, high, *, noise_arcsec=0.0, bad=None, seed=1,
                  lat=_LAT, lon=_LON, dec=_DEC):
    """Three measuring points of a rigid mount tilted ``east`` degrees toward
    the east and ``high`` degrees upward, from the fit's own forward model, so
    that what is graded is the inverse. The sense is graded against the
    ENGINE below, which is independent of it."""
    rng = np.random.default_rng(seed)
    t0 = 1_800_000_000.0
    ra_m0 = (lst_hours(lon, t0) + 2.0) % 24.0
    p = np.array([math.radians(east), math.radians(high),
                  math.radians(0.3), math.radians(0.2)])
    pts = []
    for i in range(3):
        t = t0 + 45.0 * i
        lst = lst_hours(lon, t)
        ra_m = (ra_m0 + 0.8 * i) % 24.0
        g = rigid._predict(p, [(ra_m, dec, lst)])
        ha = math.atan2(g[1], g[0])
        dec_s = math.degrees(math.asin(g[2]))
        ra_s = (lst - math.degrees(ha) / 15.0) % 24.0
        if noise_arcsec:
            ra_s += rng.normal(0, noise_arcsec) / 3600.0 / 15.0
            dec_s += rng.normal(0, noise_arcsec) / 3600.0
        if bad is not None and bad[0] == i:
            dec_s += bad[1]
        pts.append({"solved_ra_hours": ra_s, "solved_dec_deg": dec_s,
                    "mount_ra_hours": ra_m, "mount_dec_deg": dec,
                    "timestamp_unix_s": t})
    return pts


@pytest.mark.parametrize("east,high", [(6.5, -0.6), (-3.0, 1.5), (7.0, 0.0)])
def test_the_rigid_fit_recovers_the_tilt_of_a_clean_arc(east, high):
    fit = rigid.fit_rigid_mount(_rigid_points(east, high), _LAT, _LON)
    assert fit is not None
    if abs(east) >= 0.5:
        assert fit.east_deg == pytest.approx(east, abs=0.01)
    if abs(high) >= 0.5:
        assert fit.high_deg == pytest.approx(high, abs=0.01)
    assert fit.residual_arcmin < 0.01


def test_one_displaced_point_still_gives_the_side_and_the_order():
    """The 2026-12-07 shape: a refused arc (one point about 50' off the others)
    still carried the side and the order of the error."""
    for east in (7.0, -5.0):
        fit = rigid.fit_rigid_mount(
            _rigid_points(east, 0.0, noise_arcsec=0.4, bad=(0, 50.0 / 60.0)),
            _LAT, _LON)
        assert fit is not None and fit.east_deg is not None, fit
        assert math.copysign(1.0, fit.east_deg) == math.copysign(1.0, east)
        assert abs(fit.east_deg - east) < 2.5, (east, fit)
        # a displaced point shows in the misfit, and the fit says so
        assert fit.residual_arcmin > 3.0, fit


def test_a_southern_site_or_too_few_points_say_nothing():
    pts = _rigid_points(6.5, -0.6)
    assert rigid.fit_rigid_mount(pts, -30.0, _LON) is None
    assert rigid.fit_rigid_mount(pts[:2], _LAT, _LON) is None
    broken = [dict(p) for p in pts]
    broken[1].pop("mount_dec_deg")
    assert rigid.fit_rigid_mount(broken, _LAT, _LON) is None


@pytest.mark.native
@pytest.mark.parametrize("east,high", [(6.5, -0.6), (-3.0, 1.5), (7.0, 0.0),
                                        (0.0, -4.0)])
def test_the_fit_and_the_engine_agree_on_which_way_to_turn(east, high):
    """The engine fits the same clean arc by a different method and says which
    way to turn each knob; the coarse fit must say the same."""
    if _REAL_ENGINE is None:
        pytest.skip("native engine not installed")
    pts = _rigid_points(east, high)
    solves = [{"ra_hours": p["solved_ra_hours"], "dec_deg": p["solved_dec_deg"],
               "timestamp_unix_s": p["timestamp_unix_s"],
               "position_angle_deg": 0.0} for p in pts]
    out = _REAL_ENGINE.tppa_from_three(
        solves, {"latitude_deg": _LAT, "longitude_deg": _LON,
                 "elevation_m": 0.0},
        {"arcsec_per_pixel": 1.55, "image_width_px": 1024.0,
         "image_height_px": 768.0, "pressure_hpa": 0.0})
    err = out["error"]
    fit = rigid.fit_rigid_mount(pts, _LAT, _LON)
    assert fit is not None
    if fit.east_deg is not None:
        assert (fit.east_deg > 0) == (err["az_direction"] == "left_west"), (
            east, err["az_direction"])
    if fit.high_deg is not None:
        assert (fit.high_deg > 0) == (err["alt_direction"] == "down"), (
            high, err["alt_direction"])


def test_the_refusal_carries_the_coarse_answer_in_words():
    hub = _Hub(1.0, 40.0)
    pts = _rigid_points(7.0, 0.0, noise_arcsec=0.4, bad=(0, 50.0 / 60.0))
    ev = nat._ArcEvidence()
    ev.points = pts
    msg = _refusal(ev, hub=hub)
    assert "degrees east of the pole, so the mount needs to turn west in " \
           "azimuth" in msg, msg
    assert "This is a coarse figure" in msg, msg
    assert msg.rstrip().endswith("it says 'adjust the mount'."), msg


def test_a_coarse_answer_never_pairs_the_tools_azimuth_with_an_on_sky_total():
    """The refusal prints on-sky words and one misfit; it holds no azimuth of
    the tool and no total, so it cannot be set beside one."""
    hub = _Hub(1.0, 40.0)
    ev = nat._ArcEvidence()
    ev.points = _rigid_points(7.0, 0.0, noise_arcsec=0.4, bad=(0, 50.0 / 60.0))
    msg = _refusal(ev, hub=hub)
    for word in ("total", "az ", "alt ", "azimuth error", "latitude"):
        assert word not in msg, (word, msg)
    sentence = nat._coarse_axis_words(rigid.fit_rigid_mount(ev.points, _LAT, _LON))
    assert "total" not in sentence and "hypot" not in sentence


# --------------------------------------------- the refusal inside the drive loop

async def test_a_camera_refusal_during_the_arc_reaches_the_panel_text(make_rig):
    rig = make_rig()
    # point 2's first two tries meet someone else's exposure. The capture
    # ordinals count every try, so point 2 is solved at ordinal 4 and point 3
    # at ordinal 5.
    rig.solved_dec_by_point = {1: _DEC, 4: _DEC, 5: _DEC + 2.5}
    rig.raise_on = {2: "camera is busy (capture light); polar solve refused",
                    3: "camera is busy (capture light); polar solve refused"}
    await rig.run()
    msg = rig.session.state["message"]
    assert rig.session.state["state"] == "error", rig.session.state
    assert "something else was using the camera (capture light)" in msg, msg


async def test_a_goto_arc_that_moved_declination_says_so_in_the_drive_loop(
        make_rig):
    rig = make_rig()
    rig.hub.tel.dec_drift_per_slew = 1.0
    # solved declination follows the mount, so the bend is the drift
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error", st
    assert "the goto moved the declination axis by itself" in st["message"], st


# ------------------------------------------------------ #1456: the live update

async def test_every_live_update_is_logged_the_successes_too(make_rig):
    rig = make_rig()
    log = await _run_collecting_log(rig)
    shown = [m for m in log if "native TPPA live update: showing total" in m]
    assert len(shown) == 1, log
    assert "0.4'" in shown[0], shown[0]
    # the per-axis figures stay out of the line
    assert " az " not in shown[0] and "alt 0." not in shown[0], shown[0]


async def test_a_failed_update_is_followed_by_a_blind_solve_that_clears(make_rig):
    rig = make_rig()
    rig.raise_on = {4: "polar plate solve failed: no solution"}
    log = await _run_collecting_log(rig)
    # captures 1-3 are the points, 4 fails, 5 is the retry, solved blind
    assert rig.blind_seen == [False, False, False, False, True], rig.blind_seen
    assert getattr(rig.session, "_blind_next_solve", None) is False
    shown = [m for m in log if "showing total" in m]
    assert len(shown) == 1 and "after 1 failed" in shown[0], shown


def test_a_steady_live_update_is_logged_at_most_once_every_30_seconds(
        monkeypatch):
    """One update a second for a minute, the same knob words: two lines (the
    first, and the one 30 s on), not sixty, so the 200-entry log ring is not
    flushed by an adjust phase."""
    clock = {"t": 1000.0}
    monkeypatch.setattr(nat.time, "monotonic", lambda: clock["t"])
    session = _RecordingSession()
    err = {"az_direction": "left_west", "alt_direction": "up"}
    due = []
    for _ in range(61):
        due.append(nat._live_update_is_due_in_the_log(session, err, 0))
        clock["t"] += 1.0
    assert sum(due) == 3, due       # at 0 s, 30 s and 60 s
    assert due[0] and due[30] and due[60] and not due[1] and not due[29]


def test_a_changed_knob_word_or_a_recovery_is_always_logged(monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(nat.time, "monotonic", lambda: clock["t"])
    session = _RecordingSession()
    up = {"az_direction": "left_west", "alt_direction": "up"}
    down = {"az_direction": "left_west", "alt_direction": "down"}
    assert nat._live_update_is_due_in_the_log(session, up, 0)
    clock["t"] += 1.0
    assert not nat._live_update_is_due_in_the_log(session, up, 0)
    clock["t"] += 1.0
    assert nat._live_update_is_due_in_the_log(session, down, 0), "words changed"
    clock["t"] += 1.0
    assert nat._live_update_is_due_in_the_log(session, down, 2), "after a failure"


async def _capture_with(sim_hub, monkeypatch, solver, session):
    return await nat._capture_and_solve(sim_hub, solver, session)


class _SpySolver:
    name = "spy"

    def __init__(self, success=True):
        self.calls: list[dict] = []
        self.success = success

    async def solve(self, path, *, ra_hint=None, dec_hint=None,
                    fov_deg_hint=None, downsample=0):
        from astrodeck.solve.base import SolveResult
        self.calls.append({"ra_hint": ra_hint, "dec_hint": dec_hint})
        if not self.success:
            return SolveResult(success=False, message="no solution")
        return SolveResult(success=True, ra_hours=1.0, dec_deg=2.0,
                           rotation_deg=3.0, pixel_scale_arcsec=1.5)


async def test_a_blind_solve_leaves_out_the_position_hint(sim_hub):
    session = _Session(sim_hub)
    spy = _SpySolver()
    await nat._capture_and_solve(sim_hub, spy, session)
    assert spy.calls[-1]["ra_hint"] is not None, "control: hinted by default"
    session._blind_next_solve = True
    await nat._capture_and_solve(sim_hub, spy, session)
    assert spy.calls[-1] == {"ra_hint": None, "dec_hint": None}, spy.calls


def _sparse_frame_of(frame, level):
    """The same frame with the stars taken out: flat sky at ``level``."""
    frame.data = np.full(frame.data.shape, level, dtype=frame.data.dtype)
    return frame


async def test_a_failed_frame_far_dimmer_than_the_sessions_own_is_said_so(
        sim_hub, monkeypatch):
    session = _Session(sim_hub)
    good = _SpySolver()
    await nat._capture_and_solve(sim_hub, good, session)
    ref = getattr(session, "_polar_light_ref", None)
    assert ref is not None, "a solved frame left no reference"
    # make the reference a rich field, as the rig's was (32048 pixels)
    session._polar_light_ref = (ref[0], ref[1], 32048)

    cam = sim_hub.require("camera")
    real_expose = cam.expose

    async def dim(*a, **k):
        return _sparse_frame_of(await real_expose(*a, **k), 20)

    monkeypatch.setattr(cam, "expose", dim)
    with pytest.raises(DeviceError) as ei:
        await nat._capture_and_solve(sim_hub, _SpySolver(success=False), session)
    text = str(ei.value)
    assert "Something is in front of the telescope, or the mount is being " \
           "moved" in text, text
    assert text.startswith("polar plate solve failed: this frame shows about "), text


async def test_a_failed_frame_as_rich_as_the_sessions_keeps_the_solvers_words(
        sim_hub):
    session = _Session(sim_hub)
    await nat._capture_and_solve(sim_hub, _SpySolver(), session)
    ref = session._polar_light_ref
    # a reference this frame cannot be far below: its own star count
    session._polar_light_ref = (ref[0], ref[1], max(ref[2], 1))
    with pytest.raises(DeviceError) as ei:
        await nat._capture_and_solve(sim_hub, _SpySolver(success=False), session)
    assert "Something is in front of the telescope" not in str(ei.value)


async def test_a_comparison_needs_the_same_settings(sim_hub):
    session = _Session(sim_hub)
    await nat._capture_and_solve(sim_hub, _SpySolver(), session)
    key, med, _stars = session._polar_light_ref
    session._polar_light_ref = (("another", "key"), med, 32048)
    frame = type("F", (), {"data": np.zeros((50, 50), dtype=np.uint16)})()
    got = await nat._much_less_light_than_before(session, frame, key)
    assert got is None


async def test_failed_polar_frames_are_kept_three_deep_newest_replacing_oldest(
        sim_hub, tmp_path):
    folder = tmp_path / "_solve"
    session = _Session(sim_hub)
    for _ in range(4):
        with pytest.raises(DeviceError):
            await nat._capture_and_solve(sim_hub, _SpySolver(success=False),
                                         session)
        # distinct mtimes, so "oldest" is decided by time and not by a tie
        newest = max(p.stat().st_mtime for p in folder.iterdir())
        assert await wait_until(lambda: time.time() - newest >= 0.03,
                                timeout_s=2.0)
    kept = sorted(p.name for p in folder.iterdir())
    assert kept == ["failed-polar-0.fits", "failed-polar-1.fits",
                    "failed-polar-2.fits", "latest-polar.fits"], kept
    # a solved frame is not kept as a failed one
    await nat._capture_and_solve(sim_hub, _SpySolver(), session)
    assert sorted(p.name for p in folder.iterdir()) == kept


# ----------------------------------------------------------- the stale number

class _RecordingSession:
    def __init__(self, reading_ts=None):
        self.state: dict = {} if reading_ts is None else {"reading_ts": reading_ts}
        self.published: list[dict] = []

    def _publish(self, **kw):
        self.state = {**self.state, **kw}
        self.published.append(dict(kw))


def test_the_stale_number_says_how_old_it_is(monkeypatch):
    monkeypatch.setattr(nat.time, "time", lambda: 1000.0)
    s = _RecordingSession(reading_ts=958.0)
    nat._publish_stale(s, 3)
    last = s.published[-1]
    assert last["stale_age_s"] == 42, last
    assert "the number shown is 42 s old" in last["message"], last["message"]
    assert "fresh three-point measurement" not in last["message"], last["message"]


def test_a_long_stale_spell_names_the_way_back(monkeypatch):
    monkeypatch.setattr(nat.time, "time", lambda: 1000.0)
    s = _RecordingSession(reading_ts=900.0)
    nat._publish_stale(s, nat._STALE_REMEASURE_AFTER)
    msg = s.published[-1]["message"]
    assert "Stop, then press Start Alignment for a fresh three-point " \
           "measurement" in msg, msg


def test_recovery_clears_the_age():
    s = _RecordingSession(reading_ts=1.0)
    nat._publish_stale(s, 4)
    nat._publish_stale(s, 0)
    last = s.published[-1]
    assert last["stale_updates"] == 0 and last["stale_age_s"] is None, last
    assert last["message"] == "adjust the mount", last
