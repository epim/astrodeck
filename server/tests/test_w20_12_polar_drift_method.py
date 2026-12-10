# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 package 20.12: polar alignment by DRIFT, for a mount that cannot make
a three-point arc (#1449, the part left after the coarse rigid-mount fit).

WHAT IS PINNED, and the simulator that pins it. ``SkySim`` below is built from
the HORIZON frame: the polar axis is a unit vector in east-north-up, displaced
from the pole by an azimuth error and an altitude error in the units an operator
turns knobs in, and the scope's motion is integrated from first principles
(the Earth's turn minus the drive's turn about the mount's own axis). It shares
no code with ``polar/drift_method.py``, which solves in the ground-fixed
equatorial frame. A sign convention that is wrong in the solver cannot also be
wrong, identically, here.

NAMED MUTANTS (see the run in the package report):
 * AZ-SENSE-FLIPPED: the east tilt's sign is reversed in ``fit_axis_tilt``.
 * ALT-SENSE-FLIPPED: the altitude tilt's sign is reversed.
 * SOUTH-AS-NORTH: the hemisphere sign is dropped, so a southern site reads
   with northern senses.
 * RA-WITNESS-OFF: the right-ascension misfit check is removed, so a mount that
   is not tracking reads as a perfect axis.
 * GUIDER-IGNORED: ``_refuse_if_guiding`` returns at once.
 * AZ-KNOB-NO-COSINE: the azimuth magnitude is the on-sky tilt, not the knob turn.
 * RUN-GUARD-OFF: the drift route does not ask ``_refuse_while_run_owns_mount``.
 * SECONDS-IGNORED: the route starts every run at the default hold.
 * SIDE-IGNORED: the fields are always placed west of the meridian.
 * PIER-SIDE-IGNORED: ``choose_side`` does not read a pier side of ``west``.
 * COORDINATE-IN-LOG: a log line carries a field's RA.
"""
from __future__ import annotations

import asyncio
import json
import math
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from astrodeck import events
from astrodeck.catalog.coords import altaz, lst_hours
from astrodeck.devices.base import DeviceError
from astrodeck.polar import drift_method as dm
from astrodeck.polar import native as nat
from astrodeck.polar.session import PolarAlignSession

# Invented sites, not anybody's rig.
NORTH = (47.3, -116.4)
SOUTH = (-36.2, 148.6)
T0 = 1_800_000_000.0

_OMEGA = 2.0 * math.pi / 86164.0905


# -------------------------------------------------------------- the simulator

def _unit(v):
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


class SkySim:
    """A tracking mount, integrated from first principles.

    ``az_err_deg``: the azimuth knob error, positive when the polar axis end
    that points at the visible pole sits EAST of it. ``alt_err_deg``: positive
    when it sits ABOVE it. Both in the units of the knobs, so the on-sky east
    displacement is ``az_err * cos(latitude)``.

    The scope's inertial angular velocity is ``W (z - A)``: the Earth turns it
    about the true pole ``z``, and the drive turns it back about its own axis
    ``A`` (oriented toward the north celestial side, in either hemisphere).
    With tracking off the drive does not turn and the scope rides the Earth.
    """

    def __init__(self, lat, lon, az_err_deg, alt_err_deg):
        self.lat, self.lon = lat, lon
        phi = math.radians(lat)
        a = abs(phi)
        if lat >= 0:
            pole = np.array([0.0, math.cos(a), math.sin(a)])
            up = np.array([0.0, -math.sin(a), math.cos(a)])
        else:
            pole = np.array([0.0, -math.cos(a), math.sin(a)])
            up = np.array([0.0, math.sin(a), math.cos(a)])
        east = np.array([1.0, 0.0, 0.0])
        axis = _unit(pole + math.radians(az_err_deg) * math.cos(a) * east
                     + math.radians(alt_err_deg) * up)
        a_north = axis if lat >= 0 else -axis
        # Ground-fixed equatorial frame, written from the sky: z at the north
        # celestial pole, x at the equator on the meridian, y toward the west.
        z_enu = np.array([0.0, math.cos(phi), math.sin(phi)])
        x_enu = np.array([0.0, -math.sin(phi), math.cos(phi)])
        y_enu = np.array([-1.0, 0.0, 0.0])
        self.a_ground = np.array([a_north @ x_enu, a_north @ y_enu,
                                  a_north @ z_enu])
        self.s = None
        self.t = T0
        self.tracking = True

    def _axis_inertial(self, t):
        big_l = math.radians(lst_hours(self.lon, t) * 15.0)
        gx, gy, gz = self.a_ground
        return np.array([math.cos(big_l) * gx + math.sin(big_l) * gy,
                         math.sin(big_l) * gx - math.cos(big_l) * gy, gz])

    def advance(self, t):
        z = np.array([0.0, 0.0, 1.0])
        while self.t < t - 1e-9:
            dt = min(2.0, t - self.t)
            w = _OMEGA * (z - self._axis_inertial(self.t + dt / 2.0)) \
                if self.tracking else _OMEGA * z
            angle = float(np.linalg.norm(w)) * dt
            if angle > 0.0:
                k = w / np.linalg.norm(w)
                kx = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]],
                               [-k[1], k[0], 0]])
                rot = np.eye(3) + math.sin(angle) * kx \
                    + (1.0 - math.cos(angle)) * (kx @ kx)
                self.s = rot @ self.s
            self.t += dt

    def goto(self, ra_hours, dec_deg, t):
        self.advance(t)
        ra, dec = math.radians(ra_hours * 15.0), math.radians(dec_deg)
        self.s = np.array([math.cos(dec) * math.cos(ra),
                           math.cos(dec) * math.sin(ra), math.sin(dec)])

    def pointing(self, t):
        self.advance(t)
        ra = math.degrees(math.atan2(self.s[1], self.s[0])) / 15.0 % 24.0
        return ra, math.degrees(math.asin(self.s[2]))


# ------------------------------------------------------------------ the rig

class _Frame:
    def __init__(self, timestamp):
        self.timestamp = timestamp


class _Solve:
    success = True
    pixel_scale_arcsec = 1.55
    rotation_deg = 0.0

    def __init__(self, ra, dec):
        self.ra_hours, self.dec_deg = ra, dec


class _Tel:
    name = "sim mount"
    position_known = True

    def __init__(self, rig):
        self.rig = rig

    async def get_position(self):
        return self.rig.sim.pointing(self.rig.clock)

    async def slew(self, ra, dec):
        rig = self.rig
        rig.clock += 20.0
        rig.sim.goto(ra, dec, rig.clock)
        rig.gotos.append((ra, dec))
        if rig.on_slew:
            rig.on_slew()

    async def get_tracking(self):
        return self.rig.reported_tracking

    async def set_tracking(self, on):
        if not self.rig.tracking_obeys:
            raise DeviceError("the drive refused to start tracking")
        self.rig.reported_tracking = bool(on)
        self.rig.sim.tracking = bool(on)

    async def pier_side(self):
        return self.rig.pier


class _Hub:
    mode = "sim"

    def __init__(self, rig, lat, lon):
        self.rig = rig
        self._motion_epoch = 0
        self.site = {"latitude": lat, "longitude": lon, "elevation_m": 0.0,
                     "is_default": False}
        self.tel = _Tel(rig)
        self.lanes: list[str] = []

    def require(self, role):
        return self.tel if role == "telescope" else SimpleNamespace(name="cam")

    async def yield_camera_for(self, what):
        return True

    def busy_lanes(self):
        return list(self.lanes)

    def _check_solar(self, ra, dec):
        return None

    def _check_horizon(self, ra, dec):
        alt, _az = altaz(ra, dec, self.site["latitude"],
                         self.site["longitude"], self.rig.clock)
        if alt < 0:
            raise DeviceError("target is below the visible horizon")

    def effective_optics(self):
        return {"fov_h_deg": 1.2, "image_scale_arcsec_px": 1.55}


class _Session(PolarAlignSession):
    def __init__(self, hub):
        super().__init__(hub)
        self.published: list[dict] = []

    def _publish(self, **kw):
        self.published.append(dict(kw))
        super()._publish(**kw)


class Rig:
    def __init__(self, site, az_err, alt_err, *, pier="west", start_ha=-1.5,
                 noise_arcsec=0.0, seed=7):
        lat, lon = site
        self.site = site
        self.clock = T0
        self.sim = SkySim(lat, lon, az_err, alt_err)
        self.pier = pier
        self.reported_tracking = True
        self.tracking_obeys = True
        self.gotos: list[tuple[float, float]] = []
        self.on_slew = None
        self.noise = noise_arcsec / 3600.0
        self.rng = np.random.default_rng(seed)
        ra0 = (lst_hours(lon, T0) - start_ha) % 24.0
        self.sim.goto(ra0, 20.0 if lat >= 0 else -20.0, T0)
        self.hub = _Hub(self, lat, lon)
        self.session = _Session(self.hub)
        self.solves = 0

    async def capture(self, hub, solver, session=None):
        self.clock += 12.0
        self.solves += 1
        ra, dec = self.sim.pointing(self.clock)
        if self.noise:
            dec += float(self.rng.normal(0.0, self.noise))
            ra += float(self.rng.normal(0.0, self.noise)) / 15.0 \
                / max(math.cos(math.radians(dec)), 0.2)
        return _Frame(self.clock), _Solve(ra % 24.0, dec), (1.55, 1024.0, 768.0)

    async def run(self, seconds=180):
        await dm.run_drift(self.session, self.hub, seconds)


@pytest.fixture
def make_rig(monkeypatch):
    import astrodeck.providers as _pv
    monkeypatch.setattr(_pv, "pick_solver", lambda hub: object())
    monkeypatch.setattr(dm, "_SETTLE_AFTER_SLEW_S", 0.0)
    monkeypatch.setattr(dm, "_SOLVE_RETRY_S", 0.0)

    def _make(site, az_err, alt_err, **kw):
        rig = Rig(site, az_err, alt_err, **kw)

        async def fake_sleep(s):
            rig.clock += s
            await asyncio.sleep(0)

        monkeypatch.setattr(dm, "_now", lambda: rig.clock)
        monkeypatch.setattr(dm, "_sleep", fake_sleep)
        monkeypatch.setattr(nat, "_capture_and_solve", rig.capture)
        return rig

    return _make


async def _run_collecting_log(rig, seconds=180) -> list[str]:
    sub = events.bus.subscribe()
    try:
        await rig.run(seconds)
        out = []
        while not sub.empty():
            e = sub.get_nowait()
            if e.type == "log":
                out.append(e.data.get("message", ""))
    finally:
        events.bus.unsubscribe(sub)
    return out


def _result(rig) -> dict:
    assert rig.session.state["state"] == "done", rig.session.state
    return rig.session.state["drift"]


# -------------------------------------------- the simulator against the textbook

def test_the_simulator_reproduces_the_classic_drift_rules():
    """The anchor that is not this module's own algebra. Northern textbook
    drift alignment: a star on the meridian near the equator that drifts SOUTH
    in the eyepiece means the polar axis points too far EAST; a star in the
    east that drifts NORTH means it points too HIGH. The scope drifts the other
    way, so the SOLVED field centre moves north in the first case and south in
    the second."""
    lat, lon = NORTH
    for az, alt, ha_h, want in (
            (3.0, 0.0, 0.0, "north"),    # axis east, meridian field: centre north
            (-3.0, 0.0, 0.0, "south"),
            (0.0, 3.0, -6.0, "south"),   # axis high, east field: centre south
            (0.0, -3.0, -6.0, "north")):
        sim = SkySim(lat, lon, az, alt)
        ra = (lst_hours(lon, T0) - ha_h) % 24.0
        sim.goto(ra, 0.0, T0)
        _ra, dec = sim.pointing(T0 + 300.0)
        assert (dec > 0) == (want == "north"), (az, alt, ha_h, dec)
        assert abs(dec) > 0.02


# --------------------------------------------------- the pure solver and words

def _fields_from_sim(site, az, alt, ha_hours, seconds=180):
    lat, lon = site
    out = []
    for ha in ha_hours:
        sim = SkySim(lat, lon, az, alt)
        dec0 = dm._field_dec(lat)
        ra = (lst_hours(lon, T0) - ha) % 24.0
        sim.goto(ra, dec0, T0)
        ra1, d1 = sim.pointing(T0)
        ra2, d2 = sim.pointing(T0 + seconds)
        out.append(dm.FieldDrift(t1=T0, t2=T0 + seconds, ra1_hours=ra1,
                                 dec1_deg=d1, ra2_hours=ra2, dec2_deg=d2))
    return out


@pytest.mark.parametrize("site", [NORTH, SOUTH], ids=["north", "south"])
@pytest.mark.parametrize("az,alt", [(3.0, -2.0), (-4.0, 1.5), (6.5, 1.0),
                                    (-1.0, -5.0)])
def test_the_fit_recovers_both_axes_in_both_hemispheres(site, az, alt):
    fields = _fields_from_sim(site, az, alt, [0.75, 4.75])
    fit = dm.fit_axis_tilt(fields, site[0], site[1])
    cos_lat = math.cos(math.radians(site[0]))
    # on-sky east tilt = knob error * cos(latitude); the sense is "east positive"
    assert fit.east_deg == pytest.approx(az * cos_lat, rel=0.06, abs=0.1)
    assert fit.high_deg == pytest.approx(alt, rel=0.06, abs=0.1)


def test_two_fields_at_one_hour_angle_cannot_be_told_apart():
    fields = _fields_from_sim(NORTH, 3.0, 1.0, [0.75, 1.25])
    with pytest.raises(dm.DriftError, match="too close together"):
        dm.fit_axis_tilt(fields, NORTH[0], NORTH[1])


def test_a_baseline_that_is_too_short_is_refused():
    fields = _fields_from_sim(NORTH, 3.0, 1.0, [0.75, 4.75], seconds=10)
    with pytest.raises(dm.DriftError, match="too short"):
        dm.fit_axis_tilt(fields, NORTH[0], NORTH[1])


def test_the_words_for_each_sense_and_the_coarse_rounding():
    def words(east, high, lat=45.0):
        return dm.describe_fit(dm.DriftFit(east, high, (0.0, 0.0)), lat, 180)

    r = words(+2.0 * math.cos(math.radians(45.0)), -1.0)
    assert (r["az"]["turn"], r["az"]["degrees"]) == ("west", 2.0)
    assert (r["alt"]["turn"], r["alt"]["degrees"]) == ("raise", 1.0)
    assert r["az"]["direction"] == "left_west" and r["alt"]["direction"] == "up"
    assert "turn the azimuth knob so the polar axis moves west, about 2 degrees" \
        in r["az"]["words"]
    r = words(-0.34, +0.4)
    assert (r["az"]["turn"], r["alt"]["turn"]) == ("east", "lower")
    assert r["az"]["degrees"] == 0.5 and "half a degree" in r["az"]["words"]
    r = words(0.05, -0.1)
    assert r["az"]["turn"] is None and r["alt"]["turn"] is None
    assert "quarter of a degree" in r["summary"]
    # coarse: 6.6 degrees reads as 7, not 6.6
    assert words(0.0, 6.6)["alt"]["degrees"] == 7.0
    # the answer never carries the on-sky east tilt or a total
    assert set(r) == {"az", "alt", "coarse", "seconds", "note", "summary"}
    assert "total" not in r["summary"].lower()


def test_the_azimuth_magnitude_is_the_knob_turn_not_the_tilt_on_the_sky():
    east = 2.0
    r = dm.describe_fit(dm.DriftFit(east, 0.0, (0.0,)), 60.0, 180)
    # at latitude 60 an azimuth knob turn of 4 degrees moves the axis 2 on the sky
    assert r["az"]["degrees"] == 4.0


def test_the_side_is_the_one_the_mount_is_already_on():
    assert dm.choose_side("west", None) == -1     # tube east of the meridian
    assert dm.choose_side("east", None) == 1
    assert dm.choose_side(None, -0.5) == -1
    assert dm.choose_side(None, 0.5) == 1
    assert dm.choose_side(None, None) == 1


def test_the_second_field_keeps_the_altitude_floor_and_the_separation():
    lat, lon = NORTH
    side = 1
    first = dm.plan_first_field(lat, lon, T0, side, lambda ra, dec: True)
    second = dm.plan_second_field(lat, lon, T0, side, first.ha_hours,
                                  lambda ra, dec: True)
    assert second.ha_hours - first.ha_hours >= dm.MIN_SEPARATION_H - 1e-9
    alt, _ = altaz(second.ra_hours, second.dec_deg, lat, lon, T0)
    assert alt >= dm.MIN_FIELD_ALT_DEG
    with pytest.raises(dm.DriftError, match="second field"):
        dm.plan_second_field(lat, lon, T0, side, first.ha_hours,
                             lambda ra, dec: False)
    with pytest.raises(dm.DriftError, match="near the meridian"):
        dm.plan_first_field(lat, lon, T0, side, lambda ra, dec: False)


# --------------------------------------------------- the whole run, simulated

@pytest.mark.parametrize("site", [NORTH, SOUTH], ids=["north", "south"])
@pytest.mark.parametrize("pier,start_ha", [("west", -1.5), ("east", 1.5)],
                         ids=["tube-east", "tube-west"])
@pytest.mark.parametrize("az,alt", [(3.0, -2.0), (-4.0, 1.5), (7.0, 0.5)])
async def test_a_simulated_run_names_both_directions_and_a_coarse_size(
        make_rig, site, pier, start_ha, az, alt):
    rig = make_rig(site, az, alt, pier=pier, start_ha=start_ha)
    await rig.run()
    drift = _result(rig)
    assert drift["az"]["turn"] == ("west" if az > 0 else "east")
    assert drift["alt"]["turn"] == ("lower" if alt > 0 else "raise")
    assert drift["az"]["degrees"] == pytest.approx(abs(az), abs=0.5 + 0.08 * abs(az))
    assert drift["alt"]["degrees"] == pytest.approx(abs(alt), abs=0.5)
    assert drift["coarse"] is True and drift["seconds"] == 180
    # no goto crossed the meridian: both fields are on the side the mount was on
    lat, lon = site
    for ra, _dec in rig.gotos:
        ha = ((lst_hours(lon, T0) - ra + 12.0) % 24.0) - 12.0
        assert (ha < 0) == (pier == "west"), (ha, pier)
    assert len(rig.gotos) == 2


async def test_a_perfectly_aligned_mount_says_to_leave_both_knobs_alone(make_rig):
    rig = make_rig(NORTH, 0.0, 0.0, noise_arcsec=1.5)
    await rig.run()
    drift = _result(rig)
    assert drift["az"]["turn"] is None and drift["alt"]["turn"] is None
    assert "leave the azimuth knob alone" in drift["az"]["words"]


async def test_plate_solve_noise_does_not_move_the_answer_by_more_than_a_step(
        make_rig):
    rig = make_rig(NORTH, 3.0, -2.0, noise_arcsec=2.0)
    await rig.run()
    drift = _result(rig)
    assert drift["az"]["turn"] == "west" and drift["alt"]["turn"] == "raise"
    assert drift["az"]["degrees"] == pytest.approx(3.0, abs=0.5)
    assert drift["alt"]["degrees"] == pytest.approx(2.0, abs=0.5)


async def test_the_hold_is_configurable_and_the_run_waits_that_long(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    await rig.run(seconds=240)
    drift = _result(rig)
    assert drift["seconds"] == 240
    assert "4 minutes" in drift["summary"]
    # two fields, each held 240 s between its solves, on the module clock
    assert rig.clock - T0 >= 2 * 240


async def test_a_hold_outside_the_bounds_is_refused_before_anything_moves(
        make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    await rig.run(seconds=5)
    assert rig.session.state["state"] == "error"
    assert "between 60 and 900" in rig.session.state["message"]
    assert rig.gotos == []


# ------------------------------------------------------------------ the refusals

async def test_a_mount_that_is_not_tracking_is_not_reported_as_aligned(
        make_rig):
    """Tracking off does not drift a field in declination, so declination alone
    would read a perfect axis. The right-ascension witness catches it: here the
    mount REPORTS tracking while it is in fact standing still."""
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.sim.tracking = False
    rig.tracking_obeys = False
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error", st
    assert "not tracking at the sidereal rate" in st["message"]
    assert "drift" not in st or st["drift"].get("stage") != "done"


async def test_a_mount_that_cannot_start_tracking_is_refused(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.reported_tracking = False
    rig.tracking_obeys = False
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error" and "tracking could not be turned on" in st["message"]
    assert rig.gotos == []


async def test_a_running_guider_is_refused_before_the_mount_moves(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.hub.lanes = ["guide"]
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error" and "guider is guiding" in st["message"]
    assert rig.gotos == []


async def test_a_guider_started_mid_run_ends_it(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.on_slew = lambda: rig.hub.lanes.append("guide")
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error" and "guider is guiding" in st["message"]


async def test_an_unknown_position_is_refused_with_no_goto(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.hub.tel.position_known = False
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error" and "does not know where it points" in st["message"]
    assert rig.gotos == []


async def test_no_site_is_refused(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.hub.site = {"latitude": 0.0, "longitude": 0.0, "is_default": True}
    await rig.run()
    assert rig.session.state["state"] == "error"
    assert rig.gotos == []


async def test_a_motion_abort_during_the_hold_ends_the_run(make_rig, monkeypatch):
    rig = make_rig(NORTH, 3.0, -2.0)
    calls = {"n": 0}
    real_sleep = dm._sleep

    async def bumping_sleep(s):
        calls["n"] += 1
        if calls["n"] == 30:
            rig.hub._motion_epoch += 1
        await real_sleep(s)

    monkeypatch.setattr(dm, "_sleep", bumping_sleep)
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error" and "fenced by a motion abort" in st["message"]
    assert len(rig.gotos) == 1


# --------------------------------------------------- what it prints and logs

async def test_nothing_published_or_logged_carries_a_coordinate(make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    logs = await _run_collecting_log(rig)
    states = [json.dumps(p, default=str) for p in rig.session.published]
    text = "\n".join(logs + states)
    lat, lon = NORTH
    for needle in (f"{lat}", f"{abs(lon)}", "hour angle", "sidereal",
                   "azimuth of", "altitude of the mount", "east of the pole",
                   "total error"):
        assert needle not in text, needle
    for ra, dec in rig.gotos:
        assert f"{ra:.2f}" not in text
    final = rig.session.state
    # the three-point readout is untouched: no error, no reading stamp, so no
    # screen or gate can read a drift run as an aligned mount
    assert final["az_error"] == 0.0 and final["alt_error"] == 0.0
    assert final["total_error"] == 0.0 and "reading_ts" not in final
    assert final["method"] == "drift" and final["phase"] == "drift"
    assert set(final["drift"]) == {"stage", "az", "alt", "coarse", "seconds",
                                   "note", "summary"}


# ----------------------------------------------------------------- the session

async def test_the_drift_run_holds_the_one_polar_task_slot(monkeypatch):
    started = asyncio.Event()

    async def parked(session, hub, seconds):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(dm, "run_drift", parked)
    session = PolarAlignSession(SimpleNamespace())
    await session.start_drift(240)
    await asyncio.wait_for(started.wait(), 2)
    assert session.running
    assert session.state["method"] == "drift" and session.state["source"] == "native"
    with pytest.raises(RuntimeError, match="already running"):
        await session.start_drift(240)
    with pytest.raises(RuntimeError, match="already running"):
        await session.start()
    await session.stop()
    assert not session.running and session.state["state"] == "idle"


# ------------------------------------------------------------------- the route

def _plan(name: str = "Alpha Test Plan"):
    from _group_harness import single
    from astrodeck.sequence import SequencePlan
    return SequencePlan(
        name=name, targets=[single("Alpha", count=6)], guide=False,
        dither_every=0, autofocus_every=0, meridian_flip=False,
        park_when_done=False, warm_cooler_when_done=False)


class _LiveRunTask:
    def done(self) -> bool:
        return False


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from astrodeck.config import config_store
    monkeypatch.setattr(config_store, "_path", tmp_path / "astrodeck.json")
    monkeypatch.setattr(config_store, "_cfg", None)
    import astrodeck.drivers as drv
    drv.invalidate()
    from astrodeck.api import app as app_module
    app = app_module.create_app()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def run_is_live(monkeypatch):
    from astrodeck.api import app as app_module
    eng = app_module.engine
    monkeypatch.setattr(eng, "_task", _LiveRunTask())
    monkeypatch.setattr(eng, "plan", _plan())
    assert eng.running and not eng.paused
    return eng


@pytest.fixture()
def drift_sink(monkeypatch):
    """The route's last gate passed: record what ``start_drift`` was given."""
    from astrodeck.api import app as app_module
    seen: list[float] = []

    async def start_drift(seconds):
        seen.append(seconds)

    monkeypatch.setattr(app_module, "_refuse_if_position_unknown",
                        lambda tel, detail=None: None)
    monkeypatch.setattr(app_module.hub.polar, "start_drift", start_drift)
    return seen


def _detail(r) -> dict:
    d = r.json()["detail"]
    return d if isinstance(d, dict) else {"detail": d}


def test_the_drift_route_is_refused_while_a_run_owns_the_mount(
        client, run_is_live, drift_sink):
    r = client.post("/api/polar/drift/start")
    assert r.status_code == 409 and _detail(r)["code"] == "run_owns_mount", r.text
    d = _detail(r)
    assert d["lane"] == "polar" and d["blocked_by"] == "sequence"
    assert "Alpha Test Plan" in d["detail"] and "override_run" in d["detail"]
    assert drift_sink == []


def test_a_paused_run_is_handed_over_and_override_is_honoured(
        client, run_is_live, drift_sink, monkeypatch):
    r = client.post("/api/polar/drift/start?override_run=true")
    assert r.status_code == 200, r.text
    monkeypatch.setattr(run_is_live, "_paused", asyncio.Event())
    assert run_is_live.running and run_is_live.paused
    r = client.post("/api/polar/drift/start")
    assert r.status_code == 200, r.text
    assert drift_sink == [180, 180]


def test_the_route_starts_a_run_with_the_hold_asked_for(client, drift_sink):
    r = client.post("/api/polar/drift/start", json={"seconds": 300})
    assert r.status_code == 200, r.text
    assert r.json() == {"started": True, "method": "drift", "seconds": 300}
    r = client.post("/api/polar/drift/start")
    assert r.json()["seconds"] == 180
    assert drift_sink == [300, 180]


@pytest.mark.parametrize("seconds", [10, 59, 901, 5000])
def test_the_route_refuses_a_hold_outside_its_bounds(client, drift_sink, seconds):
    r = client.post("/api/polar/drift/start", json={"seconds": seconds})
    assert r.status_code == 422, r.text
    assert drift_sink == []


def test_the_route_refuses_an_unknown_position_like_the_three_point_start(
        client, monkeypatch):
    from astrodeck.api import app as app_module

    def boom(tel, detail=None):
        raise HTTPException(409, detail={"detail": "sentinel",
                                         "code": "position_unknown"})
    monkeypatch.setattr(app_module, "_refuse_if_position_unknown", boom)
    r = client.post("/api/polar/drift/start")
    assert r.status_code == 409 and _detail(r)["code"] == "position_unknown"


# ---------------------------------------------- _ensure_tracking reads it back

class _QuietTel:
    """A mount whose set_tracking returns without raising. ``obeys`` says
    whether it then really tracks; ``readable`` whether it will answer."""

    def __init__(self, obeys, readable=True):
        self.obeys, self.readable, self.on = obeys, readable, False
        self.sets = 0

    async def get_tracking(self):
        if self.sets and not self.readable:
            raise DeviceError("no answer")
        return self.on

    async def set_tracking(self, on):
        self.sets += 1
        if self.obeys:
            self.on = bool(on)


async def test_a_set_that_the_mount_ignores_is_not_reported_as_tracking():
    sub = events.bus.subscribe()
    try:
        assert await nat._ensure_tracking(_QuietTel(obeys=False)) is False
        logs = []
        while not sub.empty():
            e = sub.get_nowait()
            if e.type == "log":
                logs.append(e.data.get("message", ""))
    finally:
        events.bus.unsubscribe(sub)
    assert any("could not start tracking" in m and "still reads not tracking" in m
               for m in logs), logs
    # controls: a mount that obeys, and one that will not answer the read-back
    assert await nat._ensure_tracking(_QuietTel(obeys=True)) is True
    assert await nat._ensure_tracking(_QuietTel(obeys=False, readable=False)) is True


async def test_a_drift_run_refuses_a_mount_that_quietly_ignores_start_tracking(
        make_rig):
    rig = make_rig(NORTH, 3.0, -2.0)
    rig.reported_tracking = False

    async def quiet_set(on):
        return None
    rig.hub.tel.set_tracking = quiet_set
    await rig.run()
    st = rig.session.state
    assert st["state"] == "error" and "tracking could not be turned on" in st["message"]
    assert rig.gotos == []
