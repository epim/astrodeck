# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Is the camera turning with no rotator command? A pure watch over the sky
angle every imaging-camera plate solve measures (#1333).

WHY. On 2026-11-11 the camera's plate-solved sky angle walked 5 degrees in an
hour and then 80 degrees in fifteen minutes while the rotator's mechanical
angle never changed, and every solve "calibrated" the rotator to the new
angle at info level (``sky_angle.note_solved_rotation``). Each solve moved
the stored offset by 0.02 to 0.4 degrees, so a comparison of one solve with
the previous one first saw the walk in a single 78.8 degree step. This module
compares every solve with an ANCHOR instead.

THE ANCHOR is the rotator's offset (mechanical angle minus solved sky angle)
and the solved angle at the last moment nothing could have turned the camera
against the rotator. It does NOT move on an ordinary solve: moving it each
time is exactly what the calibration does, and is how the walk was absorbed.
For every later observation made with the rotator at the anchor's mechanical
angle the drift is the distance between the offset the solve implies and the
anchor's, which is the change of the solved angle. The sign of the rotator
never enters: a change of the mechanical angle re-anchors.

THE EVENTS THAT LEGITIMATELY CHANGE THE ANGLE OR THE OFFSET, and what the
watch does with each:

* a rotator move (the rotate loop, the sign calibration, the self-test, a
  manual move between runs): the mechanical angle differs from the anchor's by
  more than ``MOVED_TOL_DEG``. The anchor is re-taken on that observation and
  nothing is said. The rotate loop's own follow check and the nightly
  self-test judge the move; this watch judges only the time with no move.
* a rotator move nothing here commanded (another program on the same device):
  the same re-anchor, with ONE warning (``Verdict.uncommanded_deg``), never a
  stop. ``Observation.command_at`` is when the hub last commanded a move.
* a meridian flip (pier side differs), or a pier side that cannot be read at
  one end while known at the other: re-anchor, nothing said. A change within
  ``HALF_TURN_GUARD_DEG`` of half a turn with the same pier side is a flip the
  pier cache missed: re-anchor, nothing said.
* a reconnect, a different rotator device: re-anchor. ``rebase`` forgets
  everything (the hub calls it at teardown).
* the operator's Sync to sky (source ``rotator sync``): re-anchor and clear a
  latched stop. The one operator action that does.
* the observing night changing: a latched stop expires, the anchor stays.
* a junk solve: one wild observation is a WARN, not a STOP, because a STOP
  needs ``STOP_CONFIRM_SOLVES`` consecutive observations over the limit.
* slews, dithers, filter changes, refocus, guiding: none turns a camera fixed
  to an equatorial mount.
* POLAR MISALIGNMENT, which does turn the solved angle of a field (section
  below), and so widens every limit by ``polar_allowance_deg``.

POLAR MISALIGNMENT (ruling R2). A camera fixed to an equatorial mount whose
polar axis is ``e`` off the pole sees the field's solved position angle differ
from the mount's own north by ``psi = e * sin(theta) / cos(dec)`` (small e;
theta the field's hour angle from the direction of the axis error), once a
sidereal day. Checked against a numeric rotation of the pole
(``scratch-14.1/polar_check.py``): the amplitude is ``e / cos(dec)`` and the
formula is within 2.4 percent of it. Between two solves of the same field
``dt`` apart the change is at most ``(e / cos(dec)) * 2 * |sin(dtheta / 2)|``
with ``dtheta = 15.041 deg/h * dt``, and between two different fields at most
``e / cos(dec_a) + e / cos(dec_b)``. ``e`` is ``POLAR_ERROR_ALLOWED_DEG``.
When the allowance itself reaches ``STOP_DRIFT_DEG`` the watch cannot tell a
turn from geometry, and that observation is NOT WATCHED.

NOT WATCHED. A guard that rides a measurement stops with it. Each state with
no measurement, and what is said:

* a rotator connected whose mechanical angle was unread at the exposure: the
  observation is skipped (``unwatched``), the anchor is untouched.
* NO ROTATOR at all (#1387): WATCHED, on the solved angle alone.
  ``Observation.no_rotator`` takes the mechanical angle as a constant (0), so
  the offset the solve implies moves exactly as the solved angle does. A camera
  fixed to a focuser can unscrew or be dragged by a cable as one on a rotator
  can. Everything above holds unchanged (anchor, pier side, polar allowance,
  warn then stop, latch). What clears a latched stop there is no "Sync rotator
  to sky": a later solve that agrees with the angle the watch held before the
  turn (within ``WARN_CLEAR_DEG`` plus the polar allowance) clears it and
  re-anchors, or the operator's acknowledgement (``acknowledge``). A rotator
  connected or removed between two solves is a different ``rotator_id``: a
  re-anchor.
* saved-frame solving off: only the centring, re-centre and rotate solves
  observe. The engine says so once per run.
* a solve that failed, was skipped, or was dropped: nothing arrives. The
  engine says so once per gap when at least ``STALE_FRAMES`` saved light
  frames of the run have completed since the newest observation was exposed
  AND at least ``STALE_OBSERVATION_S`` has passed since it
  (``Verdict.last_exposed_at``). Frames as well as seconds: a cloud hold, a
  pause or a long sub makes a long gap with nothing to solve.
* a pier side that cannot be read at exactly one of two observations
  (``Verdict.pier_unread``): the observation re-anchors, as a flip does, but
  the hub says once per observing night that the watch started again for that
  reason, because a mount whose pier side reads None on and off never lets
  the watch accumulate. A real flip (both sides known and different) is
  silent.
* a solve with no finite angle, no finite centre or no known rotation:
  skipped like the first.
* the first observation after a start, a reconnect, a pier change or a rotator
  move: an anchor, not a verdict.
* the allowance reaches ``STOP_DRIFT_DEG`` (close to the pole, or an anchor
  too old for the same-field bound): re-anchored silently, ``near_pole`` set,
  and the engine says once that the camera's angle is not watched for turning
  on this field.
* a rotator with no sky calibration, or no learned sign, IS watched: the
  watch reads the record's mechanical angle and the solved angle, never the
  stored offset.

The numbers are estimates unless a comment says measured. Each constant that
the owner may want to change says so.

Pure: no clock, no I/O, no bus. The hub feeds it (``Hub.note_sky_angle``) and
the engine reads its verdict at frame boundaries.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

#: How far the rotator's mechanical angle may differ between two observations
#: and still count as "did not move". The same number as
#: ``sky_angle.MOVED_TOL_DEG``; a test holds the two equal.
MOVED_TOL_DEG = 0.1

#: What a healthy, secured train's solved angle wanders by. ESTIMATE. Basis:
#: plate-solve rotation noise "a few hundredths of a degree" and the CAA
#: train's measured reversal loss of 0.1 to 0.2 degrees (``hub.py``,
#: ``ROTATOR_SIGN_MIN_DEG``, #594, 2026-09-29), summed and rounded up.
ANGLE_NOISE_FLOOR_DEG = 0.3

#: WARN at this much drift beyond the polar allowance: three times the noise
#: floor, and the issue's own number. The owner may change it.
WARN_DRIFT_DEG = 1.0

#: A WARN episode re-arms only after two consecutive observations under this
#: (plus the allowance), or at a re-anchor. Hysteresis so a drift sitting at
#: ``WARN_DRIFT_DEG`` does not warn every other solve.
WARN_CLEAR_DEG = 0.5

#: STOP at this much drift beyond the polar allowance, on
#: ``STOP_CONFIRM_SOLVES`` consecutive observations. The issue suggested 5
#: degrees. 3 was taken: on 2026-11-11 the eccentricity warnings began at
#: 22:56, when the drift from the lock was 3.5 degrees, so a stop at 5 fires
#: after trailing has begun (and, from the 21:52 row, only at the 23:14 spin),
#: while 3 is ten times the noise floor and fires at the 22:54 solve. The
#: owner may change it (reported to the owner with the table in the design).
#: A STOP ENDS IMAGING FOR THE NIGHT, not for one target: the engine raises it
#: at the top of every later target's setup while it is latched.
STOP_DRIFT_DEG = 3.0

#: One wild solve is not a verdict.
STOP_CONFIRM_SOLVES = 2

#: A change within this of half a turn, with the same pier side, is read as a
#: flip the pier cache missed, not as drift.
HALF_TURN_GUARD_DEG = 3.0

#: The longest the watch may go with no observation while light frames are
#: shot before the engine says it is not watching. ESTIMATE; basis: the
#: 2026-11-11 spin went from 5 to 80 degrees inside 15 minutes.
STALE_OBSERVATION_S = 900.0

#: ...AND this many saved light frames of the run must have completed since
#: the newest observation was exposed. The notice is about solves that did not
#: ARRIVE, so it counts frames as well as seconds: a healthy cadence never has
#: more than one or two completed frames whose solve has not landed (a frame's
#: solve lands during the NEXT exposure), while a hold, a pause or a long sub
#: makes a long gap in seconds with nothing to solve.
STALE_FRAMES = 3

#: The step between the last two observations that makes a frame's warning
#: name rotation: the noise floor, so noise cannot name it.
ROTATION_NAMED_STEP_DEG = ANGLE_NOISE_FLOOR_DEG

#: How old the newest observation may be and still name rotation in a frame's
#: warning (the same bound as the stale notice).
STEP_MAX_AGE_S = STALE_OBSERVATION_S

#: How far the polar axis may be off the pole for a healthy, aligned rig.
#: ESTIMATE, the coordinator's and the owner's to change. 0.25 deg is 15
#: arcmin: several times what a completed polar alignment leaves (the native
#: polar alignment calls itself done at 1 arcmin, ``polar/native.py``
#: ``_DONE_THRESHOLD_ARCMIN``; the configuration holds no tolerance of its
#: own), and a test holds this at or above that. Never a measured polar error
#: from the hub: a believable polar number is not evidence on this rig.
POLAR_ERROR_ALLOWED_DEG = 0.25

#: Two solve centres within this are the same field (dithers and re-centres).
SAME_FIELD_DEG = 2.0

#: The sky's rotation, degrees per hour.
SIDEREAL_DEG_PER_HOUR = 15.041

#: The locked-angle gate's bound before the polar term (ruling R3). ESTIMATE,
#: the coordinator's and the owner's to change. The rotate loop's 1 degree
#: (``RotatorConfig.tolerance_deg``) is where it stops turning, not where a
#: frame becomes unusable: frames at another angle still stack after a
#: rotation in processing. What a 5 degree rotation costs a stack: the share
#: of a 3:2 frame (w = 3, h = 2, area 6) that a copy rotated 5 degrees about
#: its centre no longer covers. Clipping the two rectangles gives an overlap of
#: 5.738, so 1 - 5.738 / 6 = 0.0437: about 4.4 percent of the area (1 degree
#: costs 0.9 percent, 3 degrees 2.7 percent, 6 degrees 5.2 percent).
ANGLE_GATE_DEG = 5.0

#: The gate does not judge a target whose bound reaches this (the geometry
#: alone would swamp it).
ANGLE_GATE_MAX_DEG = 45.0


def mod360(a: float) -> float:
    return a % 360.0


def angle_between(a: float, b: float) -> float:
    """Unsigned distance between two angles, in [0, 180]."""
    return abs(((a - b + 180.0) % 360.0) - 180.0)


def _finite(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _cos_dec(dec_deg: float) -> float:
    return math.cos(math.radians(dec_deg))


def centre_separation_deg(ra_a: float, dec_a: float,
                          ra_b: float, dec_b: float) -> float:
    """Angular separation of two field centres, degrees."""
    a1, d1 = math.radians(ra_a), math.radians(dec_a)
    a2, d2 = math.radians(ra_b), math.radians(dec_b)
    c = (math.sin(d1) * math.sin(d2)
         + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


@dataclass(frozen=True)
class Observation:
    """One plate solve of the imaging camera, as the watch takes it."""

    #: ``time.time()`` when the frame was exposed.
    exposed_at: float
    #: The solved sky angle, degrees (the record's ``pa_deg``).
    pa_deg: float
    #: The rotator's mechanical angle at the exposure; None when unread.
    mechanical_deg: float | None
    #: ``"east"`` / ``"west"`` / None.
    pier_side: str | None
    #: Identity of the rotator device object read (any hashable); None when
    #: there was none.
    rotator_id: Any
    #: The record's ``source`` word.
    source: str
    #: The solved field centre, degrees. Handed over as arguments; never part
    #: of the published record.
    ra_deg: float | None
    dec_deg: float | None
    #: ``time.time()`` when the hub last commanded a rotator move; None never.
    command_at: float | None = None
    #: The observing night key (a latched stop expires when it changes).
    night: str = ""
    #: True when the rig has NO rotator (#1387): the mechanical angle is a
    #: constant and ``mechanical_deg`` is not read.
    no_rotator: bool = False


def polar_allowance_deg(anchor: Observation, obs: Observation, *,
                        e_deg: float = POLAR_ERROR_ALLOWED_DEG) -> float:
    """How far a polar axis ``e_deg`` off the pole could have turned the
    solved angle between ``anchor`` and ``obs`` (module docstring). The
    time-scaled bound when the two centres are within ``SAME_FIELD_DEG``, the
    two-field bound otherwise. Infinite at the pole, and for a centre that is
    not finite (the caller never asks that)."""
    ra_a, dec_a = _finite(anchor.ra_deg), _finite(anchor.dec_deg)
    ra_b, dec_b = _finite(obs.ra_deg), _finite(obs.dec_deg)
    if None in (ra_a, dec_a, ra_b, dec_b):
        return math.inf
    ca, cb = _cos_dec(dec_a), _cos_dec(dec_b)
    if ca <= 1e-9 or cb <= 1e-9:
        return math.inf
    if centre_separation_deg(ra_a, dec_a, ra_b, dec_b) <= SAME_FIELD_DEG:
        hours = abs(obs.exposed_at - anchor.exposed_at) / 3600.0
        dtheta = math.radians(SIDEREAL_DEG_PER_HOUR * hours)
        return e_deg / ca * 2.0 * abs(math.sin(dtheta / 2.0))
    return e_deg / ca + e_deg / cb


def gate_bound_deg(dec_deg: Any, rotator_tolerance_deg: float) -> float | None:
    """The locked-angle gate's bound (ruling R3):
    ``max(ANGLE_GATE_DEG, tolerance) + 2 * POLAR_ERROR_ALLOWED_DEG / cos(dec)``
    with the target's own catalogue declination; None (not judged) for a
    declination that is not finite, a tolerance that is not, or a sum that
    reaches ``ANGLE_GATE_MAX_DEG``."""
    dec = _finite(dec_deg)
    tol = _finite(rotator_tolerance_deg)
    if dec is None or tol is None:
        return None
    c = _cos_dec(dec)
    if c <= 1e-9:
        return None
    bound = max(ANGLE_GATE_DEG, tol) + 2.0 * POLAR_ERROR_ALLOWED_DEG / c
    return bound if bound < ANGLE_GATE_MAX_DEG else None


@dataclass(frozen=True)
class Verdict:
    """What the watch concluded."""

    #: ``anchored`` (an anchor was taken, no verdict), ``ok``, ``warn``,
    #: ``stop`` (latched), ``unwatched`` (the observation could not be used).
    kind: str
    drift_deg: float = 0.0
    #: The polar allowance this observation was judged with.
    allowance_deg: float = 0.0
    #: Distance between the last two observations under one anchor.
    step_deg: float | None = None
    minutes: float = 0.0
    #: Why, in words, for ``unwatched`` and ``anchored``.
    reason: str = ""
    #: True on the observation that changed ``kind`` to ``warn`` or ``stop``,
    #: or raised the uncommanded warning or the near-pole notice.
    changed: bool = False
    episode: int = 0
    #: Set when the rotator's own angle changed with no command.
    uncommanded_deg: float | None = None
    #: Set when this observation was not watched because the polar allowance
    #: reached ``STOP_DRIFT_DEG``.
    near_pole: bool = False
    #: Set when this observation re-anchored because the pier side was None at
    #: exactly one of the two ends (not a flip: both sides known and different
    #: is silent).
    pier_unread: bool = False
    from_pa: float | None = None
    to_pa: float | None = None
    from_offset: float | None = None
    to_offset: float | None = None
    #: What a polar axis 1 degree off would have turned this field by over the
    #: same interval.
    polar_one_deg: float | None = None
    #: ``exposed_at`` of the newest observation the watch took.
    last_exposed_at: float | None = None
    #: The observing night the verdict was reached on.
    night: str = ""
    #: True when the watch ran on a rig with no rotator (the words change:
    #: there is no Sync rotator to sky to press).
    no_rotator: bool = False
    #: True on the observation that cleared a latched stop because the solve
    #: agrees with the angle held before the turn (no-rotator rigs only).
    cleared: bool = False


def _polar_clause(v: Verdict) -> str:
    if v.polar_one_deg is None or not math.isfinite(v.polar_one_deg):
        return ""
    return (f" A polar axis 1.0 deg off would have turned this field up to "
            f"{v.polar_one_deg:.1f} deg over the same time.")


def _span(minutes: float) -> str:
    """An elapsed time in words: seconds under a minute, else minutes."""
    return (f"{minutes * 60.0:.0f} s" if minutes < 1.0
            else f"{minutes:.0f} min")


def warn_words(v: Verdict) -> str:
    return (f"the camera's sky angle moved {v.drift_deg:.1f} deg in "
            f"{_span(v.minutes)} while the rotator held its angle and none "
            f"was commanded: something is turning the camera."
            f"{_polar_clause(v)} The run goes on; check the train.")


def stop_words(v: Verdict) -> str:
    if v.no_rotator:
        return (f"the camera turned {v.drift_deg:.1f} deg in "
                f"{_span(v.minutes)}: its sky angle went PA "
                f"{v.from_pa:.1f} -> {v.to_pa:.1f} and this rig has no "
                f"rotator to explain it.{_polar_clause(v)} Imaging is "
                f"stopped for tonight and the mount's tracking is stopped; a "
                f"joint in the train may be unscrewing or a cable dragging. "
                f"Check the camera, its coupling and the cable, then put the "
                f"camera back at its angle and take a solve (one that "
                f"agrees with the angle it held clears the stop), or "
                f"acknowledge the stop.")
    return (f"the camera turned {v.drift_deg:.1f} deg in {_span(v.minutes)} "
            f"with no rotator command: its sky angle went PA "
            f"{v.from_pa:.1f} -> {v.to_pa:.1f} while the rotator held its "
            f"angle (offset {v.from_offset:.1f} -> {v.to_offset:.1f})."
            f"{_polar_clause(v)} Imaging is stopped for tonight and the "
            f"mount's tracking is stopped; a joint in "
            f"the train may be unscrewing or a cable dragging. Check the "
            f"camera, its coupling to the rotator and the cable, then press "
            f"Sync rotator to sky.")


def uncommanded_words(v: Verdict) -> str:
    return (f"the rotator's angle changed {v.uncommanded_deg:.1f} deg with no "
            f"rotation asked for here (another program on the rotator?); the "
            f"watch for a turning camera starts again from here")


PIER_UNREAD_WORDS = ("the camera's angle watch started again because the "
                     "mount's pier side could not be read")

CLEARED_WORDS = ("the camera's sky angle is back at the angle it held before "
                 "the stop: imaging may go on")

NEAR_POLE_WORDS = ("the camera's angle is not watched for turning on this "
                   "field: it is too close to the pole, or the last "
                   "reference is too old, for a turn to be told from polar "
                   "misalignment")


class RotatorWatch:
    """The watch. Feed it observations in the order they were exposed; read
    ``verdict`` and ``step`` at frame boundaries."""

    def __init__(self) -> None:
        self.rebase("created")

    # ------------------------------------------------------------- state

    def rebase(self, why: str) -> None:
        """Forget the anchor, the streaks and any latched stop."""
        self.why_rebased = why
        self._anchor: Observation | None = None
        self._anchor_offset = 0.0
        self._gen = 0
        #: (exposed_at, implied offset, anchor generation) of the newest
        #: observation, and the step it made from the one before it.
        self._last: tuple[float, float, int] | None = None
        self._last_step: tuple[float, float] | None = None
        self._last_drift = 0.0
        self._last_exposed: float | None = None
        self._streak = 0
        self._warned = False
        self._clear_streak = 0
        self._episode = 0
        self._standing: Verdict | None = None
        self._latched: Verdict | None = None

    def acknowledge(self) -> bool:
        """The operator's acknowledgement of a latched stop (#1387; the one
        action a rig with no rotator has, where a rotator rig has Sync
        rotator to sky): clear the latch, the warning and the anchor, so the
        next solve is taken as the angle the camera is meant to hold. True
        when a stop was latched."""
        had = self._latched is not None
        self._latched = None
        self._warned = False
        self._streak = 0
        self._clear_streak = 0
        self._standing = None
        self._anchor = None
        self._last = None
        self._last_step = None
        return had

    def _take_anchor(self, obs: Observation) -> None:
        self._anchor = obs
        self._anchor_offset = mod360(obs.mechanical_deg - obs.pa_deg)
        self._gen += 1
        self._streak = 0
        self._warned = False
        self._clear_streak = 0
        self._standing = None
        self._last_step = None
        self._last_drift = 0.0

    def _remember(self, obs: Observation, implied: float) -> float | None:
        """Record ``obs`` as the newest observation; return its step from the
        previous one under the same anchor, or None."""
        step = None
        if self._last is not None and self._last[2] == self._gen:
            step = angle_between(implied, self._last[1])
            self._last_step = (step, (obs.exposed_at - self._last[0]) / 60.0)
        self._last = (obs.exposed_at, implied, self._gen)
        self._last_exposed = obs.exposed_at
        return step

    def _anchored(self, obs: Observation, reason: str, **kw: Any) -> Verdict:
        self._take_anchor(obs)
        self._remember(obs, self._anchor_offset)
        return Verdict(kind="anchored", reason=reason,
                       last_exposed_at=self._last_exposed, **kw)

    # ----------------------------------------------------------- readers

    def verdict(self, night: str | None = None) -> Verdict:
        """The standing verdict: ``stop`` while a stop is latched (and, when
        ``night`` is given, still on the night it was latched), else the
        standing ``warn`` or ``ok``."""
        if self._latched is not None and (
                night is None or night == self._latched.night):
            return self._latched
        if self._warned and self._standing is not None:
            return self._standing
        return Verdict(kind="ok", last_exposed_at=self._last_exposed)

    def step(self, now: float | None = None
             ) -> tuple[float, float, float] | None:
        """``(step_deg, minutes, drift_deg)`` for the last two observations
        under one anchor, when the newer is no older than ``STEP_MAX_AGE_S``
        against ``now`` (when given); None otherwise. The drift is from the
        anchor, before the polar allowance."""
        if self._last_step is None or self._last is None:
            return None
        if now is not None and now - self._last[0] > STEP_MAX_AGE_S:
            return None
        return self._last_step[0], self._last_step[1], self._last_drift

    # --------------------------------------------------------------- feed

    def _unwatched(self, reason: str) -> Verdict:
        return Verdict(kind="unwatched", reason=reason,
                       last_exposed_at=self._last_exposed)

    def observe(self, obs: Observation) -> Verdict:
        pa = _finite(obs.pa_deg)
        # NO ROTATOR (#1387): the mechanical angle is a constant, so the
        # solved angle alone is watched. The observation is taken with that
        # constant in it (the anchor reads ``obs.mechanical_deg``).
        if obs.no_rotator:
            obs = replace(obs, mechanical_deg=0.0)
        mech = _finite(obs.mechanical_deg)
        at = _finite(obs.exposed_at)
        if at is None or pa is None:
            return self._unwatched("no finite sky angle")
        if mech is None:
            return self._unwatched(
                "the rotator's angle was not read at the exposure")
        if _finite(obs.ra_deg) is None or _finite(obs.dec_deg) is None:
            return self._unwatched("the solve gave no field centre")
        if self._last_exposed is not None and at <= self._last_exposed:
            return self._unwatched("an older exposure")
        if (self._latched is not None and obs.night
                and obs.night != self._latched.night):
            self._latched = None
        if obs.source == "rotator sync":
            self._latched = None
            return self._anchored(obs, "the operator synced the rotator")
        anchor = self._anchor
        if anchor is None:
            return self._anchored(obs, "the first observation")
        if obs.rotator_id != anchor.rotator_id:
            return self._anchored(obs, "a different rotator")
        moved = angle_between(mech, anchor.mechanical_deg)
        if moved > MOVED_TOL_DEG:
            if obs.command_at is not None and obs.command_at > anchor.exposed_at:
                return self._anchored(obs, "the rotator was moved")
            return self._anchored(obs, "the rotator moved with no command",
                                  uncommanded_deg=moved, changed=True)
        if anchor.pier_side != obs.pier_side:
            if (anchor.pier_side is None) != (obs.pier_side is None):
                return self._anchored(obs, "the pier side could not be read",
                                      pier_unread=True, changed=True)
            return self._anchored(obs, "the pier side changed")
        implied = mod360(mech - pa)
        drift = angle_between(implied, self._anchor_offset)
        if abs(drift - 180.0) < HALF_TURN_GUARD_DEG:
            return self._anchored(obs, "a half turn: a flip the pier cache "
                                       "missed")
        allowance = polar_allowance_deg(anchor, obs)
        if allowance >= STOP_DRIFT_DEG:
            return self._anchored(
                obs, "the polar allowance reaches the stop limit",
                near_pole=True, changed=True)
        if (self._latched is not None and obs.no_rotator
                and drift < WARN_CLEAR_DEG + allowance):
            # A SOLVE THAT AGREES WITH THE ANGLE HELD BEFORE THE TURN clears a
            # no-rotator rig's stop (#1387, the owner's ruling 2026-12-10):
            # there is no Sync rotator to sky there. Re-anchored on it.
            self._latched = None
            return replace(self._anchored(obs, "a solve agrees with the angle "
                                               "held before the stop"),
                           cleared=True, no_rotator=True)
        step = self._remember(obs, implied)
        self._last_drift = drift
        base = dict(drift_deg=drift, allowance_deg=allowance, step_deg=step,
                    no_rotator=obs.no_rotator,
                    minutes=(at - anchor.exposed_at) / 60.0,
                    episode=self._episode, night=obs.night,
                    from_pa=anchor.pa_deg, to_pa=pa,
                    from_offset=self._anchor_offset, to_offset=implied,
                    polar_one_deg=polar_allowance_deg(anchor, obs, e_deg=1.0),
                    last_exposed_at=self._last_exposed)
        if self._latched is not None:
            return Verdict(kind="stop", **{**base,
                                           "episode": self._latched.episode})
        over = drift >= STOP_DRIFT_DEG + allowance
        self._streak = self._streak + 1 if over else 0
        if self._streak >= STOP_CONFIRM_SOLVES:
            if not self._warned:
                self._episode += 1
            base["episode"] = self._episode
            self._latched = Verdict(kind="stop", **base)
            return replace(self._latched, changed=True)
        if drift >= WARN_DRIFT_DEG + allowance:
            self._clear_streak = 0
            first = not self._warned
            if first:
                self._warned = True
                self._episode += 1
                base["episode"] = self._episode
            self._standing = Verdict(kind="warn", **base)
            return replace(self._standing, changed=first)
        if self._warned:
            if drift < WARN_CLEAR_DEG + allowance:
                self._clear_streak += 1
                if self._clear_streak >= 2:
                    self._warned = False
                    self._clear_streak = 0
            else:
                self._clear_streak = 0
            if self._warned:
                self._standing = Verdict(kind="warn", **base)
                return self._standing
        return Verdict(kind="ok", **base)
