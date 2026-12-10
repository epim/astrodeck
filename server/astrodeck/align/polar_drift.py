# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A coarse polar-alignment estimate, in words, from two solves of one field
taken a known time apart while the mount tracked (#1448).

THE GEOMETRY. A mount whose polar axis is off the pole by ``e`` radians moves
the field it tracks by at most ``e`` times the sidereal rate: the drift of the
solved centre is ``e * 15.04 arcmin per minute`` times a factor of at most one
that depends on where the field is. So ``drift / 15.04`` is a LOWER bound on
the misalignment, whatever the field. A field that drifts 100 arcsec a minute
bounds the error at about six degrees; the 2026-12-07 resume measured 55 to 141
arcsec a minute on a mount fitted afterwards at about seven degrees off.

WORDS ONLY. The answer is one of a few phrases, never a number and never a
direction. The inputs are the angular separation between two solved centres and
the seconds between them: no altitude, azimuth or absolute coordinate enters
or leaves, and a polar error magnitude alone says nothing of where the site is.

WHAT IT DOES NOT DO. It does not know the mount was tracking over the interval,
that nothing was synced or slewed between the two solves, or that the drift was
not cable drag or flexure; the caller owns those. It never touches a device.
"""
from __future__ import annotations

import math

#: Sidereal rate in arcminutes of angle per minute of time.
SIDEREAL_ARCMIN_PER_MIN = 15.0410686

#: Shortest and longest interval the estimate is made over. Below a minute the
#: drift is inside the solve's own noise; past an hour flexure and refraction
#: are as large as a small polar error.
MIN_INTERVAL_S = 60.0
MAX_INTERVAL_S = 3600.0

#: ``(lower bound in degrees, words)``, widest first. The words say "at least",
#: because the drift bounds the error from below.
_BANDS = (
    (5.0, "the polar axis looks to be at least several degrees off the pole"),
    (2.0, "the polar axis looks to be at least a couple of degrees off the "
          "pole"),
    (0.5, "the polar axis looks to be at least about a degree off the pole"),
)


def separation_arcmin(ra1_hours: float, dec1_deg: float,
                      ra2_hours: float, dec2_deg: float) -> float:
    """Great-circle separation of two solved centres, in arcminutes."""
    ra1, ra2 = math.radians(ra1_hours * 15.0), math.radians(ra2_hours * 15.0)
    d1, d2 = math.radians(dec1_deg), math.radians(dec2_deg)
    h = (math.sin((d2 - d1) / 2.0) ** 2
         + math.cos(d1) * math.cos(d2) * math.sin((ra2 - ra1) / 2.0) ** 2)
    return math.degrees(2.0 * math.asin(min(1.0, math.sqrt(h)))) * 60.0


def polar_error_lower_bound_deg(separation_arcmin_: float,
                                interval_s: float) -> float | None:
    """The lower bound, in degrees, on the polar misalignment implied by a
    field that moved ``separation_arcmin_`` in ``interval_s`` seconds of
    tracking; None when the inputs cannot say (not finite, negative, or an
    interval outside ``MIN_INTERVAL_S`` .. ``MAX_INTERVAL_S``)."""
    try:
        sep, dt = float(separation_arcmin_), float(interval_s)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(sep) and math.isfinite(dt)) or sep < 0:
        return None
    if not MIN_INTERVAL_S <= dt <= MAX_INTERVAL_S:
        return None
    return math.degrees(sep / (dt / 60.0) / SIDEREAL_ARCMIN_PER_MIN)


def polar_error_words(separation_arcmin_: float,
                      interval_s: float) -> str | None:
    """The estimate as words, or None when the drift implies less than about
    half a degree (nothing worth saying) or the inputs cannot say."""
    bound = polar_error_lower_bound_deg(separation_arcmin_, interval_s)
    if bound is None:
        return None
    for floor, words in _BANDS:
        if bound >= floor:
            return words
    return None
