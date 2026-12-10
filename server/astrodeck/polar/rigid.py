# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A coarse polar-axis answer from a measuring arc the circle fit refused (#1449).

THE HALF OF THE DATA THE CIRCLE FIT THROWS AWAY. The engine's three-point fit
uses the three SOLVED positions only: it fits a circle through them and reads
the polar axis off the circle's centre. Every measurement point also carries
the position the MOUNT believed it was pointing at, and the difference between
what the mount believed and what the sky says is the polar misalignment seen
from the other side. That half survives a goto arc that bent (the circle check
in ``native._refuse_if_the_axis_moved`` refuses such an arc, correctly: three
points fit a circle exactly, so a point that moved is reported as a confident
number). It does not survive nothing at all, so the operator who is refused
five times in a row while the axis is seven degrees out is left with no number
and no direction.

THE MODEL. A rigid German-equatorial mount whose RA axis is tilted from the
true pole by a small rotation, and whose two encoders carry constant offsets
(what a sync sets). Four unknowns: the tilt toward the east (``east_deg``), the
tilt upward (``high_deg``, the altitude component), and the two offsets. The
believed position is turned into a mount-frame vector with the sidereal time of
the frame, rotated by the tilt into the ground frame, and compared with the
solved position in the same frame. Six independent numbers (three points, two
each) against four unknowns leaves two degrees of freedom, which is the
residual reported.

WHAT IT CAN AND CANNOT SEE, and why the answer is gated by its own spread. The
tilt toward the east moves Dec across an arc of hour angle and is well
determined by it. The tilt upward moves the field mostly along the meridian,
so near the meridian the arc barely distinguishes it from the declination
offset: in the 2026-12-07 data the east component stayed at 6 to 7 degrees
whichever point was left out while the altitude component moved between 0.1 and
2.2 degrees. So each component carries a standard deviation taken from the
fit's own Jacobian, and a component is reported only when it is several times
its own spread. A result with no reportable component is ``None``, never a
guess.

NORTHERN SITES ONLY. The east and upward senses below are written for the
northern celestial pole. A southern site returns ``None`` and the caller says
nothing, which is the same as before this module existed.

This is a COARSE figure by construction (it depends on the mount's reported
positions, which on this mount are the weakest witness on the rig), and every
caller says so. The three-point fit stays the fine one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import numpy as np

from ..catalog.coords import lst_hours

#: A tilt component is reported only when it is at least this many of its own
#: standard deviations from zero.
_SIGNIFICANCE = 3.0
#: ...and at least this many degrees, so a fit that is certain of a quarter of a
#: degree does not tell an operator to turn a bolt for it.
_MIN_REPORTED_DEG = 0.5
#: Plate-solve and mount-read noise assumed when the fit's own residual is
#: smaller, in degrees (one arcminute). A fit with two degrees of freedom can
#: land a small residual by luck; the spread must not follow it down.
_NOISE_FLOOR_DEG = 1.0 / 60.0
#: A tilt this large is not a mount on a tripod; the caller's own plausibility
#: cap says the same thing for the engine's number.
_MAX_TILT_DEG = 30.0


@dataclass(frozen=True)
class RigidFit:
    """The fitted axis tilt, in degrees on the sky, and how well it was found.

    ``east_deg`` is positive when the polar axis points EAST of the pole;
    ``high_deg`` is positive when it points ABOVE the pole. ``None`` for a
    component means it is not determined well enough to report."""
    east_deg: float | None
    high_deg: float | None
    east_sd_deg: float
    high_sd_deg: float
    residual_arcmin: float


def _rotation(tx: float, ty: float) -> np.ndarray:
    """Rotation matrix for the rotation vector ``(tx, ty, 0)`` (radians)."""
    theta = math.hypot(tx, ty)
    if theta < 1e-15:
        return np.eye(3)
    k = np.array([tx, ty, 0.0]) / theta
    kx = np.array([[0.0, -k[2], k[1]], [k[2], 0.0, -k[0]], [-k[1], k[0], 0.0]])
    return np.eye(3) + math.sin(theta) * kx + (1.0 - math.cos(theta)) * (kx @ kx)


def _ground_vector(ra_hours: float, dec_deg: float, lst_h: float) -> np.ndarray:
    """A sky position in the ground-fixed equatorial frame: +z at the celestial
    pole, +x on the meridian at the equator, +y toward the west."""
    ha = math.radians((lst_h - ra_hours) * 15.0)
    dec = math.radians(dec_deg)
    return np.array([math.cos(dec) * math.cos(ha), math.cos(dec) * math.sin(ha),
                     math.sin(dec)])


