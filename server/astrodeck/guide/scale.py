# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The guide scale a profile's guide optics give a guider that reports pixels
(#1284), and the readout that says whether one exists.

The pair is ``Optics.guide_focal_length_mm`` and ``Optics.guide_pixel_size_um``
(unbinned), read through ``profiles.resolve_optics`` so the layer that actually
runs wins whole. Only the PHD2 guider consults it, and only when PHD2 reports no
scale of its own and reports its camera binning: the native guider reads its
pixel pitch from its own camera, and a NINA guider's binning cannot be known.

The conversion is never applied here. A guider multiplies a raw pixel sample by
the scale once, where it stamps the sample; ``guide.base.rms_total_arcsec``
refuses to convert a figure that is already in arcsec. This module only answers
"what is the scale, and is it believable".
"""
from __future__ import annotations

import math

from ..config import ARCSEC_PER_RAD
from ..events import bus

#: A derived scale outside this band is refused. Lower bound: the smallest
#: image scale any real guide train has, 2.0 um on a 4000 mm OAG, rounded down
#: (the same figure and reasoning as ``sequence.policy.MIN_GUIDE_SCALE_ARCSEC_PX``,
#: which this module cannot import without a cycle; a test pins the two equal).
#: Upper bound: a 50 mm finder with a 9.6 um camera binned 4 is 159 arcsec/px
#: and is not a guiding setup; 100 admits every real combination.
PLAUSIBLE_SCALE_MIN_ARCSEC_PX = 0.1
PLAUSIBLE_SCALE_MAX_ARCSEC_PX = 100.0

#: A derived scale and a guider's own report agree when they are within this
#: fraction. Pixel pitch rounding (3.75 against 3.76) is 0.3 percent and a
#: stated focal length is good to about 1 percent, so 10 percent passes honest
#: rounding while a binning slip (2x, 4x), a unit slip or a typo exceeds it.
DISAGREEMENT_FRACTION = 0.10


def _positive(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) and v > 0 else None


def derive_scale_arcsec_px(focal_mm: object, pixel_um: object,
                           binning: object) -> float | None:
    """``206.265 * pixel_um * binning / focal_mm`` in arcsec per (binned) pixel,
    or None when an input is not a positive number or ``binning`` is not a whole
    number of at least 1. The band is NOT applied: see :func:`in_plausible_band`
    so the caller can say which of the two refused."""
    fl, px = _positive(focal_mm), _positive(pixel_um)
    if fl is None or px is None:
        return None
    if isinstance(binning, bool) or not isinstance(binning, int) or binning < 1:
        return None
    return ARCSEC_PER_RAD * px * binning / fl


def in_plausible_band(scale: float) -> bool:
    return (PLAUSIBLE_SCALE_MIN_ARCSEC_PX <= scale
            <= PLAUSIBLE_SCALE_MAX_ARCSEC_PX)


def scales_disagree(derived: float, reported: float) -> bool:
    """Do two arcsec/px scales differ by more than :data:`DISAGREEMENT_FRACTION`
    of the reported one?"""
    return abs(derived / reported - 1.0) > DISAGREEMENT_FRACTION


def profile_guide_optics() -> tuple[float | None, float | None]:
    """``(guide focal length mm, guide pixel size um)`` of the optics that run:
    the active profile's block when it has one, else the global block, read
    through ``profiles.resolve_optics`` and never the global block directly. Read from
    disk (the hub-free reader), so callers do it once, not per sample."""
    from ..profiles import active_profile, resolve_optics
    o = resolve_optics(active_profile())
    return o.guide_focal_length_mm, o.guide_pixel_size_um


def guide_scale_readout(optics: object, profile: object | None) -> dict:
    """The ``guide_scale`` block of ``/api/config``.

    ``known``: an arcsec/px scale will exist: a guide focal length and either a
    guide pixel size or a guide camera the profile assigns (a native guide
    camera supplies its own pitch once connected). ``missing``: which of
    ``guide_focal_length_mm`` and ``guide_pixel_size_um`` is absent, in that
    order, a pixel size never counted missing when the profile assigns a guide
    camera. ``applies``: False when the profile reaches its guider through NINA,
    whose binning cannot be known, so the pair does nothing there.

    Carries no number: the binning is unknown before a guider connects, and a
    scale shown at bin 1 would be wrong at bin 2. Carries no site value."""
    fl = _positive(getattr(optics, "guide_focal_length_mm", None))
    px = _positive(getattr(optics, "guide_pixel_size_um", None))
    devices = getattr(profile, "devices", None) or []
    camera_supplies_pixel = any(
        getattr(d, "role", None) == "guide_camera" for d in devices)
    missing = []
    if fl is None:
        missing.append("guide_focal_length_mm")
    if px is None and not camera_supplies_pixel:
        missing.append("guide_pixel_size_um")
    via_nina = profile is not None and (
        bool(getattr(profile, "nina_host", None))
        or getattr(profile, "primary_backend", "") == "nina")
    return {"known": not missing, "missing": missing, "applies": not via_nina}


def guide_scale_for(hub: object) -> dict | None:
    """:func:`guide_scale_readout` for the optics and profile that run on
    ``hub``, or None when it cannot be built. This hangs off ``/api/config``,
    the console's boot read, so a failure here is logged and the key left out
    rather than taking the config down with it."""
    from ..profiles import resolve_optics
    try:
        getter = getattr(hub, "_active_profile", None)
        profile = getter() if callable(getter) else None
        return guide_scale_readout(resolve_optics(profile), profile)
    except Exception as e:  # noqa: BLE001 - the boot read must survive
        bus.log("warning",
                f"could not resolve the guide scale readout: {type(e).__name__}",
                "config")
        return None
