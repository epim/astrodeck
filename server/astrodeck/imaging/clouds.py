# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Image-based cloud detection.

A cloudy frame loses its *bright* stars. Cloud cover scatters and blocks
starlight, so the frame's peak-to-noise contrast flattens and the population of
genuinely bright point sources collapses: under clear sky the brightest stars
stand tens to hundreds of sigma above the background; under cloud the brightest
thing in the frame is a handful of sigma up. This module scores a single linear
frame for cloud cover from those two robust signals.

Why *bright*-star count, not raw star count: on a bright, noisy cloudy frame the
plain k-sigma detector happily returns a hundred "stars" that are really 5-6
sigma noise peaks (verified on real cloud: 158 detections, none above 6 sigma,
median HFR bloated to ~5.5px). Counting those reads "clear" when the sky is
solid cloud. Requiring a star's *peak* to stand well above the noise
(``bright_sigma``) rejects the noise peaks — a real star clears it by a wide
margin, a noise peak never does.

This is an *image-derived* signal, complementary to the forecast-based cloud
cover in ``weather.py`` (Open-Meteo ``cloud_cover``): it looks at the sky the
camera actually sees.

Caveats — a single reading is advisory:
  * Assumes a reasonable exposure and roughly focused optics; a very short sub
    or a badly defocused frame also lacks bright tight stars.
  * The clear-reference thresholds are a per-rig calibration (aperture, focal
    length, sky). Prefer a trend across frames over one frame's verdict.
  * A bright *moonlit* cloud deck is still starless, so it reads cloudy — the
    operationally correct answer for imaging.

