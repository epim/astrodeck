# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Is this light as good as the run's own earlier lights? (#1467)

``imaging.clouds.cloud_score`` judges a frame against ABSOLUTE references (bright
stars per megapixel, peak contrast), and the detector behind it stops counting
at ``DEFAULT_MAX_STARS`` (200). Both facts hide a sky that is thickening:

* a rich field reads 200 stars, the cap, from clear sky down to a fraction of
  the light it started with, so the count (and the verdict built on it) does
  not move until most of the field is gone;
* a narrowband frame starts with fewer stars and a lower contrast than a
  broadband one, so a bar set to catch cloud on L would fail clear Ha, and a bar
  that clear Ha clears lets cloud through.

MEASURED, astrotown 2026-12-09 (#1467): sixteen narrowband lights shot over
fifteen minutes at 11 to 56 percent of their filter's earlier star content were
all accepted, and the first cloud verdict of the night came from the guider
losing its star.

So this judges a light against the run's OWN accepted lights of the same filter,
exposure and gain on the same target, which is what makes a few-star narrowband
field and a rich broadband one comparable: each is its own reference. It reads
two numbers a frame already carries (``info["star_flux_median"]`` and
``info["stars"]``) and needs no pixels:

* MEDIAN STAR FLUX is the signal on a rich field. The detector returns the
  brightest 200 stars, so under dimming the same stars stay in the set and
  their median flux falls with the transparency while the count sits on the cap.
* STAR COUNT is the signal on a sparse field. There the faintest detections
  drop out first, so the median flux of the survivors RISES (it moves the wrong
  way for cloud) and only the count falls.

CALIBRATION (synthetic, 2026-12-09; a power-law field rendered with Poisson
noise through the real ``detect_stars`` and ``grade_frame``, sky brightened as
transparency fell; the rig's own 199 frames are the check this has not had):

    rich field        transparency   count   median flux / clear
                          0.85        200        0.87
                          0.70        200        0.70
                          0.60        200        0.61
                          0.50        200        0.52
                          0.35        200        0.39
    sparse field          0.85         89        0.98     (count / clear 0.92)
                          0.70         64        1.04     (count / clear 0.66)
                          0.60         48        1.23     (count / clear 0.49)
                          0.50         31        1.49     (count / clear 0.32)

Six clear frames of the same field scatter by 1 percent (flux, rich) to 4
percent (count, sparse). The two bars below sit at a transparency of about 0.6
to 0.65, ten times the clear scatter away from the reference.

REPLAY, astrotown 2026-12-09 M37 lights (#1467, 255 real lights): the lowest
flux ratios of the clear sky were two G frames at 0.63 and 0.64 (a seeing dip,
stars 10 to 25 percent lower in peak, nothing else different), so 0.65 flagged
clear sky; the cloud frames ran 0.29 to 0.57. ``FLUX_LOW_FRACTION`` is therefore
0.60. A first Oiii light after the Ha to Oiii change read 0.58 with fatter
stars (focus not settled), which the bar alone cannot tell from cloud; the
settle rule below holds that one back.

NOT DONE, ON PURPOSE: excusing a flux drop by a rise in the frame's median HFR.
``star_flux_median`` is the INTEGRATED flux in a box, not a peak, so a 1/HFR^2
scaling is not its physics, and the median HFR RISES under thin cloud (the
fainter stars measure larger): the excuse fought the very signal and cleared a
sustained run of 0.52 to 0.64 frames at the onset of the night's cloud.

SETTLE AFTER A CHANGE. The first light of a key that follows a run of lights of
a different key (a filter change, or a new exposure or target) is not judged:
the focus offset the change applied has not settled in it, and the reference it
would be held to belongs to a different optical state. The next frame of the
key is judged normally.

Pure: no clock, no device, no I/O. The engine owns one.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

#: A frame is LOW when its median star flux is under this share of the
#: reference. The rich-field signal; about transparency 0.6. Not 0.65: on the
#: 2026-12-09 M37 replay the two lowest clear-sky ratios were 0.63 and 0.64
#: (seeing), and the cloud frames ran 0.29 to 0.57.
FLUX_LOW_FRACTION = 0.60

#: ...or its star count is under this share of the reference, on a field whose
#: count the detector's cap does not hide. The sparse-field signal.
COUNT_LOW_FRACTION = 0.6

#: Accepted frames of one key kept as the reference's window.
WINDOW = 24

#: A key needs this many accepted frames before it judges anything. The first
#: frames of a filter are the baseline, never its verdict.
MIN_WINDOW = 4

#: The reference is this percentile of the window, not its median: a median
#: follows a slow decline down (the frames the verdict missed become the
#: baseline), a high percentile stays at the sky the run started with. Clear
#: scatter is a few percent, so 75 does not make a clear frame look low.
REFERENCE_PERCENTILE = 75.0

#: A change of key only exempts a first light when the key before it was seen
#: for at least this many lights in a row, so that filters interleaved one frame
#: at a time (every frame is "after a change") do not switch the gate off.
SETTLE_AFTER_RUN = 2

#: Fewer reference stars than this and the median flux is the median of a
#: handful: not a reading.
MIN_FLUX_STARS = 10

#: The count rule needs at least this many reference stars (a count of 30
#: scatters by about 5 on Poisson alone, and the 0.6 bar is 12 below it)...
MIN_COUNT_STARS = 30

#: ...and fewer than this many: near ``DEFAULT_MAX_STARS`` the count is the
#: cap, not the field, and only the flux can say.
COUNT_CAP_NEAR = 150


@dataclass(frozen=True)
class TransparencyVerdict:
    """One frame against its reference. ``low`` is the whole answer; the ratios
    and ``reason`` say why (a ratio is None when that signal did not apply)."""
    low: bool
    flux_ratio: float | None
    count_ratio: float | None
    reason: str


@dataclass
class TransparencyBaseline:
    """The accepted frames' star flux and count, per key; judges a new frame."""

    window: int = WINDOW
    _flux: dict = field(default_factory=dict, repr=False)
    _count: dict = field(default_factory=dict, repr=False)
    #: The key of the last light folded in by ``add``, and how many in a row.
    _last_key: object = field(default=None, repr=False)
    _run: int = field(default=0, repr=False)

    def reset(self) -> None:
        self._flux.clear()
        self._count.clear()
        self._last_key = None
        self._run = 0

    @staticmethod
    def _reading(info: dict | None) -> tuple[int, float | None] | None:
        """``(star count, median star flux or None)`` of a frame, or None when
        nobody measured it. A frame with no ``cloud`` block was not judged
        (a stretched frame, a blackout slot): that is not a frame with no
        stars, and it must not read as one."""
        if not isinstance(info, dict) or not isinstance(info.get("cloud"), dict):
            return None
        count = info.get("stars")
        flux = info.get("star_flux_median")
        return (int(count) if isinstance(count, (int, float)) else 0,
                float(flux) if isinstance(flux, (int, float)) and flux > 0
                else None)

    def judge(self, key, info: dict | None) -> TransparencyVerdict | None:
        """The frame's verdict against ``key``'s reference, or None when it
        cannot be judged (no reading, fewer than ``MIN_WINDOW`` frames behind
        the key). Reads only: the frame joins the reference through ``add``,
        and only once it is accepted."""
        if key is None:
            return None
        reading = self._reading(info)
        flux_win = self._flux.get(key, [])
        count_win = self._count.get(key, [])
        if reading is None or len(count_win) < MIN_WINDOW:
            return None
        if (self._last_key is not None and key != self._last_key
                and self._run >= SETTLE_AFTER_RUN):
            # First light after a run of another key: not judged (see module
            # docstring). ``add`` moves ``_last_key``, so the next one is.
            return None
        count, flux = reading
        ref_count = float(np.percentile(count_win, REFERENCE_PERCENTILE))
        flux_ratio: float | None = None
        if (flux is not None and ref_count >= MIN_FLUX_STARS
                and len(flux_win) >= MIN_WINDOW):
            ref_flux = float(np.percentile(flux_win, REFERENCE_PERCENTILE))
            if ref_flux > 0:
                flux_ratio = flux / ref_flux
        count_ratio: float | None = None
        if MIN_COUNT_STARS <= ref_count < COUNT_CAP_NEAR:
            count_ratio = count / ref_count
        bits = []
        if flux_ratio is not None and flux_ratio < FLUX_LOW_FRACTION:
            bits.append(f"median star flux {flux_ratio:.0%} of the baseline")
        if count_ratio is not None and count_ratio < COUNT_LOW_FRACTION:
            bits.append(f"{count} stars against a baseline of {ref_count:.0f}")
        if not bits:
            return TransparencyVerdict(False, flux_ratio, count_ratio, "")
        return TransparencyVerdict(
            True, flux_ratio, count_ratio,
            "transparency low against this filter's own earlier frames: "
            + ", ".join(bits))

    def add(self, key, info: dict | None) -> None:
        """Fold an ACCEPTED frame into ``key``'s reference. A rejected frame
        must never drift it: the reference is the sky the run was accepting."""
        if key is None:
            return
        reading = self._reading(info)
        if reading is None:
            return
        count, flux = reading
        self._run = self._run + 1 if key == self._last_key else 1
        self._last_key = key
        counts = self._count.setdefault(key, [])
        counts.append(float(count))
        del counts[:-self.window]
        if flux is not None:
            fluxes = self._flux.setdefault(key, [])
            fluxes.append(flux)
            del fluxes[:-self.window]