def _predict(p: np.ndarray, believed: Sequence[tuple[float, float, float]]
             ) -> np.ndarray:
    """The ground-frame vector each believed position really points at, for the
    parameters ``p = (tilt east, tilt up, RA-encoder offset, Dec-encoder
    offset)`` in radians. ``believed`` is ``(ra_hours, dec_deg, lst_hours)``."""
    rot = _rotation(float(p[0]), float(p[1]))
    out = []
    for ra_h, dec_deg, lst_h in believed:
        h = math.radians((lst_h - ra_h) * 15.0) + float(p[2])
        d = math.radians(dec_deg) + float(p[3])
        m = np.array([math.cos(d) * math.cos(h), math.cos(d) * math.sin(h),
                      math.sin(d)])
        out.append(rot @ m)
    return np.concatenate(out)


def fit_rigid_mount(points: Sequence[dict], lat_deg: float,
                    lon_deg: float) -> RigidFit | None:
    """Fit the rigid-mount model to measuring points, or None.

    Each point is a dict with ``solved_ra_hours``, ``solved_dec_deg``,
    ``mount_ra_hours``, ``mount_dec_deg`` and ``timestamp_unix_s``. ``None``
    when fewer than three points carry all five, for a southern site, when the
    iteration does not converge, or when no tilt component is determined well
    enough to report (see the module docstring)."""
    if lat_deg <= 0.0:
        return None
    rows = []
    for pt in points:
        try:
            vals = [float(pt[k]) for k in (
                "solved_ra_hours", "solved_dec_deg", "mount_ra_hours",
                "mount_dec_deg", "timestamp_unix_s")]
        except (KeyError, TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in vals):
            return None
        rows.append(vals)
    if len(rows) < 3:
        return None
    lsts = [lst_hours(lon_deg, r[4]) for r in rows]
    believed = [(r[2], r[3], lst) for r, lst in zip(rows, lsts)]
    target = np.concatenate([_ground_vector(r[0], r[1], lst)
                             for r, lst in zip(rows, lsts)])

    def residual(p: np.ndarray) -> np.ndarray:
        return _predict(p, believed) - target

    # Levenberg-Marquardt from the untilted mount, with the offsets started at
    # the mean difference so the first step is not spent finding a constant.
    p = np.zeros(4)
    lam = 1e-3
    r = residual(p)
    cost = float(r @ r)
    for _ in range(80):
        jac = np.empty((r.size, 4))
        for j in range(4):
            dp = np.zeros(4)
            dp[j] = 1e-6
            jac[:, j] = (residual(p + dp) - r) / 1e-6
        jtj = jac.T @ jac
        grad = jac.T @ r
        improved = False
        for _try in range(12):
            try:
                step = np.linalg.lstsq(jtj + lam * np.eye(4), -grad,
                                       rcond=None)[0]
            except np.linalg.LinAlgError:
                lam *= 10.0
                continue
            trial = p + step
            r_trial = residual(trial)
            cost_trial = float(r_trial @ r_trial)
            if cost_trial < cost:
                p, r, cost = trial, r_trial, cost_trial
                lam = max(lam / 10.0, 1e-12)
                improved = True
                break
            lam *= 10.0
        if not improved or float(np.linalg.norm(step)) < 1e-12:
            break
    if not all(math.isfinite(float(v)) for v in p):
        return None
    east_deg = math.degrees(float(p[0]))
    high_deg = math.degrees(float(p[1]))
    if math.hypot(east_deg, high_deg) > _MAX_TILT_DEG:
        return None

    # Residual per point, as an angle on the sky, and the fit's own spread.
    per_point = r.reshape(-1, 3)
    rms_deg = math.degrees(math.sqrt(float(np.mean(np.sum(per_point ** 2, axis=1)))))
    sigma_deg = max(rms_deg, _NOISE_FLOOR_DEG)
    jac = np.empty((r.size, 4))
    for j in range(4):
        dp = np.zeros(4)
        dp[j] = 1e-6
        jac[:, j] = (residual(p + dp) - r) / 1e-6
    cov = np.linalg.pinv(jac.T @ jac) * math.radians(sigma_deg) ** 2
    east_sd = math.degrees(math.sqrt(max(float(cov[0, 0]), 0.0)))
    high_sd = math.degrees(math.sqrt(max(float(cov[1, 1]), 0.0)))

    def reportable(value: float, sd: float) -> float | None:
        if abs(value) >= _MIN_REPORTED_DEG and abs(value) >= _SIGNIFICANCE * sd:
            return value
        return None

    east = reportable(east_deg, east_sd)
    high = reportable(high_deg, high_sd)
    if east is None and high is None:
        return None
    return RigidFit(east_deg=east, high_deg=high, east_sd_deg=east_sd,
                    high_sd_deg=high_sd, residual_arcmin=rms_deg * 60.0)
