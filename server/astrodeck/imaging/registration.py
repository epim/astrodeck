# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Star-pattern registration: the translation between two star fields.

Live stacking v1 anchored on the single brightest star. That fails in three
ways a live stack notices within minutes:

  * the brightest star saturates and its centroid wanders inside the flat top;
  * two stars of similar flux swap rank between frames, so the "anchor" jumps
    to a different star and the whole stack shifts by their separation;
  * the anchor drifts out of frame or is lost to a passing cloud, and the next
    frame re-anchors on something else entirely.

This module matches a CONSTELLATION instead. Every (reference, current) star
pair proposes a candidate translation; the candidate with the most independent
support wins, and the winner is refined to sub-pixel precision by averaging its
supporters' residuals. A wrong pair proposes a translation no other pair agrees
with, so it gets one vote and loses.

Pure and dependency-light on purpose (numpy only, no scipy): it runs inside the
capture path on every sub.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .stars import Star

#: How many of the brightest stars take part in the vote. The cost is O(K^2)
#: candidates x O(K) support checks; at 12 that is ~1.7k distance tests, which
#: is nothing next to the detection pass that produced the stars.
DEFAULT_MAX_STARS = 12
#: How close a predicted position must land to count as support (pixels). Wide
#: enough to tolerate field rotation across a short sub and centroid noise on
#: faint stars, tight enough that two different stars rarely both qualify.
DEFAULT_TOLERANCE_PX = 2.5
#: Fewest supporting pairs for a translation to be believed. Two points can be
#: coincidence; three agreeing across the field is a pattern.
DEFAULT_MIN_SUPPORT = 3
#: Fewest detections on one straight line for the line to be a trail and not a
#: constellation. A satellite, an aircraft or a bleed column produces a peak
#: every suppression radius along its length; six stars of a field that agree
#: on one line to within `TRAIL_LINE_TOL_PX` are not a field.
TRAIL_MIN_RUN = 6
#: How far (px, perpendicular) a detection may sit from a trail's line and
#: still be one of its peaks. Trail peaks sit within a pixel of the row; a
#: bent or noisy trail is looser than a ruler.
TRAIL_LINE_TOL_PX = 1.5
#: A pair of detections defines a candidate line only if they are at least this
#: far apart (px): closer, and the line through them is set by centroid noise.
TRAIL_MIN_PAIR_PX = 10.0
#: How many of the brightest detections (by flux) are searched for lines. A
#: trail that crowds the K brightest is in this pool by definition; the search
#: is O(pool^3) in numpy, so it is bounded.
TRAIL_POOL = 48
#: Most separate trails removed from one frame.
TRAIL_MAX_LINES = 3


@dataclass(frozen=True)
class Registration:
    """The measured translation from the reference field to the current one."""
    dx: float
    dy: float
    #: how many star pairs agreed with this translation
    support: int
    #: RMS residual of the supporting pairs (px) — how tight the agreement was
    rms: float

    @property
    def shift(self) -> tuple[float, float]:
        return (self.dx, self.dy)


def brightest(stars: list[Star], n: int = DEFAULT_MAX_STARS) -> list[Star]:
    """The ``n`` highest-FLUX stars, brightest first.

    ``detect_stars`` appends in descending PEAK-pixel order, not flux order
    (stars.py), and a saturated star's peak is clipped — so peak order puts
    flat-topped blobs ahead of genuinely brighter stars. Select on flux.
    """
    return sorted(stars, key=lambda s: s.flux, reverse=True)[:max(0, int(n))]


def without_trails(stars: list[Star]) -> list[Star]:
    """``stars`` minus every detection that lies on a trail (#1450).

    A trail (satellite, aircraft, bleed column) is found as a straight line
    holding at least ``TRAIL_MIN_RUN`` of the ``TRAIL_POOL`` brightest
    detections. Everything within ``TRAIL_LINE_TOL_PX`` of that line, along the
    stretch the line's own peaks cover, is dropped, so a row of peaks never
    fills the K brightest and the field's real stars are what registration
    sees. The input order of the survivors is kept. A frame with no such line
    comes back as it came in."""
    if len(stars) < TRAIL_MIN_RUN:
        return stars
    keep = list(stars)
    for _ in range(TRAIL_MAX_LINES):
        pool = brightest(keep, TRAIL_POOL)
        if len(pool) < TRAIL_MIN_RUN:
            break
        found = _densest_line(pool)
        if found is None:
            break
        (x0, y0, ux, uy), t_lo, t_hi = found
        survivors = []
        for s in keep:
            t = (s.x - x0) * ux + (s.y - y0) * uy
            d = abs(-(s.x - x0) * uy + (s.y - y0) * ux)
            if d <= TRAIL_LINE_TOL_PX and t_lo <= t <= t_hi:
                continue
            survivors.append(s)
        if len(survivors) == len(keep):
            break
        keep = survivors
    if len(keep) == len(stars):
        return stars
    return keep