A frame is not always one sky (#1145). A tree line, a roof or a wall puts a
second population in it: a smooth dark region with a sharp edge, the stars on
the other side only. Every whole-frame statistic (a median, a MAD, a 99.9th
percentile) then describes neither region, and the frame reads clear or cloudy
depending on how much of it the foreground covers. ``stars.find_obstruction``
reads the frame in blocks and says which are behind something; ``cloud_score``
then judges only the rest and says so
(``CloudResult.obstructed``). The frame class that names the obstruction
(``frame_class.OBSTRUCTED``) is that same test.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .stars import (Obstruction, Star, detect_stars, find_obstruction,
                    median_and_mad)


class _NotSearched:
    """The type of ``NOT_SEARCHED``."""


#: ``cloud_score``'s ``obstruction`` default: the caller has not looked for
#: one, so ``cloud_score`` does. ``None`` is the other answer, "looked, found
#: none", and must not be searched for again.
NOT_SEARCHED = _NotSearched()


@dataclass
class CloudResult:
    """Per-frame cloud verdict plus the raw metrics behind it.

    ``score`` is a smooth 0.0 (clear) .. 1.0 (fully clouded) blend; ``cloudy``
    is ``score >= threshold``. The raw fields are kept so a caller (or a human
    reading the preview payload) can see *why* and recalibrate for their rig.
    """
    cloudy: bool
    score: float              # 0.0 clear .. 1.0 fully clouded
    bright_stars: int         # stars whose peak stands >= bright_sigma over noise
    bright_density: float     # bright stars per megapixel
    contrast: float           # (bright percentile - background) / noise, "x noise"
    reason: str
    #: Something in the foreground blocks part of the view (``find_obstruction``).
    #: Then every figure above describes the lit blocks only, and
    #: ``lit_fraction`` is the share of the frame they are.
    obstructed: bool = False
    lit_fraction: float = 1.0

    def to_dict(self) -> dict:
        d = {
            "cloudy": self.cloudy,
            "score": round(self.score, 3),
            "bright_stars": int(self.bright_stars),
            "bright_density": round(self.bright_density, 2),
            "contrast": round(self.contrast, 1),
            "reason": self.reason,
        }
        if self.obstructed:
            # Additive, and absent from the payload of an unobstructed frame,
            # so every reader of the dict as it was reads it unchanged.
            d["obstructed"] = True
            d["lit_fraction"] = round(self.lit_fraction, 2)
        return d


def _background(img: np.ndarray) -> tuple[float, float]:
    """Robust background (median) and noise (MAD*1.4826), matching detect_stars."""
    bg = float(np.median(img))
    noise = float(np.median(np.abs(img - bg))) * 1.4826
    if noise <= 0:
        noise = max(1.0, float(img.std()))
    return bg, noise


def frame_contrast(data: np.ndarray) -> float:
    """Peak-to-noise contrast: how far the brightest real signal stands above
    the background noise, in units of noise sigma.

    Uses a high percentile (99.9th) rather than ``max`` for the peak so a single
    hot pixel cannot masquerade as a bright star. Clear sky → tens to hundreds;
    cloud → a few.
    """
    img = data.astype(np.float64)
    bg, noise = _background(img)
    p_high = float(np.percentile(img, 99.9))
    return (p_high - bg) / noise


#: THE CALIBRATION SET behind ``cloud_score``'s two clear references, measured
#: on this project's 26 MP rig on 2026-08-15: one frame through every slot of
#: the filter wheel, same field, same night, including slot 7 which carries no
#: glass and is therefore a guaranteed-black control.
#:
#:     filter   bright stars   contrast   truth
#:     L            200          67x      clear sky
#:     R            200          54x      clear sky
#:     G            200          34x      clear sky
#:     B            200          33x      clear sky
#:     S            200          22x      clear sky
#:     Ha           200          18x      clear sky
#:     Oiii         200          19x      clear sky
#:     Dark          29          14x      NO LIGHT AT ALL
#:
#: Every real frame saturates the detector's 200-star cap; the blind one sits at
#: 29, which is its hot-pixel floor. The references sit in that gap with room on
#: both sides: at 4.0/MP and 25x, the faintest real frame (Ha) scores 0.13 and
#: every black frame scores 0.59-0.67, against a 0.5 threshold.
#:
#: A genuinely CLOUDED frame lands below the black one, not above it - the
#: 2026-08-13 log records "cloudy: 5 bright stars" - so raising these bars moves
#: cloud further into "cloudy", never towards clear.
CALIBRATION_NOTE = "2026-08-15, 26 MP, 8-slot wheel sweep incl. a blanked slot"


def cloud_score(
    data: np.ndarray,
    *,
    stars: list[Star] | None = None,
    obstruction: Obstruction | None | _NotSearched = NOT_SEARCHED,
    bright_sigma: float = 8.0,
    clear_bright_density: float = 4.0,
    clear_contrast: float = 25.0,
    star_weight: float = 0.55,
    threshold: float = 0.5,
) -> CloudResult:
    """Score a single linear frame for cloud cover.

    Args:
        data: 2D linear image (uint16/float). Must be linear — a stretched frame
            breaks the contrast metric.
        stars: pre-detected stars if the caller already ran ``detect_stars`` (the
            capture path has them); ``None`` detects here. Peaks are inspected,
            so the ``Star`` objects are needed (not just a count).
        obstruction: what ``find_obstruction(data, stars)`` returned, when the
            caller has already searched (the preview does, for its own
            readouts): an ``Obstruction``, or ``None`` for "searched, none
            found". ``NOT_SEARCHED`` (the default) searches here. Handing it
            over saves the block statistics pass and, on an obstructed frame,
            a second block-by-block detection: the lit stars are the
            obstruction's own.
        bright_sigma: a star counts as "bright" when its peak stands at least
            this many noise-sigma above background. Noise peaks sit ~5-6 sigma;
            real stars clear this by a wide margin.
        clear_bright_density: bright stars per megapixel at/above which the star
            signal is fully clear. Per-rig calibration knob, and the defaults
            here were WRONG for a large sensor until 2026-08-15: at 0.5/MP a
            26 MP frame reaches "fully clear" on 13 bright detections, and a
            frame with NO LIGHT IN IT yields 29 hot-pixel detections (1.11/MP,
            more than twice the bar). Both sub-signals therefore saturated to
            clear on a black frame, which is how a blind probe released a cloud
            hold on 2026-08-13.
        clear_contrast: peak-to-noise contrast at/above which the contrast signal
            is fully clear. Raised with the density for the same reason: a black
            frame's noise is tiny, so its hot pixels stand 10-14x above it and
            cleared the old 12.0 bar.
        star_weight: blend weight on the bright-star signal vs contrast (0..1).
        threshold: ``score`` at/above which ``cloudy`` is True.

    Returns:
        CloudResult with the boolean verdict, blended score and raw metrics.
        When part of the frame is behind an obstruction (``find_obstruction``)
        the verdict and every metric describe the rest, ``obstructed`` is True
        and ``lit_fraction`` says how much of the frame that is.
    """
    img = data.astype(np.float64)

    if stars is None:
        stars = detect_stars(data)
    # THE SKY THE CAMERA SEES. Blocks behind a foreground obstruction are
    # neither clear nor cloudy, and a background, noise, star density and
    # contrast measured over them and the sky together describe neither
    # (#1145); so they are left out, and the result says so.
    if isinstance(obstruction, _NotSearched):
        obstruction = find_obstruction(data, stars)
    if obstruction is None:
        sky = img
        # ``_background`` of the whole frame, read from the histogram when the
        # frame is 16-bit: the same two numbers, exactly, in half the time.
        bg, mad = median_and_mad(data)
        noise = mad * 1.4826
        if noise <= 0:
            noise = max(1.0, float(img.std()))
    else:
        sky = obstruction.lit_pixels(img)
        bg, noise = _background(sky)
        # The stars handed in, or found, were measured against the whole
        # frame's median and MAD, which are wrong behind a tree: the faint
        # stars of the lit side are missing and the edge has false ones.
        stars = obstruction.lit_stars
    bright = sum(1 for s in stars if (s.peak - bg) / noise >= bright_sigma)

    megapixels = max(sky.size / 1_000_000.0, 1e-6)
    bright_density = bright / megapixels
    p_high = float(np.percentile(sky, 99.9))
    contrast = (p_high - bg) / noise

    # Each sub-signal saturates to 1.0 (fully cloudy) as it drops to zero and to
    # 0.0 (clear) once it reaches its clear reference.
    s_stars = float(np.clip(1.0 - bright_density / clear_bright_density, 0.0, 1.0))
    s_contrast = float(np.clip(1.0 - contrast / clear_contrast, 0.0, 1.0))
    score = star_weight * s_stars + (1.0 - star_weight) * s_contrast
    cloudy = score >= threshold

    if cloudy:
        bits = []
        if s_stars > 0.5:
            bits.append(f"{bright} bright stars")
        if s_contrast > 0.5:
            bits.append(f"low contrast ({contrast:.0f}x noise)")
        reason = "cloudy: " + (", ".join(bits) if bits else f"score {score:.2f}")
    else:
        reason = f"clear ({bright} bright stars, {contrast:.0f}x noise)"
    lit_fraction = sky.size / img.size
    if obstruction is not None:
        reason += (f"; {100 * (1.0 - lit_fraction):.0f}% of the frame is "
                   f"obstructed and was not measured")

    return CloudResult(
        cloudy=cloudy,
        score=score,
        bright_stars=int(bright),
        bright_density=bright_density,
        contrast=contrast,
        reason=reason,
        obstructed=obstruction is not None,
        lit_fraction=lit_fraction,
    )
