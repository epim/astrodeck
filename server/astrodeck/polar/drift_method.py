# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Polar alignment by DRIFT, for a mount that cannot make a three-point arc (#1449).

THE GAP THIS FILLS. Three-point alignment turns the RA axis between three plate
solves and fits the axis to the arc. A mount that cannot turn RA alone (the AM5
is a goto machine) makes that arc out of gotos, every goto lands with the
mount's own model error, and with the axis seven degrees out the circle check
refused five runs in a row and left the operator with no number. This method
makes no arc and commands no motion between the two solves of a field: it
points at a field, solves, holds still while the mount TRACKS, and solves again.

THE PHYSICS, in one line. A tracking mount turns its scope about its own polar
axis ``A`` at the sidereal rate ``W``, against the Earth's turn about the true
pole ``P``. The scope's net motion on the sky is ``W (P - A) x s`` for a scope
pointing along ``s``: the tilt ``e = A - P`` crossed with the pointing, at the
sidereal rate. A tilt of seven degrees moves a field by up to 110 arcseconds a
minute, which is far outside plate-solve noise in one minute and well inside a
solver's range in three.

WHY DECLINATION ONLY. The field's drift in declination is ``W * dt * (e . east)``
and east, in the ground-fixed equatorial frame ``(x on the meridian at the
equator, y toward the west, z at the pole)``, is ``(sin h, -cos h, 0)`` at hour
angle ``h``. The tilt in that frame is two numbers ``(ex, ey)``, so

    d(dec) / (W dt) = ex sin h - ey cos h

and two fields at different hour angles give both. The declination drift does
not depend on the field's declination at all, and it does not depend on the
mount's right-ascension tracking: a periodic error, a worm that runs a little
fast, a tracking rate that is lunar instead of sidereal, none of them move a
field in declination. That is why the classic drift method watches declination
only, one star on the meridian (which reads ``ey``, the azimuth) and one in the
east or west (which reads ``ex``, the altitude), and it is the same reason this
module does.

THE ONE HOLE THAT LEAVES, and its guard. A mount that is NOT TRACKING does not
drift in declination either, so a run with tracking off would report a perfect
axis. The right-ascension drift, which tracking-off makes 15 arcseconds a
second, is the witness: after the tilt is solved from declination alone, the
right-ascension drift the tilt predicts is compared with the one observed, and
a field that drifted in RA by far more than the tilt explains is refused as
"not tracking". A guider that is correcting the field has the same effect as
tracking-off on declination and is refused before the run starts.

WHAT IT PRINTS. Words and a coarse magnitude per axis, never a coordinate: no
altitude or azimuth of the mount, no hour angle, no sidereal time, no absolute
RA or Dec appear in any message, state field or log line this module writes.
The azimuth figure is the turn of the azimuth knob (the tilt on the sky divided
by the cosine of the latitude); the altitude figure is the altitude change. The
on-sky east component and a total are never published beside them, because the
pair would give the latitude away.

HEMISPHERES. The derivation never assumed one: the tilt is solved in the
ground-fixed frame, and only the last step (which side of the pole the axis end
is on, and so which way to move it) uses the sign of the latitude. Northern and
southern sign conventions are both implemented and both tested against a
simulator built from the horizon frame, which shares no code with the solver.
The existing three-point engine's coarse fit (``polar/rigid.py``) is northern
only; this module is not.