def _densest_line(pool: list[Star]):
    """The straight line through the most of ``pool`` (within
    ``TRAIL_LINE_TOL_PX``), as ``((x0, y0, ux, uy), t_lo, t_hi)`` with the
    stretch of the line its members cover, or None when no line holds
    ``TRAIL_MIN_RUN`` of them. Ties go to the pair met first in ``pool``'s
    (flux, descending) order, so the answer is a function of the data."""
    xs = np.array([s.x for s in pool], dtype=np.float64)
    ys = np.array([s.y for s in pool], dtype=np.float64)
    n = len(pool)
    best_count = 0
    best = None
    for i in range(n - 1):
        dx = xs[i + 1:] - xs[i]
        dy = ys[i + 1:] - ys[i]
        length = np.hypot(dx, dy)
        for jj in np.nonzero(length >= TRAIL_MIN_PAIR_PX)[0]:
            ux, uy = dx[jj] / length[jj], dy[jj] / length[jj]
            d = np.abs(-(xs - xs[i]) * uy + (ys - ys[i]) * ux)
            members = d <= TRAIL_LINE_TOL_PX
            count = int(members.sum())
            if count > best_count:
                best_count = count
                best = (xs[i], ys[i], ux, uy, members)
    if best is None or best_count < TRAIL_MIN_RUN:
        return None
    x0, y0, ux, uy, members = best
    t = (xs[members] - x0) * ux + (ys[members] - y0) * uy
    return (float(x0), float(y0), float(ux), float(uy)), float(t.min()) - TRAIL_LINE_TOL_PX, \
        float(t.max()) + TRAIL_LINE_TOL_PX


def register(ref: list[Star], cur: list[Star], *,
             max_stars: int = DEFAULT_MAX_STARS,
             tolerance_px: float = DEFAULT_TOLERANCE_PX,
             min_support: int = DEFAULT_MIN_SUPPORT,
             max_shift_px: float | None = None) -> Registration | None:
    """Translation taking ``ref`` onto ``cur``, or None when there is no
    agreement worth trusting.

    Returning None is a first-class answer: it means "this sub cannot be placed
    on the stack", which is exactly the right response to a cloud, a cable snag,
    or a frame full of hot pixels. The caller rejects the sub rather than
    stacking it at a guessed offset.

    ``max_shift_px`` optionally rejects a translation larger than the caller is
    willing to believe (a real slew, not drift), before the support test.

    A failed first pass ESCALATES the candidate pool before giving up. Taking
    the K brightest assumes the K brightest detections are stars, and one
    saturated satellite trail breaks that assumption completely: the detector
    reports a long row of bright local maxima, they fill the top K, and the real
    constellation never gets considered. Failure is exactly the signal that the
    pool was not representative, so widening it costs nothing on the happy path.

    That escalation is not enough when the trail is longer than the widened
    pool: a row of peaks one suppression radius apart can hold 24 or more of
    them, and with a ramp of brightness no tie-order helps. So the peaks that
    lie on a line (`without_trails`) are taken out of both lists first, and the
    vote is held among what is left (#1450).
    """
    ref = without_trails(ref)
    cur = without_trails(cur)
    for k in (max_stars, max_stars * 2):
        got = _register_at(ref, cur, k, tolerance_px, min_support, max_shift_px)
        if got is not None:
            return got
        if k >= len(ref) and k >= len(cur):
            break        # already considering every star; a wider net is the same net
    return None


def _register_at(ref: list[Star], cur: list[Star], max_stars: int,
                 tolerance_px: float, min_support: int,
                 max_shift_px: float | None) -> Registration | None:
    r = brightest(ref, max_stars)
    c = brightest(cur, max_stars)
    if len(r) < min_support or len(c) < min_support:
        return None

    tol2 = float(tolerance_px) ** 2
    best: Registration | None = None

    for a in r:
        for b in c:
            dx = b.x - a.x
            dy = b.y - a.y
            if max_shift_px is not None and (dx * dx + dy * dy) > max_shift_px ** 2:
                continue
            # How many OTHER reference stars land on a current star under this
            # translation? Each reference star may only be claimed once, and by
            # its nearest candidate, so a dense clump cannot inflate the vote.
            support = 0
            sum_ex = sum_ey = sum_sq = 0.0
            for s in r:
                px, py = s.x + dx, s.y + dy
                nearest = None
                nd2 = tol2
                for t in c:
                    d2 = (t.x - px) ** 2 + (t.y - py) ** 2
                    if d2 <= nd2:
                        nd2 = d2
                        nearest = t
                if nearest is None:
                    continue
                support += 1
                sum_ex += nearest.x - px
                sum_ey += nearest.y - py
                sum_sq += nd2
            if support < min_support:
                continue
            # Refine: the mean residual of the supporters IS the sub-pixel
            # correction to the integer-ish candidate this pair proposed.
            rdx = dx + sum_ex / support
            rdy = dy + sum_ey / support
            rms = (sum_sq / support) ** 0.5
            cand = Registration(rdx, rdy, support, rms)
            # More support wins; ties break on the tighter fit.
            if best is None or (cand.support, -cand.rms) > (best.support, -best.rms):
                best = cand

    return best