THE LIMITS. Refraction is not modelled: at the fields chosen (at least 30
degrees up) it moves a field about 3 arcseconds in three minutes, which is a
twentieth of a degree of axis. This is a COARSE tool by construction (the
periodic error of the worm, flexure and refraction set a floor near a quarter
of a degree), and every message says so.
"""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from ..catalog.coords import altaz, lst_hours
from ..devices.base import DeviceError, position_known_for_motion
from ..events import bus
from .session import wait_if_paused

#: The sidereal rate, in arcseconds of sky per second of time.
SIDEREAL_ARCSEC_S = 360.0 * 3600.0 / 86164.0905

#: Default and bounds for the hold between the two solves of one field.
DEFAULT_SECONDS = 180
MIN_SECONDS = 60
MAX_SECONDS = 900

#: A field this low is not measured: refraction and the horizon mask both work
#: against a drift figure down there.
MIN_FIELD_ALT_DEG = 30.0

#: Hour angle of the first field (near the meridian, on the side the mount is
#: already on so the goto does not flip it), in hours.
FIRST_FIELD_HA_H = 0.75
#: The second field is at least this many hours of hour angle beyond the first.
#: The two equations are separated by ``sin`` of the angle between the fields;
#: 40 degrees (2.67 h) keeps that at 0.64 or better.
MIN_SEPARATION_H = 40.0 / 15.0
#: ...and this is the first choice, 4 hours (sin 60 = 0.87), walked down toward
#: the minimum only when the sky or the horizon mask will not give it.
PREFERRED_SEPARATION_H = 4.0
_SEPARATION_STEP_H = 0.25
#: No field is placed beyond this hour angle.
MAX_FIELD_HA_H = 6.5

#: The tilt below which an axis is not reported (degrees): the drift method
#: cannot resolve closer than this on a mount with a worm.
RESOLUTION_DEG = 0.25

#: A tilt this large is not a polar error but a tracking fault or a guider.
MAX_PLAUSIBLE_TILT_DEG = 20.0

#: The right-ascension drift the solved tilt does not explain, allowed before
#: the run is refused as "not tracking": a fixed part (periodic error, solve
#: noise) and a fraction of the predicted drift.
RA_MISFIT_FIXED_ARCSEC = 60.0
RA_MISFIT_FRACTION = 0.3

#: Settle after a goto before the first frame of a field, seconds.
_SETTLE_AFTER_SLEW_S = 5.0
#: Between solve retries, seconds.
_SOLVE_RETRY_S = 5.0
#: A field's two solves must be at least this far apart, seconds.
_MIN_BASELINE_S = 30.0
#: How often the countdown is published while waiting, seconds.
_COUNTDOWN_EVERY_S = 5.0

#: Clock and sleep, module-level so a test can run the whole wait on a virtual
#: clock. Production reads the wall clock.
_now: Callable[[], float] = time.time


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


class DriftError(DeviceError):
    """A refusal the operator can act on. A ``DeviceError`` so the session
    publishes it as a terminal error line, like every other polar refusal."""


# ----------------------------------------------------------------- the maths

@dataclass(frozen=True)
class FieldDrift:
    """One field's two solves. RA in hours, Dec in degrees, times in unix
    seconds. The hour angle the fit needs is computed from the site's longitude
    and the middle of the hold, inside ``fit_axis_tilt``, and goes into no
    message."""
    t1: float
    t2: float
    ra1_hours: float
    dec1_deg: float
    ra2_hours: float
    dec2_deg: float


@dataclass(frozen=True)
class DriftFit:
    """The solved axis tilt, on the sky, in degrees.

    ``east_deg`` is positive when the end of the polar axis that points at the
    visible pole is EAST of that pole; ``high_deg`` is positive when it is
    ABOVE it. Same senses as ``polar/rigid.py``. Never published: the words
    below are what leaves this module."""
    east_deg: float
    high_deg: float
    ra_misfit_arcsec: tuple[float, ...]


def _wrap_hours(delta: float) -> float:
    return ((delta + 12.0) % 24.0) - 12.0


def _field_geometry(f: FieldDrift, lon_deg: float
                    ) -> tuple[float, float, float, float, float]:
    """``(hour angle rad, dec rad, dt s, d_north arcsec, d_east arcsec)`` of one
    field, the hour angle taken at the middle of the hold."""
    dt = f.t2 - f.t1
    ra_mid = f.ra1_hours + _wrap_hours(f.ra2_hours - f.ra1_hours) / 2.0
    dec_mid = (f.dec1_deg + f.dec2_deg) / 2.0
    lst = lst_hours(lon_deg, (f.t1 + f.t2) / 2.0)
    ha = math.radians((lst - ra_mid) * 15.0)
    d_north = (f.dec2_deg - f.dec1_deg) * 3600.0
    d_east = (_wrap_hours(f.ra2_hours - f.ra1_hours) * 15.0 * 3600.0
              * math.cos(math.radians(dec_mid)))
    return ha, math.radians(dec_mid), dt, d_north, d_east


def fit_axis_tilt(fields: Sequence[FieldDrift], lat_deg: float,
                  lon_deg: float) -> DriftFit:
    """Solve the polar-axis tilt from two fields' drifts, or raise ``DriftError``.

    Two fields, two unknowns: the declination drift of each, divided by the
    sidereal motion over its hold, is ``ex sin h - ey cos h`` for that field's
    hour angle ``h`` (module docstring). The right-ascension drift is not used
    to solve; it is compared with what the solved tilt predicts, to catch a
    mount that is not tracking."""
    if len(fields) != 2:
        raise DriftError("the drift method needs exactly two fields")
    rows: list[tuple[float, float, float, float, float]] = []
    for f in fields:
        ha, dec, dt, d_n, d_e = _field_geometry(f, lon_deg)
        if dt < _MIN_BASELINE_S:
            raise DriftError(
                f"a field's two solves were only {dt:.0f} s apart, too short "
                "to read a drift from; run the measurement again")
        rows.append((ha, dec, dt, d_n, d_e))
    (h1, _d1, t1, n1, _e1), (h2, _d2, t2, n2, _e2) = rows
    det = math.sin(h2 - h1)
    if abs(det) < 0.5:
        raise DriftError(
            "the two fields ended up too close together in the sky to tell "
            "the two axes apart; run the measurement again")
    r1 = n1 / (SIDEREAL_ARCSEC_S * t1)
    r2 = n2 / (SIDEREAL_ARCSEC_S * t2)
    # r_i = ex sin h_i - ey cos h_i, solved by Cramer's rule.
    ex = (r1 * -math.cos(h2) - r2 * -math.cos(h1)) / det
    ey = (math.sin(h1) * r2 - math.sin(h2) * r1) / det
    tilt_deg = math.degrees(math.hypot(ex, ey))
    if not math.isfinite(tilt_deg) or tilt_deg > MAX_PLAUSIBLE_TILT_DEG:
        raise DriftError(
            "the fields drifted far more in declination than any polar error "
            "a tripod can have, so something other than the axis moved them: "
            "a guider correcting the field, a mount that was still settling, "
            "or a bad solve. Run the measurement again")
    # The right-ascension witness.
    misfits = []
    for (h, dec, dt, _n, d_e) in rows:
        predicted = (SIDEREAL_ARCSEC_S * dt * math.sin(dec)
                     * (ex * math.cos(h) + ey * math.sin(h)))
        misfit = d_e - predicted
        misfits.append(misfit)
        if abs(misfit) > RA_MISFIT_FIXED_ARCSEC + RA_MISFIT_FRACTION * abs(predicted):
            raise DriftError(
                "the field drifted along right ascension by far more than the "
                "polar axis can explain, which means the mount was not "
                "tracking at the sidereal rate (declination drift alone would "
                "then read as a perfect axis). Check that tracking is on and "
                "set to sidereal, then run the measurement again")
    s = 1.0 if lat_deg >= 0.0 else -1.0
    return DriftFit(east_deg=math.degrees(-s * ey), high_deg=math.degrees(s * ex),
                    ra_misfit_arcsec=tuple(misfits))


def _coarse_degrees(x: float) -> float:
    """A magnitude rounded the way the operator turns a knob: halves of a
    degree up to three degrees, whole degrees beyond."""
    if x < 3.0:
        return max(0.5, round(x * 2.0) / 2.0)
    return float(round(x))


def _degrees_words(x: float) -> str:
    if x == 0.5:
        return "half a degree"
    if x == 1.0:
        return "1 degree"
    if x == int(x):
        return f"{int(x)} degrees"
    return f"{x:g} degrees"


def describe_fit(fit: DriftFit, lat_deg: float, seconds: float) -> dict[str, Any]:
    """The operator's answer: a direction word and a coarse magnitude per axis.

    Both senses are about the END OF THE POLAR AXIS that points at the visible
    pole, in either hemisphere: an axis that sits east of the pole is moved
    west, one that sits above it is lowered. The azimuth magnitude is the turn
    of the azimuth knob (the on-sky tilt over the cosine of the latitude); the
    altitude magnitude is the altitude change. The on-sky east tilt is not
    returned, and neither is any total."""
    cos_lat = max(math.cos(math.radians(lat_deg)), 0.2)
    az_turn = abs(fit.east_deg) / cos_lat
    alt_change = abs(fit.high_deg)

    az: dict[str, Any]
    if az_turn < RESOLUTION_DEG:
        az = {"turn": None, "degrees": None, "direction": None,
              "words": "Azimuth: already close, leave the azimuth knob alone."}
    else:
        deg = _coarse_degrees(az_turn)
        turn = "west" if fit.east_deg > 0 else "east"
        az = {"turn": turn, "degrees": deg,
              "direction": "left_west" if turn == "west" else "right_east",
              "words": (f"Azimuth: turn the azimuth knob so the polar axis "
                        f"moves {turn}, about {_degrees_words(deg)}.")}
    alt: dict[str, Any]
    if alt_change < RESOLUTION_DEG:
        alt = {"turn": None, "degrees": None, "direction": None,
               "words": "Altitude: already close, leave the altitude knob alone."}
    else:
        deg = _coarse_degrees(alt_change)
        turn = "lower" if fit.high_deg > 0 else "raise"
        alt = {"turn": turn, "degrees": deg,
               "direction": "down" if turn == "lower" else "up",
               "words": (f"Altitude: {turn} the polar axis with the altitude "
                         f"knob, about {_degrees_words(deg)}.")}
    minutes = seconds / 60.0
    held = f"{minutes:g} minute{'s' if minutes != 1 else ''}"
    if az["turn"] is None and alt["turn"] is None:
        tail = ("Both axes are within about a quarter of a degree of the pole, "
                "which is as close as a drift measurement can read.")
    else:
        tail = ("This is a coarse figure from two fields held for "
                f"{held} each, good to about a quarter of a degree. Turn the "
                "knobs, then measure again to see what is left.")
    return {"az": az, "alt": alt, "coarse": True, "seconds": seconds,
            "note": tail, "summary": f"{az['words']} {alt['words']} {tail}"}


# ------------------------------------------------------------ choosing fields

@dataclass(frozen=True)
class FieldPlan:
    """Where to point for one field: J2000 RA and Dec, and the hour angle in
    hours the plan was made for (kept internal; never published)."""
    ra_hours: float
    dec_deg: float
    ha_hours: float


def _field_dec(lat_deg: float) -> float:
    """The declination of both fields. Declination does not enter the drift
    equation, so it is chosen only to keep both fields well up: well toward the
    visible pole's side of the sky for a high latitude, near 20 degrees for a
    middle one."""
    sign = 1.0 if lat_deg >= 0.0 else -1.0
    return sign * min(max(abs(lat_deg) - 20.0, 15.0), 45.0)


def choose_side(pier_side: Any, current_ha_hours: float | None) -> int:
    """``+1`` (west of the meridian) or ``-1`` (east): the side the mount is
    already on, so the first goto does not make it flip. ASCOM convention, as
    in ``native._ra_step_hours``: a tube EAST of the meridian is on pier side
    ``west``. A mount that will not say a side is judged by its own hour angle,
    and west is the tie."""
    side = str(getattr(pier_side, "value", pier_side) or "").lower()
    if side == "west":
        return -1
    if side == "east":
        return 1
    if current_ha_hours is not None and current_ha_hours < 0.0:
        return -1
    return 1


def _plan_at(lat_deg: float, lon_deg: float, when: float, ha_hours: float,
             dec_deg: float) -> tuple[FieldPlan, float]:
    """The plan for a field at hour angle ``ha_hours`` at time ``when``, and its
    altitude then."""
    ra = (lst_hours(lon_deg, when) - ha_hours) % 24.0
    alt, _az = altaz(ra, dec_deg, lat_deg, lon_deg, when)
    return FieldPlan(ra_hours=ra, dec_deg=dec_deg, ha_hours=ha_hours), alt


def plan_first_field(lat_deg: float, lon_deg: float, when: float, side: int,
                     permitted: Callable[[float, float], bool]) -> FieldPlan:
    """The field near the meridian, on ``side``, or a refusal."""
    plan, alt = _plan_at(lat_deg, lon_deg, when, side * FIRST_FIELD_HA_H,
                         _field_dec(lat_deg))
    if alt < MIN_FIELD_ALT_DEG or not permitted(plan.ra_hours, plan.dec_deg):
        raise DriftError(
            "no field near the meridian is clear of the horizon limits and "
            "the Sun from this site right now, so the drift method has "
            "nowhere to start. Try again when the sky has turned, or "
            "check the horizon limits in settings")
    return plan


def plan_second_field(lat_deg: float, lon_deg: float, when: float, side: int,
                      first_ha_hours: float,
                      permitted: Callable[[float, float], bool]) -> FieldPlan:
    """The field low in the east or west, on the same side as the first, as far
    from it in hour angle as the sky allows (4 hours preferred, 2.67 the least)
    and at least ``MIN_FIELD_ALT_DEG`` up, or a refusal."""
    dec = _field_dec(lat_deg)
    first_abs = abs(first_ha_hours)
    sep = PREFERRED_SEPARATION_H
    while sep >= MIN_SEPARATION_H - 1e-9:
        ha_abs = min(first_abs + sep, MAX_FIELD_HA_H)
        if ha_abs - first_abs < MIN_SEPARATION_H - 1e-9:
            break
        plan, alt = _plan_at(lat_deg, lon_deg, when, side * ha_abs, dec)
        if alt >= MIN_FIELD_ALT_DEG and permitted(plan.ra_hours, plan.dec_deg):
            return plan
        sep -= _SEPARATION_STEP_H
    raise DriftError(
        "no second field far enough from the first in hour angle is clear of "
        f"the {MIN_FIELD_ALT_DEG:.0f} degree floor, the horizon limits and the "
        "Sun, so the two axes cannot be told apart tonight. Try again later "
        "or at a time when more of the sky is up")


# ------------------------------------------------------------------ the driver

def _publish(session: Any, *, progress: float, message: str,
             drift: dict | None = None, state: str = "running") -> None:
    session._publish(state=state, source="native", method="drift",
                     phase="drift", progress=progress, message=message,
                     drift=drift if drift is not None
                     else getattr(session, "state", {}).get("drift"))


async def run_drift(session: Any, hub: Any, seconds: float) -> None:
    """Entry point registered by ``PolarAlignSession.start_drift``: owns the
    whole lifecycle and maps any presentable failure to a terminal error."""
    try:
        await _drive_drift(session, hub, float(seconds))
    except asyncio.CancelledError:
        raise
    except DeviceError as e:
        session._publish(state="error", source="native", method="drift",
                         phase="drift", message=str(e))
        bus.log("error", f"polar drift: {e}", "polar")
    except Exception as e:  # noqa: BLE001 - any failure ends as a terminal line
        session._publish(state="error", source="native", method="drift",
                         phase="drift", message=f"polar drift failed: {e}")
        bus.log("error", f"polar drift failed: {e}", "polar")


def _refuse_if_guiding(hub: Any) -> None:
    getter = getattr(hub, "busy_lanes", None)
    try:
        lanes = set(getter()) if callable(getter) else set()
    except Exception:  # noqa: BLE001 - a lane read must not end a run
        lanes = set()
    if lanes & {"guide", "dither"}:
        raise DriftError(
            "the guider is guiding, and it corrects exactly the drift this "
            "measurement reads, so it would report a perfect axis. Stop "
            "guiding and run the measurement again")


def _permitted(hub: Any) -> Callable[[float, float], bool]:
    """Whether the hub's own gates (the sun cone and the horizon floor with its
    obstruction mask) allow a field."""
    def ok(ra: float, dec: float) -> bool:
        try:
            check = getattr(hub, "_check_solar", None)
            if callable(check):
                check(ra, dec)
            check = getattr(hub, "_check_horizon", None)
            if callable(check):
                check(ra, dec)
        except DeviceError:
            return False
        return True
    return ok


async def _hold_until(session: Any, hub: Any, epoch: int, until: float,
                      progress0: float, progress1: float, what: str) -> None:
    """Wait for ``until`` on the module clock, interruptibly, publishing a
    countdown. The mount tracks the whole time and is not touched."""
    from .native import _check_alive
    start = _now()
    last = -_COUNTDOWN_EVERY_S
    while True:
        _check_alive(hub, epoch)
        await wait_if_paused(session)
        now = _now()
        remaining = until - now
        if remaining <= 0.0:
            return
        if now - last >= _COUNTDOWN_EVERY_S:
            last = now
            span = max(until - start, 1e-6)
            frac = min(max((now - start) / span, 0.0), 1.0)
            mins, secs = divmod(int(math.ceil(remaining)), 60)
            _publish(session, progress=progress0 + (progress1 - progress0) * frac,
                     message=f"{what}: holding still while the mount tracks, "
                             f"{mins}:{secs:02d} left")
        await _sleep(min(1.0, remaining))


async def _solve_field(session: Any, hub: Any, solver: Any, epoch: int,
                       what: str) -> tuple[float, float, float]:
    """Expose and plate solve until it works. ``(timestamp, ra_hours,
    dec_deg)`` of the solve. Retries like the measuring phase of the three-point
    run (a cloud or a frame the solver could not match is waited out, a dropped
    device is not), and stays interruptible."""
    from .native import (_capture_and_solve, _check_alive,
                         _refuse_if_no_longer_measurable)
    attempt = 0
    while True:
        _check_alive(hub, epoch)
        await wait_if_paused(session)
        attempt += 1
        try:
            frame, result, _geom = await _capture_and_solve(hub, solver, session)
            return float(frame.timestamp), float(result.ra_hours), float(result.dec_deg)
        except asyncio.CancelledError:
            raise
        except DeviceError as e:
            _check_alive(hub, epoch)
            await _refuse_if_no_longer_measurable(hub, what)
            bus.log("warning",
                    f"polar drift retry ({what}): {e}; retrying in "
                    f"{_SOLVE_RETRY_S:.0f}s (attempt {attempt} failed). Press "
                    f"Stop if the sky is not coming back.", "polar")
            _publish(session, progress=session.state.get("progress", 0.0),
                     message=f"{what}: plate solve failed {attempt}x, still "
                             "trying. Stop when you want to give up.")
            await _sleep(_SOLVE_RETRY_S)


async def _goto_field(session: Any, hub: Any, tel: Any, epoch: int,
                      plan: FieldPlan, what: str) -> None:
    """Point at a field and let the mount settle with tracking on."""
    from .native import _check_alive, _ensure_tracking
    _check_alive(hub, epoch)
    if not position_known_for_motion(hub, tel):
        raise DriftError(
            "the mount does not know where it points, so a goto is not safe. "
            "Press Trust position or find home on the mount screen first")
    solar = getattr(hub, "_check_solar", None)
    if callable(solar):
        solar(plan.ra_hours, plan.dec_deg)
    ra, dec = plan.ra_hours, plan.dec_deg
    to_mount = getattr(hub, "to_mount_frame", None)
    if callable(to_mount):
        ra, dec = await to_mount(tel, ra, dec)
    fn = getattr(hub, "invalidate_field_solve", None)
    if callable(fn):
        fn("the polar drift measurement is moving the mount")
    fn = getattr(hub, "note_pointing_moved", None)
    if callable(fn):
        fn()
    bus.log("info", f"polar drift: slewing to {what}", "polar")
    await tel.slew(ra, dec)
    _check_alive(hub, epoch)
    if not await _ensure_tracking(tel):
        raise DriftError(
            "tracking could not be turned on, and this measurement reads the "
            "drift of a TRACKING mount. Start tracking on the mount screen "
            "and run it again")
    await _sleep(_SETTLE_AFTER_SLEW_S)


async def _drive_drift(session: Any, hub: Any, seconds: float) -> None:
    from .. import providers as _providers
    from .native import _ensure_tracking, _pier_side, _site_coords
    if not MIN_SECONDS <= seconds <= MAX_SECONDS:
        raise DriftError(
            f"the hold must be between {MIN_SECONDS} and {MAX_SECONDS} "
            f"seconds, not {seconds:g}")
    lat, lon = _site_coords(hub)
    tel = hub.require("telescope")
    if not position_known_for_motion(hub, tel):
        raise DriftError(
            "the mount does not know where it points, so a goto is not safe. "
            "Press Trust position or find home on the mount screen first")
    hub.require("camera")
    solver = _providers.pick_solver(hub)
    _refuse_if_guiding(hub)
    await hub.yield_camera_for("polar drift measurement")
    epoch = getattr(hub, "_motion_epoch", 0)

    if not await _ensure_tracking(tel):
        raise DriftError(
            "tracking could not be turned on, and this measurement reads the "
            "drift of a TRACKING mount. Start tracking on the mount screen "
            "and run it again")
    bus.log("info", f"polar drift: started, {seconds:g} s hold per field", "polar")
    _publish(session, progress=0.02, message="drift method: choosing the fields",
             drift={"stage": "start", "seconds": seconds})

    # The side the mount is already on, read once, so no goto crosses it.
    try:
        ra_now, _dec_now = await tel.get_position()
        ha_now = ((lst_hours(lon, _now()) - float(ra_now) + 12.0) % 24.0) - 12.0
    except Exception:  # noqa: BLE001 - a quiet mount falls back to the default
        ha_now = None
    try:
        pier = await _pier_side(tel)
    except Exception:  # noqa: BLE001
        pier = None
    side = choose_side(pier, ha_now)
    permitted = _permitted(hub)

    fields: list[FieldDrift] = []
    first_ha: float | None = None
    for index in range(2):
        label = f"field {index + 1} of 2"
        _refuse_if_guiding(hub)
        when = _now() + 90.0
        if index == 0:
            plan = plan_first_field(lat, lon, when, side, permitted)
            first_ha = plan.ha_hours
        else:
            plan = plan_second_field(lat, lon, when, side, first_ha or 0.0,
                                     permitted)
        base = 0.05 + 0.45 * index
        _publish(session, progress=base, message=f"{label}: moving the mount")
        await _goto_field(session, hub, tel, epoch, plan, label)
        _publish(session, progress=base + 0.05,
                 message=f"{label}: first solve")
        t1, ra1, dec1 = await _solve_field(session, hub, solver, epoch,
                                           f"{label}, first solve")
        _refuse_if_guiding(hub)
        await _hold_until(session, hub, epoch, t1 + seconds,
                          base + 0.10, base + 0.38, label)
        _publish(session, progress=base + 0.39,
                 message=f"{label}: second solve")
        t2, ra2, dec2 = await _solve_field(session, hub, solver, epoch,
                                           f"{label}, second solve")
        fields.append(FieldDrift(t1=t1, t2=t2, ra1_hours=ra1, dec1_deg=dec1,
                                 ra2_hours=ra2, dec2_deg=dec2))
        bus.log("info",
                f"polar drift: {label} drifted "
                f"{(dec2 - dec1) * 3600.0:+.0f} arcsec in declination over "
                f"{t2 - t1:.0f} s", "polar")

    fit = fit_axis_tilt(fields, lat, lon)
    result = describe_fit(fit, lat, seconds)
    bus.log("info", f"polar drift: {result['summary']}", "polar")
    _publish(session, progress=1.0, state="done",
             message="drift measurement complete",
             drift={"stage": "done", **result})
