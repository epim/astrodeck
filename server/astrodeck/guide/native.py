# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Native (Rust engine) autoguider.

This is the ``astrodeck`` guide provider: it drives the same expose → measure →
correct loop the PHD2 bridge does, but the *policy* (star detection, calibration
state machine, the per-axis guide algorithms, static backlash compensation,
lost-star recovery) lives in the Rust engine (``astrodeck_native.GuideEngine``),
so an Alpaca/native/sim rig gets NINA-parity guiding with no PHD2 and no NINA.

Device I/O stays here in the host (async guide-camera exposures + mount
pulse-guides); the engine is a pure per-frame state machine we call
``process(frame, ts, exp)`` on once per exposed frame and dispatch the returned
``Action`` dict (dossier §7):

    engine = GuideEngine(config)
    engine.begin_calibration(x, y)          # after locating the star
    while calibrating:  process → "cal_step" → mount.pulse_guide(dir, ms)
    # engine auto-transitions to guiding when the calibration completes
    while guiding:      process → "pulse_pair" → mount.pulse_guide(...) ×≤2

We publish the SAME ``GuideStats`` shape on the SAME ``"guide"`` bus channel the
PHD2 path publishes (spec §3.2/§3.5 — the MonitorView/Sparkline/SessionsPanel/
GuideView contract), so the UI works unchanged whichever provider is guiding.

P1 scope: a working converging loop + minimal sim wiring, with calibration
persisted on calibrate and the guiding-start pier-flip host contract
discharged. P2-T1 landed the real ``dither``: a mount-frame lock shift, axis
algorithm reset, fast recenter (dossier §11.2 — the loop dispatches its
pulses exactly like any other correction), and a real settle-dwell wait
(dossier §12), wired end to end via ``stats()["settling"]`` rather than any
single frame's Action shape (see ``_sync_settle_window``). P2-T2 lands the
persistence READ side: ``start_guiding`` now loads any calibration this
profile persisted and reuses it when still compatible (dossier §8.4/§9,
``_cal_reusable``) instead of driving a fresh ~20+ s calibration walk — the
fast path ``_maybe_recover_guiding`` (``sequence/engine.py:1908-1924``)
relies on after a real star loss — plus the guider-level
``flip_calibration`` contract (delegates to the already-P1-verified engine
method) and star-lost recovery hardening (bounded auto-reselect, dossier
§3.3; see ``engine.rs``'s ``ingest_guiding``).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import random
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from ..aio import reap
from ..devices.base import (Camera, DeviceError, GuideStarNotFound,
                            Telescope)
from .. import tracking_probe
from ..events import bus, night_key
from ..providers import NATIVE_AVAILABLE
from .base import GUIDE_TRACE_S, Guider, GuideStats
from .flight_recorder import FlightRecorder

# Guarded handle to the Rust wheel. ``NATIVE_AVAILABLE`` (the single source of
# truth) already told us whether the import can succeed; we re-import here only
# to get the module object for the ``GuideEngine`` / ``guide_star_find`` calls.
# When the wheel is absent this stays None and ``connect`` refuses with a clear
# DeviceError rather than NameError-ing deep in the loop (focus/native.py idiom).
try:  # pragma: no cover - covered both ways via NATIVE_AVAILABLE monkeypatch
    import astrodeck_native as _native
except ImportError:  # pragma: no cover
    _native = None


# THE ENGINE CAN ONLY BE DROPPED ON THE THREAD THAT MADE IT (#700).
# ``astrodeck_native.GuideEngine`` is a pyo3 ``unsendable`` class: let go of on
# any other thread, it raises "is unsendable, but is being dropped on another
# thread" (reported as an unraisable exception, so only as a warning) and
# LEAKS the engine rather than freeing it. A guider that is garbage, and in a
# reference cycle (its tasks, events and locks make one), is freed by the cyclic
# collector, which runs on whichever thread happens to allocate when it
# triggers: under pytest-xdist that is as likely to be execnet's I/O thread as
# the event loop's, which is how the warning was attributed to a test
# (``test_w12_dither_zero_settle``) that never builds an engine, and why it
# never appeared when the file ran alone. ``NativeGuider._release_engine``
# parks the engine here instead of letting it die on the wrong thread, under
# the id of the thread that made it, and that thread drops it
# (``drop_parked_engines``): at once through the loop the engine was made on,
# while that loop runs, and otherwise at that thread's next ``start_guiding``.
_PARKED_ENGINES: dict[int, list] = {}


def drop_parked_engines() -> int:
    """Drop, on THIS thread, the engines that were parked for it; how many.
    A thread only ever drops what it made, which is the whole point: the ones
    parked for another thread stay parked."""
    mine = _PARKED_ENGINES.pop(threading.get_ident(), None)
    if not mine:
        return 0
    n = len(mine)
    mine.clear()
    return n


# Exposure defaults for a guide camera when the caller pins nothing. Guide
# cadences are 0.5–5 s; a bright, unambiguous guide star needs little gain.
_DEFAULT_EXPOSURE_S = 2.0
_DEFAULT_GAIN = 100
_DEFAULT_OFFSET = 30

# Calibration step sizing: aim to cross ``calibration_distance`` in about this
# many pulses (PHD2's calstep pattern), derived from the mount's declared guide
# rate + image scale. Clamped so a mis-reported rate can never produce a
# pathologically short/long pulse.
_CAL_TARGET_STEPS = 12
_CAL_MS_MIN = 300
_CAL_MS_MAX = 2500

# The engine's own calibration defaults, mirrored here so the pulse-cap clamp
# below can reason about the values it is about to override: 60 steps per leg
# (astro-guide/src/calibration.rs:83, i.e. 5x the _CAL_TARGET_STEPS nominal)
# and a 2500 ms ceiling on one correction (engine.rs:103).
_CAL_DEFAULT_MAX_STEPS = 60
_CAL_DEFAULT_DURATION_MS = 750
_ENGINE_MAX_DURATION_MS = 2500

# GN-03: two lock positions this close together are the SAME star coming back
# after a flicker, not a walk. Guide-camera pixels; the engine's own centroid
# jitters by a fraction of one.
#
# #1443: a SENSOR distance, deliberately left in pixels of the frame actually
# taken. The centroid's jitter is a fraction of one pixel of that frame whatever
# the binning, so at binning 2 it is still 1.5 of the (wider) pixels it
# measures in. Converting it to sky would make the "same star" test tighter than
# the detector can resolve.
_RELOCK_SAME_STAR_PX = 1.5

# ...and how many re-lock events the guider keeps for the UI and for the
# sequence engine's window test. A night is thousands of frames; this is a
# feed, not a log (the log is the bus).
_RELOCK_EVENTS_MAX = 50

# #204: how far from the lock, in guide-camera px, a star on a re-lock frame
# may be and still be the star we were guiding. It is the engine's own local
# search radius: ``star_find`` looks within ``search_region`` px of the last
# position (astro-guide starfind.rs, default 15), and ``_build_engine_config``
# forwards a configured ``search_region`` to the engine, so the host reads the
# same key and falls back to the same default. A star farther than this is one
# the engine's local find could not have followed there.
#
# #1443: a SENSOR distance, in pixels of the frame actually taken, because the
# host must read the same number the engine searches with and the engine takes
# ``search_region`` verbatim in binned pixels. A host that rescaled it by the
# binning would disagree with the engine about which star is the lock star.
_ENGINE_SEARCH_REGION_PX = 15.0

# #1443: the calibration leg's distance floor, a SKY distance. It is 25 pixels
# of the UNBINNED frame (the engine's own floor, chosen at binning 1); a binned
# pixel is ``binning`` times wider, so the floor in binned pixels is this over
# the binning (see ``_sky_px_divisor``).
_CAL_DISTANCE_FLOOR_UNBINNED_PX = 25.0

#: #204: how many consecutive re-lock frames the engine may report guiding
#: while no star lies within the search radius of the lock before the guider
#: stops itself. Without this the nearest-star rule would make the
#: different-star guard inert: a re-lock onto a far star with the lock star
#: gone would read as "lost" on every frame, and nothing would ever be judged.
#:
#: Three, computed rather than picked. The host's star-find and the engine's
#: full-frame re-acquire are the same ``auto_find`` pass over the same frame,
#: with the same parameters on the shipped defaults (a configured
#: ``search_region`` shifts the engine's edge and conflict drops, and
#: ``max_stars`` above 1 SNR-gates its list, so either can make the two lists
#: differ at the margins). So when the engine claims a star and none of the
#: host's candidates is near the lock, the engine is on another star: a miss
#: is evidence, not noise, and waiting buys nothing. Waiting costs
#: sensitivity instead. From the moment it accepts the other star the engine
#: drives it toward the lock, and once it is inside the radius the host reads
#: it as the lock star come back. On the AM5N one capped correction moves it
#: at most 1000 ms x 15.04 arcsec/s (RA at 1.0x sidereal) / 5.5 arcsec/px =
#: 2.7 px, so three frames catch any other star farther than 15 + 2 x 2.7 =
#: 20.5 px (113 arcsec), about where the old 120 arcsec single-jump limit sat
#: (21.8 px). Eight, the star-loss budget, would let one 34 px (188 arcsec)
#: away walk in unseen.
RELOCK_UNCONFIRMED_FRAMES = 3

#: #1083: how a re-acquired star is told from the lock star. The engine's own
#: gate for a different star is the mass gate (MASS_CHANGE_THRESHOLD, a 0.5
#: change against the engine's water marks), and it let both wrong stars of
#: 2026-10-17 and 2026-10-19 through, so the host compares against the lock
#: star's own recent flux and half-flux diameter with tighter bounds. Each is
#: a fraction of the lock star's value: a re-acquired star whose flux differs
#: by more than STAR_FLUX_TOLERANCE, or whose HFD differs by more than
#: STAR_HFD_TOLERANCE, is not the lock star, and the loss stands.
#:
#: These are judgements, not measurements: #1083 records the swaps' offsets
#: (7.1 and 4.0 arcsec from the lock) and no flux or HFD. 0.35 of the flux is
#: a third of a magnitude, wider than the frame-to-frame scatter of a guide
#: star in good seeing and thin haze, narrower than the 0.5 gate. 0.30 of the
#: HFD allows the swell of poor seeing and a little defocus. The flight
#: recorder now carries both values per cycle, so the first nights on this
#: show whether a true return is ever refused and the bounds can be tuned from
#: data. A false refusal costs a recovery (re-centre, restart); a missed swap
#: costs minutes of walking the mount, which is the worse error.
STAR_FLUX_TOLERANCE = 0.35
STAR_HFD_TOLERANCE = 0.30
#: The lock star's shape is the median of its last STAR_IDENTITY_FRAMES
#: measured frames, so one noisy frame does not move it, and nothing is judged
#: until STAR_IDENTITY_MIN_FRAMES have been seen (a session's first frames
#: have no baseline to compare with).
STAR_IDENTITY_FRAMES = 20
STAR_IDENTITY_MIN_FRAMES = 5


def _usable(v) -> float | None:
    """``v`` as a positive finite float, or None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and f > 0 else None


class StarIdentity:
    """The lock star's flux and half-flux diameter, as the median of its last
    measured frames, and the test of whether another star's shape is the same
    star (#1083)."""

    def __init__(self) -> None:
        self._flux: deque[float] = deque(maxlen=STAR_IDENTITY_FRAMES)
        self._hfd: deque[float] = deque(maxlen=STAR_IDENTITY_FRAMES)

    def observe(self, flux, hfd) -> None:
        """Take one measured frame of the lock star. A frame whose flux or
        HFD is missing or not a positive number is not taken."""
        f, h = _usable(flux), _usable(hfd)
        if f is None or h is None:
            return
        self._flux.append(f)
        self._hfd.append(h)

    def mismatch(self, flux, hfd) -> str:
        """Why ``flux`` and ``hfd`` are not the lock star's, in words with the
        numbers, or "" when they match or there is nothing to judge with (too
        few frames seen, or an unreadable value)."""
        f, h = _usable(flux), _usable(hfd)
        if f is None or h is None or len(self._flux) < STAR_IDENTITY_MIN_FRAMES:
            return ""
        base_f = statistics.median(self._flux)
        base_h = statistics.median(self._hfd)
        why = []
        if abs(f - base_f) > STAR_FLUX_TOLERANCE * base_f:
            why.append(f"flux {f:.0f} against the lock star's {base_f:.0f}")
        if abs(h - base_h) > STAR_HFD_TOLERANCE * base_h:
            why.append(f"HFD {h:.1f} px against the lock star's {base_h:.1f} px")
        return " and ".join(why)

# Wall-clock backstop for a full calibration walk (~6 legs).
#
# This was 180 s, chosen against the SIM, whose ``pulse_guide`` merely sleeps
# for the pulse duration — "a real calibration is tens of seconds" was true
# there and false on hardware. Measured on the rig 2026-08-08 (AM5N, ASI guide
# camera at 2 s, 5.5"/px, Deneb):
#
#     go_west         19 steps  ->  -25.8 px      2.36 s per step
#     go_east         19 steps  ->  back to 0.1 px
#     clear_backlash   6 steps
#     go_north        25 steps  ->  +27.5 px
#     go_south        7 of ~25  ->  TIMED OUT at 180 s, 76 pulses in
#
# A step costs one exposure plus its pulse, so a full walk is ~94 steps and
# ~220 s at a 2 s guide exposure — and longer at the minute-class exposures a
# faint field needs. The old cap could not fit a healthy calibration on real
# hardware, and it killed a textbook one: an orthogonal L, both RA legs
# returning to the origin.
#
# It is a BACKSTOP now, not a progress check. ``_CAL_STARLESS_S`` below is what
# catches a walk that has actually stopped getting anywhere, in 30 s and with
# the numbers attached, so this can be generous without hiding a stuck rig.
_CAL_TIMEOUT_S = 600.0

# How long the calibration walk may stand still with no star before it says so.
# The engine does not advance its state machine on a frame where the star is not
# found, so a star that goes for good leaves the host exposing until the wall
# clock above — measured on the rig 2026-08-08 as 174 s of silence after three
# good steps. 30 s is several guide frames at any sane exposure, so a genuine
# flicker still rides through, and a star that is gone is named while the
# operator is still standing at the scope.
_CAL_STARLESS_S = 30.0

# Consecutive ``star_lost`` frames tolerated before the loop reports itself
# inactive (so the sequence engine's _maybe_recover_guiding sees is_active go
# false on a real loss). P2-T2: the engine itself now broadens its search to
# a full-frame auto-reselect once a star is stale (engine.rs's
# ingest_guiding), so every one of these allocated frames is a genuine
# reacquire attempt, not just a narrow local re-check.
_REACQUIRE_BUDGET = 8

# A1 (final-branch-review I2): a transient guide-camera exposure fault is
# absorbed by bounded retry+backoff around every guide/cal exposure; a
# persistent one dies loudly through the existing honest-death path. Retries
# after the first attempt, backoff seconds between attempts (one per retry),
# and the consecutive-exhausted-frame budget that trips honest death.
_EXPOSE_RETRIES = 3
_EXPOSE_BACKOFF_S = (0.5, 1.0, 2.0)
_FAULT_FRAME_BUDGET = 5

# Cap on how long ``dither`` waits for the engine's settle window to close.
_SETTLE_TIMEOUT_S = 90.0

# How long the cached guide frame stays good enough to serve the IDLE preview
# (``guide_frame``) before it is re-exposed. Deliberately BELOW the panel's
# 2500 ms poll (GuideFramePreview.tsx) so a poll gets a genuinely new frame
# rather than the same array re-encoded — the whole defect this guards was a
# cache with no age at all. While the guide LOOP runs the cache is served
# regardless of age: the loop owns the sensor and its last frame is the truth.
_IDLE_PREVIEW_TTL_S = 2.0

# Width cap for the idle preview, which is the whole guide field. Equal to the
# width the hub's guide-camera branch encodes at (Hub._guide_preview_source,
# ``to_png(data, stretch=True, max_width=512)``), so an idle guide field looks
# the same whichever source serves it. Not imported: the two are kept equal here.
_IDLE_PREVIEW_MAX_WIDTH = 512

# Guiding Assistant progress copy (review fix): Phase B issues raw N/S pulses —
# the scope MOVES — so neither message may read as passive "watching".
_PHASE_A_MSG = "Watching a star drift (1 of 2)…"
_PHASE_B_MSG = "Nudging the mount up and down to measure slack (2 of 2)…"

# The Rust engine's sentinel for "no real declination stamped" (dossier §8.4
# `UNKNOWN_DECLINATION`; astro_guide::calibration::UNKNOWN_DECLINATION).
# Mirrored here — the wheel exposes no Python constant for it — so the P2
# calibration-reuse gate below can recognize a persisted calibration that was
# never really scope-anchored.
_UNKNOWN_DECLINATION = 997.0

#: How far from square a calibration's axes may be and still be reused.
#: Mirrored from the engine's own CAL_ALERT_ORTHOGONALITY_TOLERANCE_DEG
#: (native/crates/astro-guide/src/calibration.rs:98, itself PHD2's
#: scope.cpp:58), deliberately rather than picked: the engine ALREADY raises
#: "RA/Dec axis angles are questionable" at this exact angle. Until #111 that
#: advisory was the only consumer of its own finding -- nothing read it, so a
#: calibration measured 39.83 degrees out of square on 2026-09-20 was marked
#: is_valid, persisted, reloaded by a stop-and-start, and guided with. Two
#: axes that far from orthogonal decompose every correction wrongly, which
#: walks the field instead of holding it.
_MAX_CAL_ORTHO_ERROR_DEG = 12.5


#: How far the RA rate may drift with declination before a persisted
#: calibration stops meaning anything (#18). Mirrored from the engine's
#: CAL_ALERT_AXISRATES_TOLERANCE (calibration.rs:101, PHD2's scope.cpp:60),
#: which is already the fraction at which this codebase calls two guide rates
#: unexpectedly different. Using degrees instead would be the wrong shape:
#: cos falls away sharply near the pole, so six degrees is nothing at +34 and
#: decisive at +66.
_MAX_CAL_RA_RATE_DRIFT = 0.20


#: The variance the Rust PPEC engine stamps on a point it did NOT measure
#: (#243): a dead-reckoned frame with no star, and every frame of a dither's
#: dark-guiding window (``handle_dark_guiding``, ``lp.variance = 1e4``, in
#: native/crates/astro-guide/src/algorithms/gaussian_process.rs). A measured
#: point's variance comes from its SNR and stays under 500 px^2 however faint
#: the star (``gp_math::variance_from_snr`` floors the SNR at 3.4), so the two
#: never meet. Mirrored because the wheel exposes neither; a test reads the
#: Rust expression so this cannot drift from it.
GP_DARK_VARIANCE = 1e4

#: The engine's GP inference engages once its buffer holds MORE than this many
#: points (``self.n_measurements() > 10`` in ``deduce_result_impl`` and
#: ``result_impl``, gaussian_process.rs); read from the Rust source by the same
#: test.
_GP_INFERENCE_ENGAGES_ABOVE = 10

#: The fewest MEASURED points a PPEC window must hold for the stop to save it
#: (#243): as many as the engine needs before it predicts at all. A window
#: with fewer has learned nothing the engine would act on, and saving it
#: replaced a saved model that had.
GP_MIN_MEASURED_POINTS = _GP_INFERENCE_ENGAGES_ABOVE + 1


def _gp_measured_points(window) -> int:
    """How many rows of a PPEC window (``[t, measurement, variance,
    control]``) the engine measured: every row but a dark one (#243)."""
    return sum(1 for row in window if float(row[2]) != GP_DARK_VARIANCE)


#: ``GpParams::retain_max_pct_period`` (gaussian_process.rs; upstream
#: ``noreset_max_pct_period``): how much of one kernel period, in percent, a
#: saved PPEC window may sit unfed and still be restored. The restore gate
#: lives in the engine; the save side needs the same answer before any engine
#: is asked (#253, S2 orchestrator ruling 3), and the wheel does not expose the
#: horizon, so it is mirrored and pinned to the wheel by test.
GP_RETAIN_MAX_PCT_PERIOD = 40.0

#: ``GpParams::default().periodic_period``: the kernel period, s, the
#: restoring engine compares the downtime against. ``start_guiding`` builds a
#: new engine every time and ``make_algo`` gives its PPEC axis the defaults, so
#: the period a session learned is gone by the restore; the learned period is
#: not persisted, and it must not be while the restore would ignore it.
GP_DEFAULT_KERNEL_PERIOD_S = 200.0


def gp_restore_horizon_s(period_s=None) -> float:
    """The downtime, s, at and past which the engine will not restore a saved
    PPEC window: ``GP_RETAIN_MAX_PCT_PERIOD`` percent of the kernel period
    (#253, S2 orchestrator ruling 3). 80 s for the default engine.

    The period is the file's ``period_s`` when it holds a positive finite
    number, else ``GP_DEFAULT_KERNEL_PERIOD_S``. No writer puts ``period_s``
    in the file today, so every real file takes the default, which is what
    the restore compares against. The key is honoured for the day a writer
    persists the learned period and the restore applies it; anything that is
    not a period is ignored, as the restore ignores the key, because trusting
    zero shrinks the horizon to nothing and trusting infinity lets a stale
    file protect itself forever (#253 again)."""
    period = GP_DEFAULT_KERNEL_PERIOD_S
    if (type(period_s) in (int, float) and math.isfinite(period_s)
            and period_s > 0):
        period = float(period_s)
    # restore_window's own expression, operation for operation, so the float
    # compared against is the engine's to the last bit (0.4 * 200.0 is 80.0).
    return max(GP_RETAIN_MAX_PCT_PERIOD / 100.0, 0.0) * period


def gp_could_restore(downtime_s: float, period_s=None) -> bool:
    """Whether the engine's ``restore_gp_window`` would restore a saved window
    after ``downtime_s`` (#253, S2 orchestrator ruling 3): the same range test
    as ``restore_window``, ``(0.0..horizon).contains(&downtime_s)``. Strictly
    under the horizon, as upstream's ``<``: exactly the horizon resets. A
    negative downtime (the host clock stepped back past the stamp) is refused
    there as untrustworthy, so it is refused here. The engine's other refusal,
    a window of fewer than two points, is not mirrored: the save gate that
    asks this blocks only on a file that out-counts a window of at least
    ``GP_MIN_MEASURED_POINTS`` measured rows."""
    return 0.0 <= downtime_s < gp_restore_horizon_s(period_s)


def _ra_rate_ratio(cal_dec_rad: float, now_dec_rad: float) -> float | None:
    """How much of the calibrated RA rate survives at ``now_dec_rad``.

    An RA pulse moves the star by cos(dec), so the ratio is
    cos(now)/cos(then). None when the calibration declination is so close to
    the pole that cos is ~0 and the ratio is meaningless -- there the rate was
    never usable, and dividing by it would manufacture a number.
    """
    denom = math.cos(cal_dec_rad)
    if abs(denom) < 1e-6:
        return None
    return math.cos(now_dec_rad) / denom


#: A distinctive fragment of the engine's rate-ratio advisory
#: (astro-guide calibration.rs:738), matched rather than the whole sentence so
#: a reworded engine string still gets regraded instead of silently escaping.
_RATE_ADVISORY_MARK = "rates vary by an unexpected amount"

#: Scope::DEC_COMP_LIMIT (scope.cpp:68), the declination beyond which upstream
#: does not judge the rate ratio at all. Mirrored so the regrade declines
#: exactly where the engine's own check declines.
_DEC_COMP_LIMIT_RAD = math.pi / 3.0

#: engine.rs DEC_COMP_MAX_DEC: the current declination is clamped to +-89 deg
#: before the RA rate is compensated. Mirrored so the capability below is the
#: engine's own number.
_DEC_COMP_MAX_DEC_RAD = math.radians(89.0)


# ---------------------------------------------------------------------------
# #848 / #849: the runaway gate and the calibration probation.
#
# Both judge a guide frame by two per-axis quantities. CAPABILITY is how far
# one correction at the axis limit moves the star by the engine's own model:
# the limit (ms) times the calibrated rate (px/ms), with the RA rate
# compensated for declination exactly as engine.rs ``effective_x_rate`` does.
# NOISE is a fixed, pessimistic per-axis frame noise (seeing plus centroid),
# 3.0 arcsec per axis, or 1.0 px when the image scale is unknown. It is NOT
# measured: a frame-to-frame measurement taken while the error grows reads
# the growth as noise and inflates itself by exactly the runaway it judges.
#
# A STREAK, per axis, is the run of consecutive measured frames whose
# requested correction is at the axis limit in one direction. The gate trips,
# before the frame's pulse is sent, once a streak has sent RUNAWAY_PULSES
# pulses AND the error on that axis has grown by G since the streak began,
# G = max(2 x capability, 3 x sqrt(2) x noise). At 5.5 arcsec/px on the AM5N
# (RA 15.04 arcsec/s, 1000 ms cap): RA capability 2.26 px at dec +34.4, so G
# is 4.51 px and it trips after 5 pulses (62 arcsec of travel); at +85 the
# capability is 0.24 px, G is 2.31 px (the noise floor), and it trips once
# the error has grown 2.31 px (13 arcsec), however small each pulse is.
# The arithmetic for every declination is in DESIGN-P1 section 3.
RUNAWAY_PULSES = 5
#: A fresh or reused calibration guides this many MEASURED frames before it
#: is claimed or saved; the verdict looks at the last PROBATION_TAIL of them.
PROBATION_FRAMES = 10
PROBATION_TAIL = 5
#: ...and gives up when that many loop frames pass without enough measured
#: ones: three times the frames needed, so a one-in-three miss rate passes.
PROBATION_MAX_LOOP_FRAMES = 3 * PROBATION_FRAMES
#: The latest a verdict may come after the probation is armed. Checked once
#: per loop frame, and the longest loop frame is the 15 s maximum guide
#: exposure + 2.5 s of pulse + about 1 s, so the verdict lands by 218.5 s,
#: inside the engine's 240 s quiet gate (GUIDE_QUIET_TIMEOUT_S).
PROBATION_WALL_S = 200.0
#: Mirrors of sequence/engine.py GUIDE_START_TIMEOUT_S,
#: GUIDE_CALIBRATE_TIMEOUT_S and GUIDE_QUIET_TIMEOUT_S, pinned by test: the
#: guider must not import the engine.
_GUIDE_START_BOUND_S = 180.0
_GUIDE_CALIBRATE_BOUND_S = 660.0
_GUIDE_QUIET_BOUND_S = 240.0
#: Headroom left in the engine's start bound after the probation wait: the
#: work after it (persist, publish) is synchronous.
_START_MARGIN_S = 30.0
#: How old a ``needs_calibration`` answer may be and still name the bound the
#: engine picked for this start: the engine asks immediately before the start,
#: under MOUNT_QUERY_TIMEOUT_S (30 s).
_BOUND_HINT_S = 60.0
#: Settle after the preceding goto before the calibration's star-find.
#: Mirrors polar/native.py _SETTLE_AFTER_SLEW_S (this mount's settle loop
#: says "stopped" in about 1.5 s). HARDWARE-PENDING: measure the real figure.
_CAL_SETTLE_S = 5.0
_GUIDE_NOISE_ARCSEC = 3.0
_GUIDE_NOISE_PX_UNSCALED = 1.0
_MEANINGFUL_NOISE_RATIO = 3.0
_GROWTH_NOISE_SIGMAS = 3.0
_GROWTH_CAPS = 2.0

#: Fixed words (#618 D-03): no figures. The figures go in the log line beside.
RUNAWAY_STOP_REASON = "guiding drove the star away from the lock"
PROBATION_STOP_REASON = "the calibration did not hold the star"
PROBATION_FAILED_MSG = ("native guider: the calibration did not hold the "
                        "star, so it was discarded; the next start walks a "
                        "new one")
PROBATION_LOOP_DIED_MSG = ("native guider: guiding stopped while the "
                           "calibration was being checked")
DITHER_REFUSED = ("native guider: the calibration is still being checked; "
                  "dither once it has passed")
_DIRECTIONS = ("north", "south", "east", "west")

_PROB_FAIL_HEAD = ("native guider: the calibration did not hold the star "
                   "and was discarded; the next start walks a new one")
L_FIRST_DITHER = ("native guider stopped, calibration discarded: the first "
                  "dither after the calibration check did not settle")
L_CONTINUES = ("native guider: the start's time is spent, so the calibration "
               "check continues while guiding; nothing is claimed until it "
               "passes")
L_CANCEL = ("native guider: the start was cancelled while the calibration was "
            "being checked, so guiding stopped and nothing was saved")
L_WALK_LEGS_HEAD = "native guider calibration walk before it stopped: "
L_GEOMETRY_HEAD = "native guider calibration geometry: "
#: The longest one mount-model read in the calibration walk may take (#1071).
#: A walk leg's mark and step are two serial exchanges each; a mount that does
#: not answer must cost the walk this and no more, and the leg goes unmeasured.
_MODEL_READ_TIMEOUT_S = 5.0


@dataclass
class _Probation:
    """One calibration on probation (#848): armed when the guide loop starts
    on a calibration nothing has yet proven, judged per frame by
    ``NativeGuider._judge_frame``, and ended by a verdict."""
    discard_epoch: int                 # NativeGuider._discard_epoch when armed
    armed_at: float                    # time.monotonic() when armed
    frames: int = 0                    # measured frames judged
    loop_frames: int = 0               # every loop frame judged
    #: A correction has reached the mount since this was armed. Frames are
    #: judged only from then on: a star that needs no correction exercises
    #: nothing the calibration claims, and on a quiet field a walk with a
    #: reversed axis "held" ten frames before its first pulse.
    pulsed: bool = False
    tail: deque = field(default_factory=lambda: deque(maxlen=PROBATION_TAIL))
    errs_px: list = field(default_factory=list)
    verdict: str | None = None         # None running, "pass", or the failure line
    done: asyncio.Event = field(default_factory=asyncio.Event)


def _leg_name(leg) -> str:
    """A calibration leg as a reader says it: "go_west" -> "west",
    "clear_backlash" -> "backlash", "nudge_south" -> "nudge south"."""
    name = str(leg or "?")
    if name.startswith("go_"):
        name = name[3:]
    if name.startswith("clear_"):
        name = name[6:]
    return name.replace("_", " ")


def _signed_arcsec(v) -> str:
    """A signed whole number of arcsec, never "-0"."""
    n = int(round(float(v)))
    return f"{n:+d}" if n else "+0"


def _legs_summary(legs: list[dict], scale: float | None = None) -> str:
    """Each leg of a calibration walk as "<name> <steps> steps <s> s: star
    <travel> px (<arcsec>"), model RA <d>" Dec <d>"", joined by ", " (#848,
    #856.2, #1071).

    THREE NUMBERS PER LEG: what was commanded (steps and seconds of pulse),
    how far the camera saw the star move, and how far the mount's own model
    (its reported RA and Dec) moved across the same leg. ``scale`` is the
    image scale in arcsec per px, or None when it is not known, and then the
    star is in px only. The model is left out when the driver could not say
    (``leg["model"]`` is None); a step a sync or a goto landed in is marked
    "(disturbed: <names>)" because it then measures the command, not the
    drive. Differences only, never a position (#140)."""
    out = []
    for e in legs:
        start, end = e.get("start"), e.get("end")
        if start is None or end is None:
            travel, sky = "?", ""
        else:
            px = math.hypot(end[0] - start[0], end[1] - start[1])
            travel = f"{px:.1f}"
            sky = f' ({px * scale:.0f}")' if scale else ""
        text = (f"{_leg_name(e.get('leg'))} {int(e.get('steps', 0))} steps "
                f"{int(e.get('ms', 0)) / 1000.0:.1f} s: star {travel} px{sky}")
        m = e.get("model")
        if isinstance(m, dict):
            with contextlib.suppress(Exception):
                text += (f', model RA {_signed_arcsec(m["ra_step_arcsec"])}"'
                         f' Dec {_signed_arcsec(m["dec_step_arcsec"])}"')
                if m.get("disturbed"):
                    by = ", ".join(str(n) for n in m.get("disturbed_by") or [])
                    text += f" (disturbed: {by or 'unnamed'})"
        out.append(text)
    return ", ".join(out) if out else "no legs"


def regrade_rate_advisory(msg: str, cal: dict,
                          rates: tuple[float, float] | None,
                          ) -> tuple[str, str] | None:
    """Re-judge the engine's "RA and Dec rates vary" advisory against the
    mount's OWN per-axis guide rates. Returns ``(level, message)``, or None
    when there is nothing to say.

    THE ADVISORY ASSUMES BOTH AXES PULSE AT THE SAME RATE. It is a literal
    port of PHD2's `scope.cpp:900-918`, which compares the measured
    `x_rate / y_rate` against `cos(dec)` — an identity that holds only if the
    hardware drives RA and Dec at one rate, so that the whole difference is
    the cos(dec) foreshortening of RA. On a mount where it does not hold, the
    check cannot pass at any declination, and the sentence it prints names a
    mechanical cause: "often caused by large Dec backlash".

    This rig is such a mount. The AM5N pulses RA at 1.0x sidereal and Dec at
    0.5x (`zwo_am5.py`, measured over 10 s GR/GD deltas), so the expected
    ratio is 2 cos(dec) and the advisory fires on every calibration, at every
    declination, for a reason that is in the datasheet. It fired twice
    unprompted in September 2026 and is what opened issue #14; the
    investigation that followed spent most of a session on a backlash
    hypothesis that the evidence never required, and its own summary asks for
    exactly this: "the advisory must know the per-axis guide rates before it
    is allowed to draw that conclusion".

    So: with the asymmetry taken into account the ratio either comes back into
    tolerance — in which case the advisory was an artefact and saying
    "backlash" is worse than saying nothing — or it does not, and then the
    warning is real and gets to keep the numbers that make it checkable.

    Unchanged (and still a warning) whenever the regrade cannot be done at
    all: no rates from the mount, a symmetric mount where the engine's own
    check was already right, an unknown or too-polar declination, or a
    calibration with no usable rates. A regrade that guesses at a missing
    input would be the same mistake in the other direction.
    """
    if _RATE_ADVISORY_MARK not in msg:
        return ("warning", msg)
    try:
        ra_rate, dec_rate = (abs(float(r)) for r in rates)  # type: ignore[misc]
    except (TypeError, ValueError):
        return ("warning", msg)
    if not (math.isfinite(ra_rate) and math.isfinite(dec_rate)) or dec_rate <= 0:
        return ("warning", msg)
    asymmetry = ra_rate / dec_rate
    if abs(asymmetry - 1.0) < 1e-6:
        # Equal rates: the engine compared the right two things.
        return ("warning", msg)
    try:
        dec_rad = float(cal.get("declination", _UNKNOWN_DECLINATION))
        x_rate = float(cal.get("x_rate", 0.0))
        y_rate = float(cal.get("y_rate", 0.0))
    except (TypeError, ValueError):
        return ("warning", msg)
    if dec_rad == _UNKNOWN_DECLINATION or abs(dec_rad) > _DEC_COMP_LIMIT_RAD:
        return ("warning", msg)
    if not (math.isfinite(x_rate) and math.isfinite(y_rate)) or y_rate == 0:
        return ("warning", msg)
    expected = math.cos(dec_rad) * asymmetry
    actual = x_rate / y_rate
    dec_deg = math.degrees(dec_rad)
    if abs(expected - actual) <= _MAX_CAL_RA_RATE_DRIFT:
        return ("info",
                f"calibration RA/Dec rate ratio {actual:.2f} at dec "
                f"{dec_deg:+.0f} is what this mount's own {asymmetry:.2f}x "
                f"guide-rate asymmetry predicts ({expected:.2f}), so the "
                f"engine's backlash advisory is an artefact of assuming both "
                f"axes pulse at one rate, and is not raised")
    return ("warning",
            f"Calibration completed but the RA/Dec rate ratio is {actual:.2f} "
            f"where this mount's {asymmetry:.2f}x guide-rate asymmetry and "
            f"cos(dec {dec_deg:+.0f}) predict {expected:.2f} — a gap the "
            f"asymmetry does not explain (large Dec backlash is the usual "
            f"cause)")


def _folded_ortho_deg(cal: dict) -> float:
    """A calibration's orthogonality deviation in degrees, Dec-parity folded.

    ONE implementation, shared by ``calibration_report`` (which shows it) and
    ``_cal_reusable`` (which now acts on it), because a rig whose Dec axis runs
    reversed calibrates with a raw ``y_angle_error`` near +-pi and is
    PERFECTLY SQUARE (GN-06). A second copy of this fold that drifted would
    refuse every reversed-Dec rig its calibration.
    """
    if "ortho_error" in cal:
        folded = float(cal["ortho_error"])
    else:
        folded = float(cal.get("y_angle_error", 0.0))
        if abs(folded) > math.pi / 2:
            folded = math.atan2(math.sin(folded - math.pi),
                                math.cos(folded - math.pi))
    return abs(math.degrees(folded))


def _night_now() -> str:
    """The night key of now: the one place the guider reads the clock for the
    far-off-pole latch (a test pins it)."""
    return night_key(time.time())


def stars_without_trails(stars):
    """``stars`` (``guide_star_find``'s dicts, brightest first) minus every
    detection on a satellite or aircraft trail (#1473), by the same rule that
    keeps a trail out of registration (``imaging.registration.without_trails``,
    #1450). A trail's peaks each pass the find and are as bright as stars, so
    the brightest-first list the host picks the calibration star from, and
    checks "is there a star at all" against, could be filled by them: a frame
    holding only a trail read as a frame with a guide star. The order of the
    survivors is kept; a frame with no such line comes back as it came in.

    The host's selections go through this. The engine's own acquisition
    (``select_primary`` in the Rust wheel) reads the raw frame and is not
    changed here."""
    if not stars:
        return stars
    from ..imaging.registration import without_trails
    from ..imaging.stars import Star
    proxies = [Star(x=float(s["x"]), y=float(s["y"]),
                    flux=float(s.get("mass") or 0.0),
                    hfr=float(s.get("hfd") or 0.0),
                    peak=float(s.get("peak") or 0.0)) for s in stars]
    kept = without_trails(proxies)
    if len(kept) == len(proxies):
        return stars
    keep = {id(p) for p in kept}
    return [s for s, p in zip(stars, proxies) if id(p) in keep]


def _nearest_within(stars: list[tuple[float, float]],
                    origin: tuple[float, float],
                    radius: float) -> tuple[float, float] | None:
    """The star nearest ``origin`` if it is within ``radius`` px, else None
    (#204). Nearest, not first: ``stars`` arrives brightest-first, and
    brightness order is exactly what a cloud or a saturation cut reshuffles."""
    best, best_d = None, None
    for x, y in stars:
        d = math.hypot(x - origin[0], y - origin[1])
        if best_d is None or d < best_d:
            best, best_d = (x, y), d
    if best is None or best_d > radius:
        return None
    return best


class GuidingStopped(DeviceError):
    """``stop_guiding`` reached a start that had not begun guiding yet.

    A ``DeviceError`` subclass so every existing caller already handles it — the
    ``guide`` lane wrapper (api/app.py ``_spawn``), the sequence engine's
    ``except Exception`` around ``start_guiding``, ``_maybe_recover_guiding``.
    Raising rather than returning quietly is the load-bearing part: a plan with
    ``escalation.require_guiding`` must escalate, because the night really is
    unguided, and a silent return would have let it shoot anyway. Its own type
    so a caller that cares can tell "the user stopped it" from "the mount could
    not calibrate"."""


def guide_algo_config() -> dict:
    """The persisted per-axis guide-algorithm selection (``AppConfig.guide``)
    as engine-config keys (``ra_algorithm`` / ``dec_algorithm`` /
    ``dec_guide_mode`` / ``blc_pulse_ms``), for the backend guider constructors
    (P2-T3; PRO-12 Tier 1 added the latter two). Defensive: any failure (no
    config store, an old config without the block) yields ``{}`` so
    ``_build_engine_config`` falls back to its dossier §15 defaults rather than
    raising during connect.

    Also carries the two HOST-side meridian-flip settings
    (``flip_requires_dec_flip``, ``recalibrate_after_pier_change``). They never
    reach the engine — ``_build_engine_config`` forwards an allowlist — but this
    is the one dict both guider factories (``build_native_guider`` below and
    ``sim_backend.native_guider``) spread into the constructor's config, so it
    is the only place a persisted setting can reach BOTH."""
    try:
        from ..config import config_store
        g = config_store.cfg().guide
        return {"ra_algorithm": g.ra_algorithm, "dec_algorithm": g.dec_algorithm,
                 "dec_guide_mode": g.dec_guide_mode, "blc_pulse_ms": g.blc_pulse_ms,
                 # GN-01: host-side flip policy (read in NativeGuider.__init__,
                 # stripped from the engine config by the allowlist).
                 "flip_requires_dec_flip": bool(g.flip_requires_dec_flip),
                 "recalibrate_after_pier_change":
                     bool(g.recalibrate_after_pier_change),
                 # GN-03: the re-lock thresholds. Also host-side — the SEQUENCE
                 # ENGINE is what acts on them; the guider carries them so a
                 # reader (UI, report) can see the rule the counters are
                 # measured against without a second config read.
                 "relock_limit": int(g.relock_limit),
                 "relock_window_min": float(g.relock_window_min),
                 # PRO-12 Tier 2 (T6): per-axis tunable overrides, exclude_none so
                 # an unset param stays an engine default (never sent as null) —
                 # an all-default GuideConfig emits empty sub-dicts here.
                 "ra_params": g.ra_params.model_dump(exclude_none=True),
                 "dec_params": g.dec_params.model_dump(exclude_none=True)}
    except Exception:  # pragma: no cover - defensive
        return {}


def _guide_scale_from_optics(guide_camera, optics) -> tuple[float, bool]:
    """(arcsec per UNBINNED guide pixel, known) for a guide camera and an Optics
    block. Unknown is the 1:1 pixel unit."""
    guide_fl = getattr(optics, "guide_focal_length_mm", None)
    px = getattr(guide_camera, "pixel_size_um", None)
    if guide_fl and guide_fl > 0 and px and px > 0:
        return 206.265 * float(px) / float(guide_fl), True
    return 1.0, False


def build_native_guider(guide_camera, telescope, *,
                        shares_the_imaging_sensor: bool = False):
    """Assemble a :class:`NativeGuider` over a guide camera and a mount.

    Lifted out of ``native_backend.native_guider`` so a caller that holds the
    two devices can build one even when they came from DIFFERENT backend
    sessions. On a real multi-vendor rig they usually did: a ZWO ASI guide
    camera opens a ``zwo-asi`` session while the mount opens ``zwo-am5``, and a
    session-local lookup then finds a camera with no mount and gives up. That is
    why a rig with a guide camera bolted on had no guider at all.

    Returns None when the native engine is unavailable or either device is
    missing — the same clean degrade the session accessor has always made.
    SYNC by contract (no I/O; it only instantiates)."""
    from ..providers import NATIVE_AVAILABLE
    if not NATIVE_AVAILABLE or guide_camera is None or telescope is None:
        return None
    # A real image_scale_arcsec from the configured guide-scope focal length and
    # the guide camera's pixel size, so on-sky RMS is reported in true arcsec.
    # Falls back to an explicitly reported assumption of 1.0 when either input
    # is missing. This affects calibration pulse sizing, not just display units.
    # The scale handed on is per UNBINNED pixel; the guider multiplies it by the
    # guide binning it is configured with (#1374).
    image_scale, image_scale_known = 1.0, False
    try:
        # PROFILE > GLOBAL, the same rule every other optics consumer applies
        # (#129: reading global config here left the GUIDE scale behind a
        # profile override, silently, because an unset guide FL just degrades).
        from ..profiles import active_profile, resolve_optics
        image_scale, image_scale_known = _guide_scale_from_optics(
            guide_camera, resolve_optics(active_profile()))
    except Exception:  # pragma: no cover - defensive; scale stays 1.0
        image_scale, image_scale_known = 1.0, False

    # #24: the profile id is read LAZILY. This can run inside connect_profile(),
    # and set_active_profile lands only AFTER that returns, so an id captured at
    # construction would be the profile being switched away FROM — which
    # silently disabled the whole calibration + PPEC persistence layer.
    def _active_profile_id() -> str | None:
        from ..profiles import active_profile
        return getattr(active_profile(), "id", None)

    # Guide-camera frame settings from the persisted config (2026-08-07): a
    # frozen constructor 2.0 s was the only exposure this loop could ever use,
    # and no UI could reach it. Defensive like guide_algo_config — an old
    # config without the fields degrades to the same historical values.
    cam_cfg: dict = {"exposure_s": 2.0}
    try:
        from ..config import config_store
        g = config_store.cfg().guide
        cam_cfg = {"exposure_s": float(g.exposure_s), "gain": int(g.gain),
                   "offset": int(g.offset), "binning": int(g.binning)}
    except Exception:  # pragma: no cover - defensive
        pass

    return NativeGuider(
        guide_camera, telescope,
        config={**cam_cfg, "image_scale_arcsec": image_scale,
                "image_scale_known": image_scale_known,
                "scale_from_optics": True,
                **guide_algo_config()},
        profile_id_resolver=_active_profile_id,
        shares_the_imaging_sensor=bool(shares_the_imaging_sensor))


class NativeGuider(Guider):
    """The native Rust-engine autoguider (spec §3.2/§5).

    Owns the exposure → ``process`` → ``pulse_guide`` → ``bus.publish("guide")``
    loop over a dedicated guide ``Camera`` and a pulse-guide-capable
    ``Telescope``. Implements the full ``Guider`` ABC; publishes the SAME
    ``GuideStats`` shape as ``guide/phd2.py``.
    """

    name = "AstroDeck native"
    #: Native-engine family (see Guider.provider_family): the status badge
    #: reports this guider as ``astrodeck`` (real rig) or ``sim`` (sim rig).
    provider_family = "native"
    #: The native engine can flip its calibration for a meridian flip (dossier
    #: §9 item 4) — the meridian-flip path (hub.meridian_flip) calls
    #: ``flip_calibration``; the guiding-START flip is the host contract below.
    can_flip_calibration = True
    #: GN-01 discard latch, declared on the CLASS as well as set in
    #: ``__init__``: the persistence layer's unit tests build a guider with
    #: ``NativeGuider.__new__`` (no devices needed), so every attribute the
    #: persistence methods read has to have a class-level answer.
    _cal_discarded: bool = False
    #: #210: when the guide loop last fed the PPEC model (wall epoch s), or
    #: None when this session has not fed it. ``_persist_gp_window`` stamps
    #: ``dumped_at`` with it; class-level for the same ``__new__`` reason.
    _gp_fed_at: float | None = None
    #: #700: the thread and event loop ``_engine`` was made on, which are the
    #: only ones that may drop it. Class-level for the same ``__new__`` reason.
    _engine_thread: int | None = None
    _engine_loop: "asyncio.AbstractEventLoop | None" = None
    #: #848/#849/#856 state, class-level for the same ``__new__`` reason.
    #: Instances assign their own dicts; ``_streaks`` None reads as "no
    #: streaks" and ``_saturated`` is created on first use.
    _probation: "_Probation | None" = None
    _streaks: dict | None = None
    _stop_reason: str = ""
    _first_dither_pending: bool = False
    _discard_epoch: int = 0
    _axis_limit_ms: dict = {"ra": _ENGINE_MAX_DURATION_MS,
                            "dec": _ENGINE_MAX_DURATION_MS}
    _blc_ms: int = 0
    _last_dec_dir_sent: str | None = None
    _scope_dec_rad: float = _UNKNOWN_DECLINATION
    _caps: dict | None = None
    _needs_cal_said: tuple | None = None
    #: #1384: the one reopen of a dropped guide camera a START may ask for.
    #: ``_reopen_armed`` is True only between the top of ``start_guiding`` and
    #: the moment its guide loop is created (the start and its calibration walk,
    #: never the loop); ``_camera_reopened`` is spent by the first ask.
    #: Class-level for the same ``__new__`` reason.
    _reopen_armed: bool = False
    _camera_reopened: bool = False
    #: #1374/#1375: arcsec per UNBINNED guide pixel, and whether it was derived
    #: from optics (the hub may refresh it) or declared by the caller.
    #: Class-level for the same ``__new__`` reason.
    _unbinned_scale: float = 1.0
    _scale_from_optics: bool = False

    def __init__(self, guide_camera: Camera, telescope: Telescope, *,
                 config: dict, profile_id: str | None = None,
                 profile_id_resolver=None,
                 shares_the_imaging_sensor: bool = False) -> None:
        self.cam = guide_camera
        self.tel = telescope
        #: True when ``guide_camera`` IS the rig's imaging camera (the OAG-style
        #: fallback native_backend allows when no guide camera is assigned).
        #: Only the caller that chose the camera can know this, so it is passed
        #: in rather than guessed. Read by ``guide_frame``: the idle preview
        #: must not repeatedly steal a sensor the imaging train is using.
        self.shares_the_imaging_sensor = bool(shares_the_imaging_sensor)
        self.config = dict(config or {})
        # Either a literal id (the sim's "sim", a test's fixed key) or a
        # zero-arg callable read lazily — see the ``profile_id`` property.
        self._profile_id = profile_id
        self._profile_id_resolver = profile_id_resolver

        self._engine = None
        self._loop_task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._start_lock = asyncio.Lock()

        # Guiding Assistant (design 2026-07-24): a one-shot measurement session
        # that runs in the EXCLUSIVE mount window (refused while guiding). Its
        # own stop-event (polled between measurement pulses) + the last cached
        # report (read back by GET /api/guide/assistant/report).
        self._assistant_stop = asyncio.Event()
        self._last_assistant_report: dict | None = None
        # MUTUAL EXCLUSION (review fix): the exclusive mount window is now
        # two-directional. ``run_guiding_assistant`` holds ``_start_lock`` for
        # its WHOLE duration (structural — a would-be starter cannot slip
        # between checks) and additionally raises this flag so an initiator that
        # arrives mid-run is REFUSED loudly instead of silently blocking for
        # minutes. Without it a sequence-engine ``start_guiding()`` (which
        # bypasses the HTTP lane entirely) could drive its calibration walk
        # while the assistant is pulsing N/S on the same mount and exposing the
        # same guide camera — garbage calibration rates for the rest of the night.
        self._assistant_active = False

        # Host-side guiding state. ``_active`` is our guiding INTENT (drives
        # stats().guiding together with the engine's own phase); ``_lost`` latches
        # a real, unrecoverable star loss so is_active() goes false (the recovery
        # contract). ``_reacquire`` counts consecutive star_lost frames.
        self._active = False
        self._lost = False
        #: The last loop ended because its star was lost and not found again
        #: (not a camera fault): the start's own error is then a
        #: ``GuideStarNotFound`` (#1488).
        self._star_lost_fatal = False
        self._reacquire = 0
        self._fault_frames = 0
        # WP-15 (#135) ORCHESTRATOR RULING: True for the span between a
        # REUSED calibration's begin_guiding() and its first real
        # "pulse"/"pulse_pair" dispatch -- the mount READ `start_guiding`
        # already proved on the reuse path says the link answers, not that
        # it can be MOVED. While this is set, `_guide_loop` withholds the
        # "calibrated and guiding" claim and the persisted-calibration write
        # until that first pulse actually succeeds, and falls back to a
        # fresh calibration (with a warning) if it does not -- see
        # `_guide_loop`. Always False for a fresh calibration, whose walk
        # already sent dozens of real pulses to get here.
        self._reuse_pulse_pending = False

        # GN-03 re-lock accounting. ``_lock_xy`` is the last LOCKED guide-star
        # position in guide-camera px. WP-41: a rebuilt wheel publishes the
        # engine's real lock through ``stats()["lock"]`` (``_note_lock`` reads
        # it as ``engine_lock``), so this is now a CACHE of that value once one
        # is known. An older wheel (or a test double) publishes no such key,
        # so this falls back to the pre-WP-41 behaviour: re-found from the
        # frame the host already has, only on the frames that matter -- the
        # session's first lock, each re-lock, and the first settled frame
        # after a dither moved it.
        # ``_relock_pending`` is raised by a ``star_lost`` and lowered by the
        # first frame that finds a star near the lock while the engine reports
        # a lock again; that transition IS the re-lock, and it is invisible to
        # every other signal the host has, because the error resets to zero
        # around the new star.
        self._lock_xy: tuple[float, float] | None = None
        self._relock_pending = False
        self._relocks = 0
        self._relock_arcsec_total = 0.0
        #: why the guider stopped ITSELF on re-lock displacement, or ""
        self._relock_stop_reason = ""
        self._relock_events: list[dict] = []
        # #204: consecutive re-lock frames on which the engine reported guiding
        # and no star lay within the search radius of ``_lock_xy``.
        self._relock_unconfirmed = 0
        # #219: how far a dither may have moved the engine's lock since
        # ``_lock_xy`` was measured. WP-41: once a wheel publishes the real
        # lock this is no longer load-bearing (``_note_lock`` reads the exact
        # post-dither value instead of estimating it), but it is cheap to keep
        # as a harmless extra margin and it IS still load-bearing for a wheel
        # that predates the field, which publishes neither the lock nor the
        # camera-frame shift, leaving the magnitude the only thing the host
        # can know; the re-lock radius widens by it until the first settled
        # frame re-measures the lock.
        self._lock_moved_px = 0.0
        # #1083: the lock star's flux and HFD over its last measured frames,
        # which a star re-acquired after a loss must match.
        self._identity = StarIdentity()

        # NOV-7: a small host hint set during the finding/calibrating steps
        # (which precede ``_active`` going True and are otherwise invisible to
        # ``_current_phase()``), and cleared once the guide loop owns the
        # phase. See ``_current_phase()`` for the full composition table.
        self._phase_hint: str | None = None

        # Dither settle coordination: ``dither`` opens the engine's settle window
        # and awaits ``_settle_done``; the guide loop's ``_sync_settle_window``
        # sets it when the window (which only ``dither`` opens) closes, tracked
        # via ``stats()["settling"]`` rather than any one frame's Action shape
        # (P2-T1 punch-list #3 — a fast-recenter frame, dossier §11.2, returns
        # an ordinary "pulse_pair" while the window is still open).
        self._settle_open = False
        self._settle_done = asyncio.Event()
        self._settle_error: str | None = None
        # #14: over-cap pulses ``_pulse`` limited to the mount's single-pulse
        # cap, counted by WHERE they happened ("settle" = inside a dither's
        # settle window, where the recenter step is over the cap by design;
        # "guide" = anywhere else, which the engine's own clamp makes
        # unreachable), plus whether the current window's one info line has
        # been said. Both belong to a session: ``start_guiding`` zeroes them.
        self._cap_clips = {"settle": 0, "guide": 0}
        self._settle_clip_said = False

        self._last_frame = None            # last exposed numpy frame (guide_frame)
        # ...and WHEN it was exposed (monotonic). ``guide_frame``'s idle branch
        # asks how old the cache is, not whether it exists: nothing ever empties
        # ``_last_frame`` (stop_guiding keeps it on purpose), so an emptiness
        # test froze the preview on the first frame the guider ever took.
        self._last_frame_at = 0.0
        # Single-flight for the idle preview exposure (see _idle_preview_frame).
        self._preview_task: asyncio.Task | None = None
        self._last_stats = GuideStats()
        # The accepted measurements of the last GUIDE_TRACE_S, as (t, ra, dec)
        # in the unit ``stats().recent`` uses: what ``guide_samples`` answers
        # from. The engine's own ring is 100 frames and the published list 120,
        # so an exposure of five minutes outruns both (#1146).
        self._trace: deque[tuple[float, float, float]] = deque()

        cfg = self.config
        self._exposure_s = float(cfg.get("exposure_s", _DEFAULT_EXPOSURE_S))
        self._gain = int(cfg.get("gain", _DEFAULT_GAIN))
        self._offset = int(cfg.get("offset", _DEFAULT_OFFSET))
        self._binning = int(cfg.get("binning", 1))
        # The configured scale is per UNBINNED pixel; ``_image_scale`` is the
        # effective arcsec per pixel of the binned frame the engine measures.
        self._unbinned_scale = float(cfg.get("image_scale_arcsec", 1.0))
        # Whether that scale is a REAL arcsec/px value (guide-scope focal length
        # + pixel size known, or the sim's declared plate scale) vs the 1:1
        # fallback the native backend uses when the guide-scope focal length is
        # unset. Drives GuideStats.is_arcsec so the UI never labels raw pixels as
        # arcsec (UX-15). Callers that know their scale is real set it True.
        self._image_scale_known = bool(cfg.get("image_scale_known", False))
        self._scale_from_optics = bool(cfg.get("scale_from_optics", False))
        self._image_scale = self._scale_at(self._binning)
        #: The mount's own per-axis guide rates (deg/s, RA then Dec) as last
        #: read from the driver, kept because `regrade_rate_advisory` needs
        #: them AFTER a calibration finishes and `_read_guide_rates` is an
        #: await on a device that may by then be busy. None until one is read.
        self._axis_guide_rates: tuple[float, float] | None = None
        # Mount-specific meridian-flip constant (PHD2's CalFlipRequiresDecFlip);
        # default False matches the common GEM. Used by BOTH the guiding-start
        # host contract and the meridian-flip ABC method.
        self._flip_requires_dec_flip = bool(cfg.get("flip_requires_dec_flip", False))
        # GN-01 (2026-09-06): RE-MEASURE the calibration after a pier-side
        # change rather than mirroring the stored one. Default True because on
        # the AM5N every flipped calibration ran the field away and every fresh
        # one guided. False restores the pre-GN-01 mirror path in full (the
        # guiding-start auto-flip AND the flip-and-persist in
        # ``flip_calibration``) for a mount known to want it.
        self._recalibrate_after_pier_change = bool(
            cfg.get("recalibrate_after_pier_change", True))
        # GN-03: the re-lock thresholds the SEQUENCE ENGINE enforces. Carried
        # here (never sent to the engine — the allowlist in
        # ``_build_engine_config`` strips them) so a reader of the guider can
        # see the rule its counters are measured against.
        self._relock_limit = int(cfg.get("relock_limit", 3))
        self._relock_window_min = float(cfg.get("relock_window_min", 10.0))
        # Latched by ``clear_calibration`` and by the meridian-flip discard:
        # while it is set, ``_persist_calibration`` writes nothing, so no later
        # stop or flip can resurrect a calibration the operator (or the flip)
        # threw away. Cleared only by a calibration this session actually
        # established — a fresh walk, or a persisted cal genuinely reused.
        self._cal_discarded = False
        # #1448: the night the mount was last judged FAR OFF THE POLE (the
        # resume ladder's first centring error beyond any tolerance), or None.
        # While it is tonight's key, ``_persist_calibration`` writes nothing: a
        # calibration measured on a mount 7 degrees off the pole describes a
        # geometry the next night will not have, and was saved and offered for
        # reuse on the 2026-12-07 resume. In memory only: a restart forgets it,
        # and so does the night.
        self._far_off_pole_night: str | None = None

        # #848: the calibration on probation (None when nothing is being
        # checked), and how many times the calibration has been discarded,
        # so a pass can tell whether a clear came in since it was armed.
        self._probation: _Probation | None = None
        self._discard_epoch = 0
        # #849: the per-axis capped streaks the runaway gate judges.
        self._streaks: dict[str, dict | None] = {"ra": None, "dec": None}
        #: Why the guider stopped ITSELF (runaway, failed probation, failed
        #: first dither), in fixed words, or "".
        self._stop_reason = ""
        #: The first dither after a calibration passed its probation decides
        #: whether that calibration is kept (#848, the issue's clause).
        self._first_dither_pending = False
        # #856.1: corrections at or over the axis limit, by direction, over the
        # guider's LIFETIME (never reset by a start: the engine diffs them
        # across each exposure).
        self._saturated = {d: 0 for d in _DIRECTIONS}
        # The engine's per-axis correction limits and BLC add-on, as
        # ``_build_engine_config`` last configured them.
        self._axis_limit_ms = {"ra": _ENGINE_MAX_DURATION_MS,
                               "dec": _ENGINE_MAX_DURATION_MS}
        self._blc_ms = 0
        self._last_dec_dir_sent: str | None = None
        # The declination last handed to the engine's ``set_scope_pointing``.
        self._scope_dec_rad = _UNKNOWN_DECLINATION
        self._caps: dict | None = None
        # (answer, monotonic time) of the last ``needs_calibration``: the
        # engine picked its start bound from it.
        self._needs_cal_said: tuple[bool, float] | None = None
        # #1071: the last 60 cycles and the calibration walk, written out when
        # a calibration is discarded, the star is lost or re-acquired, or five
        # pulses in a row hit the limit. The pier side is the one this guider
        # last read, which is what it believes, not what the mount does.
        self._fr = FlightRecorder()
        self._pier_believed = "unknown"
        self._probe_task: asyncio.Task | None = None
        # #1089: the mount model's mark from the end of the previous cycle,
        # and the task that reads the mount for this cycle's rate. One task at
        # a time, started after the cycle's pulse.
        self._model_mark_id: int | None = None
        self._model_task: asyncio.Task | None = None

    # ------------------------------------------------------- camera settings

    def camera_settings(self) -> dict:
        """The LIVE guide-frame settings — what the next exposure will use."""
        return {"exposure_s": self._exposure_s, "gain": self._gain,
                "offset": self._offset, "binning": self._binning}

    def set_camera_settings(self, *, exposure_s: float | None = None,
                            gain: int | None = None,
                            offset: int | None = None,
                            binning: int | None = None) -> dict:
        """Apply guide-camera settings to the RUNNING guider.

        Exposure, gain and offset are read per exposure, so they apply from the
        very next guide frame — mid-calibration, mid-guiding, whenever. That is
        the point: when the guide star fades behind haze the fix is a longer
        exposure NOW, not a restarted session.

        ``offset`` is here as of 2026-08-08 (#187). It was always APPLIED — the
        expose calls have passed ``self._offset`` since the loop was written —
        but no config field carried it and the route reported a literal 30, so
        the constructor default was the only value it could ever have.

        Binning is the exception: the calibration measured px/ms in the
        CURRENT binning's pixels, so changing it under an active session
        silently rescales every correction. Refused while active; applied
        freely when idle (the next calibration measures in the new scale).
        """
        if binning is not None and int(binning) != self._binning:
            if self.stats().guiding or self._phase_hint is not None:
                raise DeviceError(
                    "stop guiding before changing guide-camera binning — the "
                    "calibration was measured in the current binning's pixels "
                    "and every correction would silently rescale")
            self._binning = int(binning)
            self._image_scale = self._scale_at(self._binning)
            if self._image_scale_known:
                bus.log("info", f"native guider: guide binning {self._binning}, "
                        f"image scale now {self._image_scale:g} arcsec/px", "guide")
        if exposure_s is not None:
            self._exposure_s = float(exposure_s)
        if gain is not None:
            self._gain = int(gain)
        if offset is not None:
            self._offset = int(offset)
        return self.camera_settings()

    def _scale_at(self, binning: int) -> float:
        """Arcsec per guide pixel at ``binning``. A known scale is per unbinned
        pixel, so it grows with the binning; an unknown one is the 1:1 pixel unit
        and stays as it is."""
        if self._image_scale_known and self._unbinned_scale > 0:
            return self._unbinned_scale * max(1, int(binning))
        return self._unbinned_scale

    def _sky_px_divisor(self) -> int:
        """How many unbinned guide pixels one pixel of the frame taken spans
        (#1443). A setting quoted in unbinned pixels (the dither distance, the
        calibration distance floor) is a sky distance: divide it by this to get
        the pixels of the frame the engine sees. It follows ``_scale_at``: with
        no known scale the unit is the 1:1 pixel and nothing is rescaled."""
        if self._image_scale_known and self._unbinned_scale > 0:
            return max(1, int(self._binning))
        return 1

    def refresh_guide_scale(self, optics) -> None:
        """Re-derive the image scale from ``optics``, the guide optics that run NOW (#1375).

        A guider built while a profile is being activated read the profile being
        left (the active pointer moves after the build). The hub calls this once
        the pointer has moved. Only a scale that was derived from optics
        (``scale_from_optics``) is touched: a scale a caller declared (the
        simulator's plate scale) is not. A running or calibrating guider keeps
        its scale: its calibration was measured at it."""
        if not self._scale_from_optics:
            return
        if self.stats().guiding or self._phase_hint is not None:
            return
        scale, known = _guide_scale_from_optics(self.cam, optics)
        if (scale, known) == (self._unbinned_scale, self._image_scale_known):
            return
        self._unbinned_scale, self._image_scale_known = scale, known
        self._image_scale = self._scale_at(self._binning)
        if known:
            bus.log("info", f"native guider: image scale is now "
                    f"{self._image_scale:g} arcsec/px from the guide optics of "
                    "the profile just activated", "guide")
        else:
            bus.log("warning", "native guider: the profile just activated sets "
                    "no guide scale (guide focal length or camera pixel size "
                    "missing), so errors are in pixels", "guide")

    # ------------------------------------------------------------- profile key

    @property
    def profile_id(self) -> str | None:
        """The profile this guider's persisted calibration + PPEC model are
        keyed on, or None for "persist nothing" (every persistence path starts
        with that gate, and a profile-less rig still guides — it just
        recalibrates every start).

        Resolved LAZILY when the constructor was handed a resolver instead of a
        literal, which is what the native backend has to do: a session — and
        with it this guider — is built inside ``connect_profile()``, and
        ``set_active_profile`` runs only AFTER that returns (hub.py:754 then
        :771), so an id read at construction belongs to the profile being
        switched AWAY from.
        Memoized on the first non-None answer: a session lives for exactly one
        connect, so that answer is the profile that opened it, and a mid-session
        switch (which tears the session down anyway) cannot re-key files
        underneath a running guide loop."""
        pid = getattr(self, "_profile_id", None)
        if pid:
            return pid
        resolve = getattr(self, "_profile_id_resolver", None)
        if resolve is None:
            return pid
        # Never raise into a caller: this sits on the guiding-start path and on
        # the clear-calibration route, and a config store that cannot answer is
        # a "no profile", not a failure to guide.
        with contextlib.suppress(Exception):
            resolved = resolve()
            if resolved:
                self._profile_id = resolved
                return resolved
        return None

    @profile_id.setter
    def profile_id(self, value: str | None) -> None:
        # An explicit assignment wins outright — drop the resolver so it cannot
        # come back and overwrite what the caller pinned.
        self._profile_id = value
        self._profile_id_resolver = None

    def _profile_path(self, suffix: str = ".json"):
        """``CONFIG_DIR/guider/<profile><suffix>`` for the CURRENT profile.

        Through ``safe_id_path`` (the same guard ``profiles.py`` resolves its
        own store with), which raises ``KeyError`` for anything that is not a
        single contained filename component on either platform. Profile ids are
        uuid4-derived so nothing hostile can reach here today; this keeps that
        true the day an id becomes user-chosen. Every caller already treats a
        raise as "no persistence", so the refusal degrades the same way a
        missing file does."""
        from ..config import CONFIG_DIR
        from ..persist import safe_id_path
        return safe_id_path(CONFIG_DIR / "guider", str(self.profile_id), suffix)

    # --------------------------------------------------------------- lifecycle

    async def connect(self) -> None:
        """Verify prerequisites and mark connected. Refuses (actionable
        ``DeviceError``, spec §4) when the wheel is absent or the mount cannot
        pulse guide — never issues pulses that would silently go nowhere."""
        if not NATIVE_AVAILABLE or _native is None:
            raise DeviceError(
                "native guider unavailable: the astrodeck_native engine is not "
                "installed")
        if not getattr(self.tel, "can_pulse_guide", False):
            raise DeviceError(
                f"native guiding requires a pulse-guide-capable mount "
                f"({getattr(self.tel, 'name', 'mount')} reports CanPulseGuide = "
                f"False)")
        self.connected = True
        bus.log("info", "native guider connected", "guide")

    async def disconnect(self) -> None:
        await self.stop_guiding()
        for task in (self._probe_task, self._model_task):
            if task is not None and not task.done():
                task.cancel()
        self._probe_task = self._model_task = None
        # The guider is done, so its engine is too. NOT in ``stop_guiding``: a
        # stop is not the end of the guider, and the meridian flip stops it,
        # re-slews, and then asks THIS engine to mirror its calibration
        # (`flip_calibration`) before the restart builds the next one.
        self._release_engine()
        self.connected = False
        bus.log("info", "native guider disconnected", "guide")

    def _release_engine(self) -> None:
        """Let go of the engine on the thread that made it (#700). On that
        thread it is simply dropped, here and now. On any other (the cyclic
        collector's, through `__del__`) it is parked for the thread that made
        it, which is told through the loop it was made on when that loop is
        still running; a closed loop leaves it parked until that thread's next
        ``start_guiding``, which is no worse than the leak a wrong-thread
        drop is."""
        engine, self._engine = getattr(self, "_engine", None), None
        if engine is None:
            return
        owner = self._engine_thread
        if owner is None or owner == threading.get_ident():
            return                  # `engine` dies here, where it was made
        _PARKED_ENGINES.setdefault(owner, []).append(engine)
        # The parked list must hold the ONLY reference before the owning
        # thread is told: it can drain at once, while this thread is still in
        # here, and an engine this frame still named would then die here, on
        # the wrong thread, when it returned (seen in half the runs of the
        # test for this before the line below).
        del engine
        loop = self._engine_loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(drop_parked_engines)
            except Exception:       # noqa: BLE001 - a closed loop: next start
                pass

    def __del__(self) -> None:
        try:
            self._release_engine()
        except Exception:           # noqa: BLE001 - never raise out of a finaliser
            pass

    # ----------------------------------------------------------- start / stop

    async def start_guiding(self) -> None:
        """Select the star, calibrate, and begin guiding; returns once guiding
        is active (calibration complete + the engine in its guiding phase).

        Refuses while the Guiding Assistant owns the mount (the other half of
        the exclusive-window contract): the assistant is driving raw N/S pulses
        and exposing the guide camera, so a calibration walk started on top of
        it would measure nonsense rates. Checked BEFORE the lock so the common
        case fails fast and loud (a direct sequence-engine call would otherwise
        simply block behind the assistant's lock for minutes).

        #848: the calibration this start guides on, whether freshly walked or
        reused off disk, is ON PROBATION until it has guided
        ``PROBATION_FRAMES`` measured frames and passed the checks in
        ``_judge_frame``. This waits for that verdict inside the
        bound the engine wrapped this call in (``_await_probation``), so no
        frame is shot on an unproven calibration; a failed one is discarded
        and the start raises ``PROBATION_FAILED_MSG``. The claim "calibrated
        and guiding" and the persisted write both wait for the pass."""
        # The engine's bound runs from here, so the probation budget does too.
        t0 = time.monotonic()
        if self._assistant_active:
            raise DeviceError(
                "native guider: the Guiding Assistant is using the mount — "
                "stop it before starting guiding")
        async with self._start_lock:
            try:
                if self._assistant_active:  # pragma: no cover - lock makes this rare
                    raise DeviceError(
                        "native guider: the Guiding Assistant is using the mount — "
                        "stop it before starting guiding")
                # Already-active guard INSIDE the lock (milestone review I2): two
                # idle-state initiators (an API start racing a sequence-engine direct
                # call) would otherwise both pass an outside guard, serialize on the
                # lock, and BOTH calibrate — orphaning the first loop task. Checked
                # here, the second starter sees the first's active loop and returns.
                if (self._active and self._loop_task is not None
                        and not self._loop_task.done()):
                    return
                # ARM THE STOP FLAG FOR THIS RUN HERE, before the first await —
                # not on the way into the guide loop, where it used to be cleared.
                # A Stop pressed during the one-to-three-minute calibration walk was
                # then not merely ignored but ERASED, and guiding STARTED, on a rig
                # whose user had just pressed Stop with the mount pulsing. Cleared
                # here, "set" can only mean "arrived after this start began" — which
                # is exactly what Stop means — and nothing between this line and the
                # loop may clear it again (``_abort_if_stopped`` is the only reader).
                self._stop.clear()
                self._reopen_armed = True
                self._camera_reopened = False
                self._lost = False
                self._star_lost_fatal = False
                self._reacquire = 0
                self._fault_frames = 0
                self._settle_open = False
                self._cap_clips = {"settle": 0, "guide": 0}
                self._settle_clip_said = False
                # GN-03: a start is a fresh SESSION and its re-lock counters start
                # at zero. A recovery restart (the sequence engine's
                # ``_maybe_recover_guiding``, or the re-lock hold itself) comes
                # through this same call and is not distinguishable from an
                # operator's Start — nothing in the signature says which — so it
                # resets too, and the engine-side hold keeps its OWN window clock
                # rather than relying on these surviving a restart.
                self._lock_xy = None
                self._relock_pending = False
                self._relocks = 0
                self._relock_arcsec_total = 0.0
                self._relock_stop_reason = ""
                self._relock_events = []
                self._relock_unconfirmed = 0
                self._lock_moved_px = 0.0
                self._identity = StarIdentity()
                self._model_mark_id = None
                # #848/#849: a start is a new session for the probation, the
                # runaway streaks, the self-stop reason and the first-dither
                # clause, and the engine below starts with no memory of the
                # last Dec direction (``reset_guiding_state``), so neither
                # does the host. NOT the saturated counters: the engine diffs
                # those across each exposure, a restart included.
                self._probation = None
                self._streaks = {"ra": None, "dec": None}
                self._stop_reason = ""
                self._first_dither_pending = False
                self._last_dec_dir_sent = None
                self._caps = None
                # The bound the engine wrapped this start in: the short one
                # when ``needs_calibration`` just told it no walk was coming
                # (that is what made it pick 180 s), else the long one. One
                # answer serves one start.
                said = self._needs_cal_said
                self._needs_cal_said = None
                bound_s = (_GUIDE_START_BOUND_S
                           if (said is not None and said[0] is False
                               and t0 - said[1] <= _BOUND_HINT_S)
                           else _GUIDE_CALIBRATE_BOUND_S)
                # #210: the engine is rebuilt just below, so nothing has fed
                # ITS model yet. A reuse-path restore re-seeds this.
                self._gp_fed_at = None
                # #1384: a guide camera that already reads dropped is reopened
                # once, before a walk that could only fail on it.
                await self._reopen_dropped_camera()
                rates = await self._read_guide_rates()
                # Anything another thread's collector parked is ours to drop,
                # and this is the thread, before one more engine is made.
                drop_parked_engines()
                self._engine = _native.GuideEngine(self._build_engine_config(rates))
                self._trace.clear()
                self._engine_thread = threading.get_ident()
                self._engine_loop = asyncio.get_running_loop()

                # P2-T2 persistence READ side (dossier §8.4/§9): reuse the
                # profile's persisted calibration when it is still trustworthy
                # for THIS session rather than always driving a fresh
                # calibration walk — critical for _maybe_recover_guiding's
                # fast-restart contract after a real star loss
                # (sequence/engine.py:1908-1924), which would otherwise pay a
                # full ~20+ s recalibration on every recovery.
                persisted = self._load_persisted_calibration()
                # GN-01: the pier gate comes BEFORE the reuse, not after it. The
                # old order loaded the other side's calibration and handed it to
                # ``_maybe_flip_for_pier`` to mirror; on the AM5N that mirror ran
                # the field away twice in one night. Refusing here means the
                # default never mirrors a REUSED calibration at all.
                if (persisted is not None and self._recalibrate_after_pier_change
                        and await self._pier_changed_since(persisted)):
                    persisted = None
                reused = False
                # The live declination, read here because _cal_reusable is sync
                # and the cos(dec) arm below needs it (#18). A failed read
                # leaves None, which SKIPS that arm -- the same posture
                # _apply_scope_pointing takes with its UNKNOWN_DECLINATION
                # sentinel, because a dec we cannot read is not evidence that
                # the calibration has gone stale.
                current_dec_rad: float | None = None
                with contextlib.suppress(Exception):
                    _ra_now, _dec_now = await self.tel.get_position()
                    current_dec_rad = math.radians(float(_dec_now))
                if persisted is not None and self._cal_reusable(persisted, current_dec_rad):
                    # A start that reuses was bounded as one (the engine's
                    # needs_calibration asked the same questions).
                    bound_s = _GUIDE_START_BOUND_S
                    # WP-15 (#135): PROVE the mount is reachable before
                    # anything below claims a reuse. ``current_dec_rad`` just
                    # above, and every read inside
                    # ``_apply_scope_pointing``/``_pier_changed_since`` below,
                    # is wrapped in ``contextlib.suppress(Exception)`` on
                    # purpose -- an unreadable pier or declination must not
                    # cost a calibration walk by itself. Taken together,
                    # though, a mount that answers NOTHING at all passed every
                    # one of them: on 2026-09-23, with the serial link dead
                    # (#133), this path announced "calibrated and guiding"
                    # four times in a row -- each claim rewriting the
                    # persisted calibration file -- and each guide loop died
                    # on its first pulse 5.2-5.4 s later (#135).
                    #
                    # So the reuse path has to earn its claim with one
                    # UNSUPPRESSED, real mount read. Raising means the mount
                    # did not answer, and -- unlike the DeviceError/Exception
                    # split below, which tells "no guide star" apart from
                    # "corrupt persisted data" -- it falls back to a fresh
                    # calibration with a warning, the same way a corrupt
                    # persisted file already does. The fresh walk then proves
                    # the OTHER half of #135's claim on its own: its first
                    # ``cal_step`` sends a real (non-suppressed) pulse_guide,
                    # so a mount that answers reads but cannot actually be
                    # pulsed still fails loudly instead of guiding silently.
                    #
                    # This does NOT also send its own zero-duration pulse here
                    # as a second, standalone liveness probe (an earlier
                    # version of this fix did): the reuse path is exercised by
                    # ``_maybe_recover_guiding``'s fast-restart contract after
                    # a real star loss, which depends on reuse staying
                    # device-I/O-free when it succeeds (see the P2-T2 comment
                    # above, and ``test_native_guider_recovery.py``'s
                    # ``test_persisted_calibration_reused_across_guider_instances``,
                    # which asserts ZERO ``pulse_guide`` calls during a
                    # reuse-based start). Adding a write command there would
                    # pay for a mount round-trip on every fast restart and
                    # break that test, which this WP's owned files do not
                    # include.
                    mount_live = True
                    try:
                        await self.tel.get_position()
                    except Exception as e:
                        mount_live = False
                        bus.log("warning",
                                f"native guider: the mount did not answer "
                                f"while reusing a persisted calibration "
                                f"({e}); recalibrating instead", "guide")
                    if mount_live:
                        try:
                            # STAR-EXISTENCE PRECONDITION (fix round #2): mirror
                            # _calibrate's one-frame guide_star_find gate. Without
                            # it, a recovery restart during a PERSISTING occlusion
                            # "succeeds" instantly — the engine then sits in
                            # lock-establishment returning Idle forever with
                            # stats().guiding True (the staleness machinery is
                            # unreachable while lock is None), permanently silencing
                            # _maybe_recover_guiding's one-shot retry contract.
                            # Raising here keeps is_active() false so the recovery
                            # loop keeps firing until the star is really back.
                            # NOV-7: one "finding" tick before the star-find so the
                            # client has something to narrate during this otherwise
                            # silent step (D2 — one tick per phase transition).
                            self._phase_hint = "finding"
                            bus.publish("guide", **self.stats().__dict__)
                            frame = await self._expose()
                            stars, _meta = _native.guide_star_find(frame.data)
                            stars = stars_without_trails(stars)
                            if not stars:
                                raise GuideStarNotFound(
                                    "native guider: no guide star found — cannot "
                                    "start guiding")
                            # Strip the image_scale_arcsec SIDECAR key (fix round
                            # #1) before handing the dict to the engine —
                            # dict_to_cal reads required Cal keys only.
                            cal = {k: v for k, v in persisted.items()
                                   if k != "image_scale_arcsec"}
                            self._engine.load_calibration(cal)
                            # Live current scope pointing feeds RA dec-compensation
                            # (dossier §9 item 6, never persisted) independently of
                            # the reused Cal's own stored declination/pier — same
                            # call _calibrate() makes internally before completing
                            # a fresh calibration.
                            await self._apply_scope_pointing()
                            self._engine.begin_guiding()
                            self._trace.clear()
                            reused = True
                            # #848 (2026-10-08 ruling): a REUSED calibration is
                            # not trusted on the strength of the file either.
                            # On 2026-10-08 one ran RA away to 100 arcsec within
                            # a minute of "reusing persisted calibration". It
                            # goes through the same probation as a fresh walk,
                            # whose pass clears the GN-01 latch and re-saves it.
                            bus.log("info",
                                    f"native guider: reusing persisted calibration "
                                    f"for profile {self.profile_id}", "guide")
                            # A5 (P4-T1 ruling B): restore the persisted PPEC model
                            # window ONLY on the calibration-REUSE path (same profile +
                            # same calibration). A fresh calibration means the geometry
                            # changed, so the trained gear-time model no longer applies.
                            # No-op for a non-PPEC RA algorithm.
                            self._restore_gp_window()
                        except DeviceError:
                            # A real refusal (no star) propagates — recalibrating
                            # would fail on the same missing star anyway; the
                            # sequence engine's recovery loop retries later.
                            raise
                        except Exception as e:
                            # CORRUPT-PERSISTENCE HARDENING (fix round #3b): a
                            # persisted dict that passes the _cal_reusable gate
                            # fields can still fail the engine's own PyO3 field
                            # conversion (corrupt numerics). Never fatal — fall
                            # back to a fresh calibration.
                            bus.log("warning",
                                    f"native guider: could not reuse persisted "
                                    f"calibration ({e}); recalibrating", "guide")
                if not reused:
                    # blocks; raises on failure. The GN-01 latch is cleared
                    # only by the probation's pass (#848): an unproven walk
                    # has nothing it may write back yet.
                    await self._calibrate()
                # HOST CONTRACT (T8 / upstream mount.cpp:1338-1344): auto-flip the
                # calibration at guiding start if the mount's pier side differs from
                # the stored calibration's. A no-op for a fresh calibration (the
                # scope pointing already stamped the current pier); load-bearing
                # for a reused persisted calibration across a pier-side change.
                await self._maybe_flip_for_pier()
                # #848: neither a fresh walk nor a reused file is persisted or
                # claimed here any more. Both are on probation in the guide
                # loop (``_judge_frame``), and ``_probation_passed`` does both
                # once the calibration has held the star. A REUSED one also
                # keeps WP-15's (#135) first-pulse proof: the loop's first real
                # pulse must reach the mount, or it falls back to a fresh walk
                # (``_prove_reuse_with_first_pulse``). Neither path sends a
                # standalone probe pulse here.

                # LAST GATE. A Stop that landed during the walk is caught by the
                # walk's own polling; one that landed in the reuse path, the pier
                # check or the persist above has nothing else looking for it, and
                # this is the last point before the loop that would otherwise begin
                # guiding on top of it.
                self._abort_if_stopped("before guiding began")

                # NOV-7: the guide loop owns the phase from here on (via the
                # engine dict / _active) — clear the hint so a stale
                # "finding"/"calibrating" never outlives the transition it named.
                self._phase_hint = None
                self._reopen_armed = False      # the loop never reopens (#1384)
                self._active = True
                self._reuse_pulse_pending = reused
                self._probation = _Probation(discard_epoch=self._discard_epoch,
                                             armed_at=time.monotonic())
                self._loop_task = asyncio.create_task(self._guide_loop())
                # The verdict, inside the engine's bound for this start. A
                # failure raises from here; a spent budget leaves the check
                # running in the loop, which claims nothing until it passes.
                await self._await_probation(t0, bound_s)
                bus.publish("guide", **self.stats().__dict__)
            except BaseException:
                # A START THAT NEVER REACHED THE LOOP OWNS ITS OWN
                # CLEANUP. `_calibrate` clears the hint in its own
                # `finally`, but the REUSE path sets "finding" and relies
                # on the success line above to clear it — so a
                # start cancelled anywhere between them (the sequence
                # engine's `_bounded` cancels this coroutine on timeout)
                # left `_phase_hint` set for the rest of the session. That
                # is not cosmetic: `stats().phase` then narrates
                # "Finding the guide star" over an idle guider, GuideView
                # DIMS Start / Force Recalibrate / Stop on it, and
                # `set_camera_settings` refuses a binning change - so the
                # controls that would restart guiding after the cut are
                # exactly the ones that go away. Guarded on `_active`,
                # which only the last lines above set: once the loop is up
                # it owns the phase and this must not touch it.
                if not self._active:
                    self._phase_hint = None
                self._reopen_armed = False
                raise

    async def stop_guiding(self) -> None:
        # #210: did THIS stop end a live session? A loop task exists (running,
        # or dead after an honest death nobody has stopped yet), or guiding was
        # intended. Read before anything below clears them. An idle stop must
        # not persist the PPEC window: the engine object and its trained
        # window survive the stop that really ended the session, so a second
        # stop re-wrote the file, and S1-12's stand-down before every slew of a
        # guided plan (spec 5.6 step 2) made that second stop routine.
        ended_a_session = self._active or self._loop_task is not None
        self._active = False
        # The star-loss latch belongs to the session that lost the star. Nothing
        # cleared it until the NEXT start, so after a Stop the panel went on
        # reading "Guiding stopped — lost the guide star … Fix it, then Start
        # Guiding again" (guideNarration.ts) over a guider the user had already
        # stopped. AUDIT of the other latched host fields: `_reacquire`,
        # `_fault_frames` and `_settle_open` latch the same way but are read
        # only from inside the loop this call kills, and `start_guiding` resets
        # all three — `_lost` is the one that reaches a reader after a Stop,
        # because `stats()`/`_current_phase()` read it with no loop running.
        self._lost = False
        self._phase_hint = None
        # #848/#849: the same goes for a self-stop's reason, a probation in
        # progress (an unproven calibration is never written by a stop) and
        # the first-dither clause.
        self._probation = None
        self._stop_reason = ""
        self._first_dither_pending = False
        self._stop.set()
        task = self._loop_task
        self._loop_task = None
        loop_dead = False
        try:
            if task is not None:
                task.cancel()
                # #235: NOT ``suppress(CancelledError)`` around ``await task``.
                # A cancel of whoever called this stop is passed on to the loop
                # task it waits on, and the suppress ate it with the loop's
                # own, so the caller ran on past its cancel (into the slew
                # after a stand-down, say) while its canceller waited for it.
                # ``reap`` absorbs only the loop's end and raises the caller's
                # cancel, once the loop is dead.
                await reap(task)
            loop_dead = True
        finally:
            # Whether or not the caller was cancelled, guiding has stopped:
            # the loop is cancelled and nothing will restart it. So the rest
            # of the stop's bookkeeping runs on both paths; none of it awaits.
            # Unblock any dither waiter so a stop mid-dither raises rather
            # than hangs.
            if not self._settle_done.is_set():
                self._settle_error = self._settle_error or "guiding stopped"
                self._settle_done.set()
            if ended_a_session:
                if loop_dead:
                    # A5: save the trained PPEC model on stop, stamped with
                    # when the loop last fed it (the loop is dead now, so that
                    # cannot move).
                    self._persist_gp_window()
                else:
                    # A cancelled stop does only what others depend on (the
                    # waiter above, the publish below), not the optional work
                    # of a stop that finished: its canceller is waiting for it
                    # to end. So it saves nothing, and says so, because the
                    # model on disk is then older than this session.
                    bus.log("warning",
                            "native guider: the stop was cancelled while its "
                            "guide loop was ending; the PPEC model was not "
                            "saved", "guide")
            # The session is over and its feed time is in the file (or was
            # deliberately not written). Cleared so that nothing written later
            # can claim this session's feed as its own.
            self._gp_fed_at = None
            bus.publish("guide", **self.stats().__dict__)
        bus.log("info", "native guider stopped", "guide")

    def _abort_if_stopped(self, during: str) -> None:
        """Raise ``GuidingStopped`` when a Stop has arrived since this start
        cleared the flag (``start_guiding``), leaving the guider in a state the
        UI can narrate: no loop armed, no guiding intent, ``phase == "idle"``.

        Publishes that terminal tick itself rather than leaning on whoever set
        ``_stop`` having published one — the guide loop's own fatal paths set
        the same flag, so this is the only place that can promise the narration
        lands somewhere readable no matter which of them fired."""
        if not self._stop.is_set():
            return
        # Nothing here races the guide loop: every caller sits BEFORE the loop
        # is armed, which is the whole point of aborting here.
        self._active = False
        self._phase_hint = None
        self._last_stats = self.stats()
        bus.publish("guide", **self._last_stats.__dict__)
        msg = (f"native guider: stopped {during} — the mount is tracking, "
               f"not guiding")
        bus.log("info", msg, "guide")
        raise GuidingStopped(msg)

    # ------------------------------------------------------------ calibration

    async def _calibrate(self) -> None:
        """Locate the guide star, run the engine's calibration state machine
        (expose → ``process`` → ``pulse_guide``) until it completes, and stamp
        the mount's real scope pointing (OBLIGATION (e)). Raises ``DeviceError``
        on no-star / calibration-failed / timeout, and ``GuidingStopped`` when
        the user stops the start mid-walk."""
        try:
            # A Stop can already be waiting: ``start_guiding`` clears the flag
            # before its first await, and the rate read + engine build +
            # persistence read all run between that and here.
            self._abort_if_stopped("while starting the calibration")
            # #848: SETTLE BEFORE THE WALK. Every start that walks follows a
            # goto (target setup, a re-centre, a flip), and this mount's settle
            # loop says "stopped" about 1.5 s into a goto's tail. The polar arc
            # waits _SETTLE_AFTER_SLEW_S for the same reason; the walk waited
            # nothing, so its first legs could measure the mount's own settle
            # as guide-pulse motion. Stop-aware, so a Stop here is prompt.
            if _CAL_SETTLE_S > 0:
                self._phase_hint = "calibrating"
                bus.publish("guide", **self.stats().__dict__)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._stop.wait(),
                                           timeout=_CAL_SETTLE_S)
                self._abort_if_stopped(
                    "while the mount settled before the calibration")
            # NOV-7: one "finding" tick before the star-find (D2 — one tick per
            # phase transition; the guide loop already publishes per frame once
            # guiding).
            self._phase_hint = "finding"
            bus.publish("guide", **self.stats().__dict__)
            frame = await self._expose()
            stars, _meta = _native.guide_star_find(frame.data)
            stars = stars_without_trails(stars)
            if not stars:
                raise GuideStarNotFound(
                    "native guider: no guide star found — cannot calibrate")
            x0, y0 = float(stars[0]["x"]), float(stars[0]["y"])
            self._engine.begin_calibration(x0, y0)
            self._trace.clear()
            self._fr.begin_walk()
            # NOV-7: one "calibrating" tick right after the engine enters its
            # calibration state machine.
            self._phase_hint = "calibrating"
            bus.publish("guide", **self.stats().__dict__)
            # OBLIGATION (e): stamp real declination/pier onto the pending
            # calibration BEFORE it completes (patch_cal_from_scope applies it at
            # COMPLETE). declination/rotator are RADIANS at the PyO3 surface.
            await self._apply_scope_pointing()

            bus.log("info", "native guider calibrating", "guide")
            deadline = time.monotonic() + _CAL_TIMEOUT_S
            # The walk, NARRATED (2026-08-07): each cal_step below publishes
            # which leg, which pulse, and where the star has actually walked to
            # — a ~30-60 s operation that used to render as one busy button.
            # ``walk`` is the star's measured displacement from its calibration
            # origin, re-found per frame nearest to its LAST position (a
            # display-only fix: the engine's own tracking is internal, and a
            # sorted find could swap stars under noise). The plot this feeds is
            # how a human sees a bad calibration — an orthogonal L is a mount,
            # a smeared diagonal is flexure — before the report says so.
            cal_x, cal_y = x0, y0
            walk: list[list[float]] = [[0.0, 0.0]]
            cal_steps = 0
            # THE STAR-LOST BOUND (2026-08-08, measured on the rig). The engine
            # returns Idle and does NOT advance the state machine on a frame
            # where the calibration star is not found (engine.rs
            # ``ingest_calibrating``: ``star.filter(|s| s.found)`` -> Idle),
            # which mirrors upstream. Neither side bounded how long that could
            # go on: a real calibration took three steps in 11 s and then spun
            # silently for 174 s on Idle until the deadline, and reported
            # "calibration timed out" — a sentence with none of that in it.
            # Waiting a few frames is right (a star does flicker); waiting three
            # minutes is not, and the difference has to be a named failure.
            last_progress = time.monotonic()
            starless = 0
            last_leg: str | None = None
            last_dir: str | None = None
            # #848/#856.2: the walk per leg, for the geometry line a bad walk
            # is post-mortemed from: steps, pulse time, and where the star
            # stood when the leg began and ended.
            legs: list[dict] = []
            # #1071: the mount's model mark taken as the current leg began,
            # to be read against when the leg ends.
            leg_mark: int | None = None
            try:
                while True:
                    # THE WALK IS INTERRUPTIBLE. This runs before the deadline test
                    # and before the next exposure, and every leg loops back through
                    # it, so a Stop costs at most the one pulse already in flight —
                    # the mount stops moving and no guide loop is ever armed.
                    self._abort_if_stopped("during the calibration walk")
                    if time.monotonic() > deadline:
                        raise DeviceError(
                            "native guider: calibration timed out — "
                            + self._cal_evidence(cal_steps, walk, starless,
                                                 last_leg, last_dir))
                    frame = await self._expose()
                    action = self._engine.process(
                        frame.data, frame.timestamp, self._exposure_s)
                    kind = action["action"]
                    if kind == "cal_step":
                        cal_steps += 1
                        last_progress = time.monotonic()
                        starless = 0
                        last_leg = action.get("leg") or last_leg
                        last_dir = action.get("dir") or last_dir
                        here: tuple[float, float] | None = None
                        with contextlib.suppress(Exception):
                            found, _m = _native.guide_star_find(frame.data)
                            if found:
                                sx, sy = min(
                                    ((float(s["x"]), float(s["y"])) for s in found),
                                    key=lambda p: (p[0] - cal_x) ** 2
                                                  + (p[1] - cal_y) ** 2)
                                cal_x, cal_y = sx, sy
                                here = (sx, sy)
                                walk.append([round(sx - x0, 2), round(sy - y0, 2)])
                        leg_now = action.get("leg") or last_leg
                        if not legs or legs[-1]["leg"] != leg_now:
                            if legs:
                                legs[-1]["end"] = here
                                legs[-1]["model"] = await self._leg_step(
                                    leg_mark)
                            leg_mark = await self._leg_mark()
                            legs.append({"leg": leg_now, "steps": 0, "ms": 0,
                                         "start": here, "end": None,
                                         "model": None})
                        legs[-1]["steps"] += 1
                        legs[-1]["ms"] += int(action.get("ms") or 0)
                        self._fr.walk_step(cal_steps, leg_now, action.get("dir"),
                                           int(action.get("ms") or 0),
                                           (cal_x, cal_y))
                        bus.publish("guide", **self.stats().__dict__,
                                    cal={"leg": action.get("leg"),
                                         "dir": action.get("dir"),
                                         "ms": int(action.get("ms") or 0),
                                         "step": cal_steps,
                                         "walk": walk[-160:]})
                        await self.tel.pulse_guide(action["dir"], int(action["ms"]))
                        continue
                    if kind == "lock_lost":
                        reason = action.get("reason") or "calibration failed"
                        raise DeviceError(
                            f"native guider: calibration failed ({reason})")
                    # Idle (or any non-cal action): calibration is complete once a valid
                    # Cal is stored — the engine has already transitioned into its
                    # guiding phase (continuous star tracking is kept across the
                    # boundary). An Idle with no valid Cal is a momentary lost star
                    # mid-leg; keep exposing, but only for _CAL_STARLESS_S.
                    cal = self._engine.dump_calibration()
                    if cal and cal.get("is_valid"):
                        break
                    starless += 1
                    stalled = time.monotonic() - last_progress
                    # Narrate the wait as it happens. A calibration that is standing
                    # still looked exactly like one that was working: the walk plot
                    # kept its last point and no tick said otherwise.
                    if starless == 1 or starless % 5 == 0:
                        bus.publish("guide", **self.stats().__dict__,
                                    cal={"leg": last_leg, "dir": last_dir,
                                         "ms": 0, "step": cal_steps,
                                         "starless": starless,
                                         "walk": walk[-160:]})
                    if stalled > _CAL_STARLESS_S:
                        raise GuideStarNotFound(
                            "native guider: lost the calibration star — "
                            + self._cal_evidence(cal_steps, walk, starless,
                                                 last_leg, last_dir)
                            + ". A longer guide exposure or more gain is the usual "
                              "fix; check the guide scope's focus if raising both "
                              "does not find one")
            except GuidingStopped:
                raise
            except DeviceError:
                # A walk that failed says what it did before it stopped
                # (#848): the legs it walked and how far each moved the star.
                if legs and legs[-1]["end"] is None:
                    legs[-1]["end"] = (cal_x, cal_y)
                if legs and legs[-1].get("model") is None:
                    legs[-1]["model"] = await self._leg_step(leg_mark)
                self._fr.walk_end((cal_x, cal_y))
                self._fr.walk_legs(legs)
                bus.log("warning",
                        L_WALK_LEGS_HEAD
                        + _legs_summary(legs, self._walk_scale()), "guide")
                raise
            # The completing frame shows where the last leg's pulses left the
            # star.
            if legs:
                end = None
                with contextlib.suppress(Exception):
                    found, _m = _native.guide_star_find(frame.data)
                    if found:
                        end = min(((float(s["x"]), float(s["y"]))
                                   for s in found),
                                  key=lambda p: (p[0] - cal_x) ** 2
                                                + (p[1] - cal_y) ** 2)
                legs[-1]["end"] = end if end is not None else (cal_x, cal_y)
                legs[-1]["model"] = await self._leg_step(leg_mark)
                self._fr.walk_end(legs[-1]["end"])
                self._fr.walk_legs(legs)
            self._caps = None
            cal_now = {}
            with contextlib.suppress(Exception):
                cal_now = self._engine.dump_calibration() or {}
            for msg in (self._engine.calibration_advisories() or []):
                graded = regrade_rate_advisory(str(msg), cal_now,
                                               self._axis_guide_rates)
                if graded is None:  # pragma: no cover - defensive
                    continue
                level, text = graded
                bus.log(level, f"native guider calibration: {text}", "guide")
            self._log_cal_geometry(cal_now, legs)
            # #1084 / #1071: the walk stamped the pier side it STARTED on and
            # runs 220 to 355 s, and the AM5's pier read can change late after
            # a flip. Read it again now, with the same suppressed read
            # ``_apply_scope_pointing`` makes, and say so if the two differ.
            # Measurement only: the calibration keeps the walk-start stamp, so
            # a later reuse on the other side is refused by
            # ``_pier_changed_since`` rather than mirrored.
            start_pier = cal_now.get("pier_side")
            end_pier = None
            with contextlib.suppress(Exception):
                end_pier = (await self.tel.pier_side()).value
            if (start_pier not in (None, "unknown")
                    and end_pier not in (None, "unknown")
                    and end_pier != start_pier):
                bus.log("warning",
                        f"native guider: the mount's pier side read changed "
                        f"during the calibration walk ({start_pier} at the "
                        f"start, {end_pier} at the end); the calibration "
                        f"keeps the walk-start side ({start_pier}), so a "
                        f"later reuse on the other side is refused rather "
                        f"than mirrored", "guide")
            bus.log("info", "native guider calibration complete", "guide")
        finally:
            # The hint names a step that is over the moment this returns or
            # raises. Cleared only on the SUCCESS path (start_guiding's), a walk
            # that timed out or lost its star left every 2 s status frame
            # republishing "Calibrating the guider…" for the rest of the
            # session — and GuideView dims Start, Force Recalibrate and Stop on
            # that hint, so the two buttons that recover the rig went with it.
            self._phase_hint = None

    @staticmethod
    def _cal_evidence(steps: int, walk: list[list[float]], starless: int,
                      leg: str | None, direction: str | None) -> str:
        """What the calibration actually measured, as one sentence.

        Written because the rig's failure said "calibration timed out" and
        nothing else, while the loop was holding every number needed to
        diagnose it: how many pulses landed, which leg they were on, how far
        the star had walked, and how many frames in a row had no star at all.
        Those four separate the real causes from each other — no pulses at all
        is a mount that will not move, pulses with no walk is a mount that
        moves nothing, and a walk that stops with a starless run is what we
        actually had.
        """
        dx, dy = (walk[-1] if walk else [0.0, 0.0])
        moved = math.hypot(float(dx), float(dy))
        where = f" on the {leg}/{direction} leg" if leg else ""
        return (f"{steps} pulse(s){where}, the star walked {moved:.1f}px from "
                f"where it started, and the last {starless} frame(s) found no "
                f"star")

    def _log_cal_geometry(self, cal: dict, legs: list[dict]) -> None:
        """One info line per completed walk with the geometry the engine
        measured (#848, #856.2): both axis angles, both rates (beside the
        rates the mount's own guide rates predict), the orthogonality error,
        the declination and pier it was walked at, and the legs. Five bad
        walks on 2026-10-07 left only an advisory sentence each, so why they
        were bad could not be read back. Declination only (a catalog
        coordinate): never RA, altitude or azimuth. Never raises."""
        with contextlib.suppress(Exception):
            xa = math.degrees(float(cal.get("x_angle", 0.0)))
            ya = math.degrees(float(cal.get("y_angle", 0.0)))
            arcsec = self._image_scale_known and self._image_scale > 0
            per = (1000.0 * self._image_scale) if arcsec else 1000.0
            unit = "arcsec" if arcsec else "px"
            xr = abs(float(cal.get("x_rate", 0.0))) * per
            yr = abs(float(cal.get("y_rate", 0.0))) * per
            dec_rad = float(cal.get("declination", _UNKNOWN_DECLINATION))
            dec_known = dec_rad != _UNKNOWN_DECLINATION and abs(dec_rad) <= math.pi
            pra = pdec = ""
            rates = self._axis_guide_rates
            if arcsec and dec_known and rates:
                with contextlib.suppress(Exception):
                    ra_deg_s, dec_deg_s = (abs(float(r)) for r in rates)
                    pra = (f" (mount predicts "
                           f"{ra_deg_s * 3600.0 * math.cos(dec_rad):.2f})")
                    pdec = f" (mount predicts {dec_deg_s * 3600.0:.2f})"
            dec = f"{math.degrees(dec_rad):+.1f}" if dec_known else "unknown"
            bus.log("info",
                    f"{L_GEOMETRY_HEAD}RA axis {xa:+.1f} deg at {xr:.2f} "
                    f"{unit}/s{pra}, Dec axis {ya:+.1f} deg at {yr:.2f} "
                    f"{unit}/s{pdec}, orthogonality error "
                    f"{_folded_ortho_deg(cal):.1f} deg, dec {dec}, pier "
                    f"{cal.get('pier_side') or 'unknown'}; legs: "
                    f"{_legs_summary(legs, self._walk_scale())}", "guide")

    def _walk_scale(self) -> float | None:
        """Arcsec per px for the walk's lines, or None when it is not known."""
        if self._image_scale_known and self._image_scale > 0:
            return float(self._image_scale)
        return None

    async def _leg_mark(self) -> int | None:
        """Mark the mount's model as a calibration leg begins (#1071). None
        when the mount cannot say or the read failed or timed out: the leg
        then goes unmeasured, and the walk is not slowed past the bound. Holds
        no pulse lock (each pulse takes it) and never raises."""
        try:
            if not getattr(self.tel, "can_measure_model_step", False):
                return None
            return await asyncio.wait_for(self.tel.model_mark(),
                                          _MODEL_READ_TIMEOUT_S)
        except Exception:                       # noqa: BLE001 - never the walk
            return None

    async def _leg_step(self, mark: int | None) -> dict | None:
        """How far the mount's model moved since ``mark``, as differences and
        flags only (#1071), or None. Same bounds as ``_leg_mark``."""
        if mark is None:
            return None
        try:
            m = await asyncio.wait_for(self.tel.model_step_since(mark),
                                       _MODEL_READ_TIMEOUT_S)
            if not isinstance(m, dict):
                return None
            return {
                "ra_step_arcsec": float(m["ra_step_arcsec"]),
                "dec_step_arcsec": float(m["dec_step_arcsec"]),
                "seconds": float(m.get("seconds", 0.0)),
                "disturbed": bool(m.get("disturbed")),
                "disturbed_by": [str(n) for n in m.get("disturbed_by") or []],
            }
        except Exception:                       # noqa: BLE001 - never the walk
            return None

    async def _apply_scope_pointing(self) -> None:
        """Discharge OBLIGATION (e): stamp the mount's real declination + pier
        side onto the engine so the completing calibration carries them (and RA
        dec-compensation, dossier §9 item 6, has a real declination). Parity is
        left ``"unknown"`` — the sim mount does not report it and it is not used
        by the guiding math (only by the flip logic/advisories).

        DEC-READ SENTINEL (fix round #4): a failed ``get_position`` stamps the
        engine's ``UNKNOWN_DECLINATION`` sentinel, NOT 0.0 — the engine then
        SKIPS RA dec-compensation entirely (upstream: ``GetDeclinationRadians``
        returns ``UNKNOWN_DECLINATION`` on any pointing failure and dec comp is
        skipped when either declination is unknown, mount.cpp:1380-1381). A
        0.0 default on the REUSE path (where the persisted ``cal.declination``
        is real) would silently boost the RA rate by
        ``cos(cal_dec)/cos(0)`` — 2x at a dec-60° calibration."""
        dec_rad = _UNKNOWN_DECLINATION
        pier = "unknown"
        with contextlib.suppress(Exception):
            _ra, dec_deg = await self.tel.get_position()
            dec_rad = math.radians(float(dec_deg))
        with contextlib.suppress(Exception):
            pier = (await self.tel.pier_side()).value
        self._pier_believed = pier
        self._engine.set_scope_pointing(
            dec_rad, pier, "unknown", "unknown", 0.0, self._binning)
        # #849: the capability the runaway gate judges against follows the
        # engine's own RA compensation, which reads this declination.
        self._scope_dec_rad = dec_rad
        self._caps = None

    async def _pier_changed_since(self, cal: dict, *,
                                  announce: bool = True) -> bool:
        """GN-01: has the mount changed pier side since ``cal`` was measured?

        Answers False whenever it cannot KNOW (either side unreadable or
        "unknown"), because the consequence of a True here is a calibration
        walk: an unreadable pier must not cost the operator one on every
        recovery restart. Logs the refusal itself, so the reason a walk is
        running appears in the same place the reuse would have been announced.

        ``announce=False`` for ``needs_calibration``'s read-only probe: it asks
        the same question a few seconds BEFORE the start does, and the operator
        wants "recalibrating" in the log once, next to the walk, not twice.

        Same guarded read as ``_maybe_flip_for_pier`` below — deliberately, so
        the two never disagree about what the mount said."""
        cal_pier = cal.get("pier_side")
        if cal_pier in (None, "unknown"):
            return False
        cur = None
        with contextlib.suppress(Exception):
            cur = (await self.tel.pier_side()).value
        if cur in (None, "unknown") or cur == cal_pier:
            return False
        if announce:
            bus.log("info",
                    f"native guider: mount pier side changed ({cal_pier}->{cur}) "
                    f"since the persisted calibration; recalibrating", "guide")
        return True

    async def needs_calibration(self) -> bool:
        """Whether the next ``start_guiding`` will drive a CALIBRATION WALK.

        Asks exactly the questions ``start_guiding`` asks, through the same
        helpers, so the two cannot answer differently: the GN-01 discard
        latch, a persisted file, ``_cal_reusable``, and the pier gate
        (silently — the start itself logs that one). Anything that would make
        the reuse path refuse means a walk. The pier gate goes LAST here only
        because it is the one that talks to the mount, and there is no point
        asking hardware about a calibration already ruled out.

        Read-only. It exposes nothing new; it just lets the sequence engine
        bound the start it is about to make with the RIGHT number instead of
        the 180 s that cut a fresh walk in half on 2026-09-07 (see
        ``Guider.needs_calibration``). Never raises — the caller reads a raised
        exception as "cannot say", which lands on the roomier bound anyway.

        #848: it reads the LIVE declination, as ``start_guiding`` does, so the
        #18 cos(dec) arm of ``_cal_reusable`` runs in both. Without it a file
        walked at +34.4 was "reuse" here (180 s bound) and "walk" in the start,
        and a walk that overran 180 s was a SafetyAbort that ended the night.
        The answer is remembered for the start that follows
        (``_needs_cal_said``), which bounds its probation wait by it.
        """
        if self._cal_discarded:
            return self._said_needs(True)
        persisted = self._load_persisted_calibration()
        if persisted is None:
            return self._said_needs(True)
        # The same suppressed read start_guiding makes: a failed read skips
        # the declination arm in both.
        current_dec_rad: float | None = None
        with contextlib.suppress(Exception):
            _ra_now, _dec_now = await self.tel.get_position()
            current_dec_rad = math.radians(float(_dec_now))
        if not self._cal_reusable(persisted, current_dec_rad, announce=False):
            return self._said_needs(True)
        if (self._recalibrate_after_pier_change
                and await self._pier_changed_since(persisted, announce=False)):
            return self._said_needs(True)
        # A REUSE STILL EXPOSES ONE FRAME AND RUNS A STAR-FIND before it loads
        # the calibration, and that is inside the 180 s bound by a wide margin
        # (one guide exposure). No walk.
        return self._said_needs(False)

    def _said_needs(self, answer: bool) -> bool:
        """Remember a ``needs_calibration`` answer and when it was given."""
        self._needs_cal_said = (answer, time.monotonic())
        return answer

    async def _maybe_flip_for_pier(self) -> None:
        """Guiding-start auto-flip host contract (T8; upstream
        mount.cpp:1338-1344). Compares the stored calibration's pier side with
        the mount's current pier side and flips when they differ so guiding
        never runs the mount away from the star.

        GN-01 left this exactly as it was, but it is now unreachable for a
        REUSED calibration under the default: ``start_guiding`` refuses the
        reuse on a pier change first (``_pier_changed_since``), so the only
        calibration this ever sees is a fresh one already stamped with the
        mount's side when its walk started. #1084: that stamp can be stale by
        the end of a 220 to 355 s walk if the mount's pier read changed late,
        and mirroring a correct fresh calibration runs RA away. So this now
        returns at once with ``recalibrate_after_pier_change`` on (the
        default); a stale stamp is then refused at the next reuse by
        ``_pier_changed_since``. It acts only with the setting off — the
        mirror path, kept for a mount whose flip really is a clean geometric
        mirror."""
        if self._recalibrate_after_pier_change:
            return
        cal = self._engine.dump_calibration()
        if not cal or not cal.get("is_valid"):
            return
        cal_pier = cal.get("pier_side")
        if cal_pier in (None, "unknown"):
            return
        cur = None
        with contextlib.suppress(Exception):
            cur = (await self.tel.pier_side()).value
        if cur in (None, "unknown"):
            return
        if cur != cal_pier:
            flipped = self._engine.flip_calibration(self._flip_requires_dec_flip)
            bus.log("info",
                    f"native guider: mount pier side changed "
                    f"({cal_pier}->{cur}) since calibration; flipped calibration "
                    f"({flipped})", "guide")

    # -------------------------------------------------------------- guide loop

    async def _prove_reuse_with_first_pulse(self, action: dict) -> None:
        """`_guide_loop`'s handling of the FIRST "pulse"/"pulse_pair" action
        after a REUSED calibration's ``begin_guiding()`` (#135, WP-15
        orchestrator ruling): dispatch it exactly as any other pulse, and
        only once it SUCCEEDS does the reused calibration earn the
        "calibrated and guiding" claim and the persisted-calibration write
        that `start_guiding` deferred. ``_reuse_pulse_pending`` is cleared
        either way, so this runs at most once per start.

        A mount that answered the earlier READ gate but cannot actually be
        PULSED (#135's own incident: a link that degrades between the read
        and the first command) falls back to a FRESH calibration here,
        in-place, rather than leaving the loop guiding on an unproven claim
        or simply dying: ``_calibrate`` runs its own walk (which issues its
        own real, unsuppressed pulses, proving the mount a second, harder
        way) and leaves ``self._engine`` already in its guiding phase once
        it completes, so the loop's ``while`` simply continues on the next
        exposure. If ``_calibrate`` itself also fails, that raises out of
        here into `_guide_loop`'s own outer handler, which ends the loop the
        same way any other fatal start-up failure does.

        Never sends a standalone probe pulse of its own: ``action`` is the
        SAME action the engine already computed for this frame, the one
        `_guide_loop` would have dispatched anyway.

        #848: the claim and the write no longer follow the first pulse. The
        reused calibration is on probation like any other, and
        ``_probation_passed`` claims and saves it. A fallback walk restarts
        that probation in place (the start may be waiting on it), so the walk
        is judged from its own first guided frame."""
        self._reuse_pulse_pending = False
        try:
            await self._dispatch(action)
        except Exception as e:
            bus.log("warning",
                    f"native guider: the mount did not answer its first "
                    f"pulse on a reused calibration ({e}); recalibrating "
                    f"instead", "guide")
            await self._calibrate()
            await self._maybe_flip_for_pier()
            self._streaks = {"ra": None, "dec": None}
            p = self._probation
            if p is None:
                p = self._probation = _Probation(
                    discard_epoch=self._discard_epoch,
                    armed_at=time.monotonic())
            else:
                p.discard_epoch = self._discard_epoch
                p.armed_at = time.monotonic()
                p.frames = p.loop_frames = 0
                p.pulsed = False
                p.tail.clear()
                p.errs_px.clear()

    async def _guide_loop(self) -> None:
        """Per-frame guide loop: expose → ``process`` → dispatch the Action →
        publish stats. Runs until cancelled (stop_guiding/disconnect) or a real
        star loss latches ``_lost``."""
        try:
            while not self._stop.is_set():
                # #684: give the event loop a turn on EVERY frame. Under
                # ASTRODECK_FAST_TEST the sim's exposure dwell is 0, so
                # ``_expose`` never suspends, and a frame that dispatches no
                # pulse (``idle``, ``settle``, the fault-frame ``continue``
                # below) has no await of its own: the pulse's sim dwell was the
                # one yield in a frame, so a stretch of non-pulse frames hung
                # the whole test PROCESS instead of failing it. Here and not in
                # ``_expose`` on purpose: a test that replaces ``_expose`` with
                # a non-suspending fake would otherwise hang again. On a rig
                # every frame is a real exposure, so this costs nothing there.
                # (A cancel arriving at this await is the ``except
                # asyncio.CancelledError: raise`` below.)
                await asyncio.sleep(0)
                try:
                    frame = await self._expose()
                except DeviceError as e:
                    # A1 (final-branch-review I2): a fully-exhausted exposure is
                    # ONE lost frame. Consecutive exhaustions past the budget mean
                    # a wedged camera — die loudly through the existing honest-death
                    # path (bus error names the device fault; guiding=False;
                    # is_active goes false so the sequence engine's recovery sees
                    # it). The engine's own star-lost _REACQUIRE_BUDGET is unchanged.
                    self._fault_frames += 1
                    if self._fault_frames >= _FAULT_FRAME_BUDGET:
                        bus.log("error",
                                f"native guider: guide camera fault — stopping "
                                f"({e})", "guide")
                        self._lost = True
                        self._active = False
                        self._stop.set()
                        # Refresh the cached snapshot before publishing, like
                        # every other loop exit (the star-lost fatal path falls
                        # through to the loop bottom's `_last_stats = stats()`)
                        # — so stats()'s defensive cached-fallback can never
                        # hand a caller a stale guiding=True from before this
                        # death (a-t2-review Minor).
                        self._last_stats = self.stats()
                        bus.publish("guide", **self._last_stats.__dict__)
                        break
                    bus.log("warning",
                            f"native guider: lost frame to camera fault "
                            f"({self._fault_frames}/{_FAULT_FRAME_BUDGET})", "guide")
                    continue
                self._fault_frames = 0
                # #210: the model's clock is the last frame the engine MEASURED.
                # A loop starved of frames (a hung exposure) never gets here,
                # which is why this is stamped here and not when the file is
                # written. What counts as measured is the engine's own record
                # (``_measurement_mark``), never the Action kind (a #210
                # follow-up): ``idle`` is also the lock frame and both
                # rejects, and a dead-reckoned PPEC frame is a ``pulse_pair``
                # it measured nothing for. Both marks are read with no await
                # between them and ``process``, so a moved mark is this
                # frame's.
                mark = self._measurement_mark()
                action = self._engine.process(
                    frame.data, frame.timestamp, self._exposure_s)
                marked = self._measurement_mark()
                measured = marked not in (mark, None)
                if mark is not None and marked is not None \
                        and marked[0] < mark[0]:
                    # The engine cleared its ring inside this frame (a reset
                    # boundary of its own): the trace goes with it.
                    self._trace.clear()
                if measured:
                    self._gp_fed_at = time.time()
                    self._note_sample()
                rec = self._record_cycle(action, measured)
                # #849/#848: THE GUIDER JUDGES ITS OWN CORRECTIONS, on its own
                # cadence, before this frame's pulse goes out: the runaway
                # gate and the calibration probation. It runs whether or not a
                # sequence is running or paused, which is the point (#849: the
                # only detectors rode the engine's frame loop). True means it
                # stopped itself and the pulse is NOT sent.
                if self._judge_frame(action, measured):
                    break
                # BEFORE the dispatch: a pulse action resets ``_reacquire``,
                # and the re-lock this is looking for is exactly the frame on
                # which that happens (GN-03).
                self._note_lock(action, frame, measured)
                if self._lost:
                    # The re-lock check stopped the guider on this frame: the
                    # correction it computed is aimed at the star just
                    # refused, and is not sent.
                    break
                if (self._reuse_pulse_pending
                        and action["action"] in ("pulse", "pulse_pair")):
                    await self._prove_reuse_with_first_pulse(action)
                else:
                    await self._dispatch(action)
                self._schedule_model_read(rec)
                self._sync_settle_window(action)
                self._last_stats = self.stats()
                bus.publish("guide", **self._last_stats.__dict__)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # pragma: no cover - defensive
            bus.log("error", f"native guide loop stopped on error: {e}", "guide")
            self._active = False
            self._stop.set()
            # Fail any dither() waiter FAST (milestone review M1): the loop that
            # drives the settle window is dead, so without this a dither in
            # flight would hang out its full settle timeout.
            if not self._settle_done.is_set():
                self._settle_error = self._settle_error or f"guide loop error: {e}"
                self._settle_done.set()
            bus.publish("guide", **self.stats().__dict__)

    # ------------------------------------------------ flight recorder (#1071)

    def _record_cycle(self, action: dict, measured: bool) -> dict | None:
        """Open this cycle's record in the flight recorder, from the engine's
        own stats, and return it (None when it could not be opened). The star's
        shape is recorded on a measured frame only: the engine keeps the last
        accepted star's shape across a frame it rejected. Total: it runs on
        every guide frame and must never stop the loop."""
        try:
            s = self._engine.stats()
            err = None
            if measured and s.get("recent"):
                r = s["recent"][-1]
                err = (float(r[1]), float(r[2]))
            asked = []
            kind = action.get("action")
            if kind == "pulse":
                asked = [{"dir": action.get("dir"), "ms": action.get("ms")}]
            elif kind == "pulse_pair":
                asked = [{"dir": p.get("dir"), "ms": p.get("ms")}
                         for p in (action.get("ra"), action.get("dec")) if p]
            shape = self._star_shape(s) if measured else None
            return self._fr.begin_cycle(
                star=s.get("tracking"), lock=s.get("lock"), snr=s.get("snr"),
                hfd=shape[1] if shape else None,
                flux=shape[0] if shape else None,
                err_px=err, scale=self._image_scale,
                scale_known=self._image_scale_known, action=str(kind),
                asked=asked, pier=self._pier_believed, measured=measured)
        except Exception:                       # noqa: BLE001 - total
            return None

    @staticmethod
    def _star_shape(stats: dict) -> tuple[float, float] | None:
        """``(flux, hfd)`` of the star the engine last accepted, from a stats
        dict, or None when the wheel publishes none or holds no star."""
        flux, hfd = stats.get("star_flux"), stats.get("star_hfd")
        if flux is None or hfd is None:
            return None
        try:
            return float(flux), float(hfd)
        except (TypeError, ValueError):
            return None

    def _schedule_model_read(self, rec: dict | None) -> None:
        """Ask the mount, off the guide loop, how far its model moved since the
        previous cycle, for ``rec`` (#1089). After the cycle's pulse, so no
        read sits between a frame and its correction; one at a time, so a slow
        mount skips a cycle instead of queueing reads behind it."""
        try:
            task = self._model_task
            if rec is None or (task is not None and not task.done()):
                return
            if not getattr(self.tel, "can_measure_model_step", False):
                return
            self._model_task = asyncio.get_running_loop().create_task(
                self._read_model_step(rec))
        except RuntimeError:        # no running loop: nothing to read on
            pass

    async def _read_model_step(self, rec: dict) -> None:
        """The mount model's movement since the last mark, recorded on ``rec``
        as a rate, then a new mark for the next cycle. Differences only: the
        readings stay in the driver (#140). Total."""
        try:
            step = await self._leg_step(self._model_mark_id)
            self._fr.note_model_step(rec, step)
            self._model_mark_id = await self._leg_mark()
        except Exception:                       # noqa: BLE001 - total
            self._model_mark_id = None

    def dump_flight_recorder(self, event: str) -> None:
        """Write the ring to ``captures/guide/<night>/`` and say so in the
        night log (``FlightRecorder.dump``). Safe to call from anywhere."""
        try:
            cal = None
            with contextlib.suppress(Exception):
                cal = self._engine.dump_calibration()
            self._fr.dump(event, scale=self._image_scale,
                          scale_known=self._image_scale_known,
                          pier=self._pier_believed, calibration=cal)
        except Exception:                       # noqa: BLE001 - total
            pass

    def _schedule_probe(self, label: str) -> None:
        """Ask the mount whether it is really tracking, off the guide loop
        (#1071). One at a time; a probe that is already running covers it."""
        try:
            task = self._probe_task
            if task is not None and not task.done():
                return
            self._probe_task = asyncio.get_running_loop().create_task(
                self._run_probe(label))
        except RuntimeError:        # no running loop: nothing to probe on
            pass

    async def _run_probe(self, label: str) -> None:
        since = None
        with contextlib.suppress(Exception):
            from .. import hub as _hubmod
            since = _hubmod.hub.minutes_since_flip()
        await tracking_probe.run_probe(self.tel, label, since_flip_min=since)

    def _measurement_mark(self) -> tuple[int, float] | None:
        """Where the engine's record of accepted measurements stands: how many
        entries ``stats()["recent"]`` holds and the timestamp of the newest,
        or None when it holds none or cannot be read.

        ``engine.rs`` writes ``recent`` from one place a guiding frame can
        reach, ``push_recent`` on the accept path (``ingest_guiding`` step 5),
        after the mass and distance gates. The lock-establishing frame, a mass
        reject, a distance reject and a dead-reckoned lost-star frame
        (``deduce_move``, a real pulse under PPEC) all return before it, so
        the mark moving across one ``process()`` is the engine's evidence that
        this frame's measurement was accepted.

        Both halves are needed. The window is capped at 100 entries, so once
        it is full an accepted frame leaves the length where it was and moves
        only the newest timestamp. Below the cap the length moves even when
        two frames carry one timestamp: ``time.time()`` on Windows moves in
        system-timer ticks of up to 15.6 ms, and stamps frames that come
        closer together than that alike.

        Two accepted frames never reach the RA algorithm, and they count here:
        a fast-recenter step (the recenter replaces the algorithm's move, and
        its Action is a ``pulse_pair`` like any other) and the frame on which
        a settle window fails (``lock_lost``, ``settle_timeout``). Both fall
        within the settle after a dither, so the stamp can run at most that
        long past the model's last point."""
        try:
            recent = self._engine.stats().get("recent") or []
            if not recent:
                return None
            return len(recent), float(recent[-1][0])
        except Exception:  # pragma: no cover - defensive; no evidence either way
            return None

    # ------------------------------------------- runaway gate and probation

    def _noise_px(self) -> float:
        """The fixed, pessimistic per-axis frame noise, in engine px."""
        if self._image_scale_known and self._image_scale > 0:
            return _GUIDE_NOISE_ARCSEC / self._image_scale
        return _GUIDE_NOISE_PX_UNSCALED

    def _axis_caps_px(self) -> dict[str, float] | None:
        """How far one correction at each axis limit moves the star, in engine
        px, by the engine's own model: the limit times the calibrated rate,
        RA compensated for declination exactly as engine.rs
        ``effective_x_rate`` does (``x_rate / cos(cal_dec) * cos(cur_dec)``
        with the current dec clamped to +-89 deg, or plain ``x_rate`` when
        either dec is unknown or the calibration is past 60 deg). Cached until
        its inputs change; None when it cannot be computed. Never raises."""
        if self._caps is not None:
            return self._caps
        try:
            cal = self._engine.dump_calibration() or {}
            x_rate = abs(float(cal["x_rate"]))
            y_rate = abs(float(cal["y_rate"]))
            cal_dec = float(cal.get("declination", _UNKNOWN_DECLINATION))
            cur_dec = float(self._scope_dec_rad)
            x_eff = x_rate
            if (cal_dec != _UNKNOWN_DECLINATION
                    and cur_dec != _UNKNOWN_DECLINATION
                    and abs(cal_dec) <= _DEC_COMP_LIMIT_RAD):
                cur = max(-_DEC_COMP_MAX_DEC_RAD,
                          min(_DEC_COMP_MAX_DEC_RAD, cur_dec))
                x_eff = abs(x_rate / math.cos(cal_dec) * math.cos(cur))
            limits = self._axis_limit_ms or {}
            caps = {"ra": float(limits.get("ra", _ENGINE_MAX_DURATION_MS)) * x_eff,
                    "dec": float(limits.get("dec", _ENGINE_MAX_DURATION_MS)) * y_rate}
            if not all(math.isfinite(v) and v > 0 for v in caps.values()):
                return None
        except Exception:
            return None
        self._caps = caps
        return caps

    def _meaningful(self, axis: str) -> bool:
        """Whether a capped request on ``axis`` is evidence by itself: only
        when one capped correction moves the star at least three noise
        sigmas. On a weaker axis seeing alone can ask for the limit."""
        caps = self._axis_caps_px()
        return (caps is not None
                and caps[axis] >= _MEANINGFUL_NOISE_RATIO * self._noise_px())

    def _growth_px(self, axis: str) -> float:
        """G: how much the error on ``axis`` must grow over a capped streak
        before the guider calls it a runaway. Two capped pulses' worth (so the
        guider's own pulses are plausibly the cause), and never under three
        sigmas of a two-frame difference (so seeing alone makes it with
        p = 0.0013)."""
        floor = _GROWTH_NOISE_SIGMAS * math.sqrt(2.0) * self._noise_px()
        caps = self._axis_caps_px()
        if caps is None:
            return floor
        return max(_GROWTH_CAPS * caps[axis], floor)

    def _saturated_axes(self, action: dict) -> dict[str, str]:
        """``{axis: direction}`` for each correction this action asks for at
        or over its axis limit."""
        kind = action.get("action")
        out: dict[str, str] = {}
        with contextlib.suppress(Exception):
            if kind == "pulse":
                d, ms = action["dir"], int(action["ms"])
                if d in _DIRECTIONS and self._at_limit(d, ms):
                    out[self._axis_of(d)] = d
            elif kind == "pulse_pair":
                for key in ("ra", "dec"):
                    p = action.get(key)
                    if p and p.get("dir") in _DIRECTIONS \
                            and self._at_limit(p["dir"], int(p["ms"])):
                        out[self._axis_of(p["dir"])] = p["dir"]
        return out

    def _latest_axis_errors_px(self) -> tuple[float, float] | None:
        """|RA| and |Dec| error of the engine's newest accepted measurement,
        in ENGINE px (not the arcsec ``GuideStats``), or None."""
        try:
            r = self._engine.stats()["recent"][-1]
            return abs(float(r[1])), abs(float(r[2]))
        except Exception:
            return None

    def _unit(self) -> tuple[float, str]:
        if self._image_scale_known and self._image_scale > 0:
            return self._image_scale, "arcsec"
        return (self._image_scale if self._image_scale > 0 else 1.0), "px"

    def _judge_frame(self, action: dict, measured: bool) -> bool:
        """Judge one guide frame BEFORE its correction is sent (#849, #848).
        True when the guider has stopped itself and the pulse must not go out.

        1. The runaway gate, per axis. A streak is the run of consecutive
           measured frames asking for a correction at the axis limit in one
           direction; it trips when the streak has already sent
           ``RUNAWAY_PULSES`` pulses and the error on that axis has grown by
           at least ``_growth_px`` since the streak began. A direction change
           or an uncapped frame ends the streak; an unmeasured frame neither
           counts nor resets it.
        2. The probation, while one is armed, counting frames from the first
           correction that reached the mount: at ``PROBATION_FRAMES``
           measured frames it fails if any of the last ``PROBATION_TAIL``
           asked for the limit on an axis where that is evidence
           (``_meaningful``), or if an open streak has grown by G; else it
           passes. It also fails past ``PROBATION_WALL_S`` or
           ``PROBATION_MAX_LOOP_FRAMES`` loop frames without a verdict."""
        sat = self._saturated_axes(action)
        p = self._probation
        errs = self._latest_axis_errors_px() if measured else None
        if self._streaks is None:
            self._streaks = {"ra": None, "dec": None}
        streaks = self._streaks
        if errs is not None:
            for i, axis in enumerate(("ra", "dec")):
                e = errs[i]
                s = streaks.get(axis)
                if axis in sat:
                    if s is not None and s["dir"] == sat[axis]:
                        s["len"] += 1
                    else:
                        s = streaks[axis] = {"dir": sat[axis], "len": 1,
                                             "e0": e}
                    if s["len"] == RUNAWAY_PULSES and self._probation is None:
                        # #1071: five at the limit in a row, mid-run, is
                        # recorded while the run is still going. Exactly
                        # once per streak: the length passes 5 only once.
                        self.dump_flight_recorder("limit-streak")
                    if (s["len"] >= RUNAWAY_PULSES + 1
                            and e - s["e0"] >= self._growth_px(axis)):
                        self._stop_for_runaway(axis, s, e)
                        return True
                    if s["len"] >= RUNAWAY_PULSES + 1 and self._on_another_star(
                            axis, s):
                        return True
                else:
                    streaks[axis] = None
        if p is None or p.verdict is not None:
            return False
        if p.pulsed:
            p.loop_frames += 1
            if errs is not None:
                p.frames += 1
                p.tail.append(any(self._meaningful(a) for a in sat))
                p.errs_px.append(errs)
        if time.monotonic() - p.armed_at >= PROBATION_WALL_S:
            self._probation_failed(
                f"{_PROB_FAIL_HEAD} (not proven within "
                f"{PROBATION_WALL_S:.0f} s: {p.frames} of {PROBATION_FRAMES} "
                f"frames checked)")
            return True
        if p.frames >= PROBATION_FRAMES:
            k = sum(1 for t in p.tail if t)
            if k:
                limit = max((int((self._axis_limit_ms or {}).get(a, 0))
                             for a in ("ra", "dec")), default=0)
                self._probation_failed(
                    f"{_PROB_FAIL_HEAD} ({k} of the last {PROBATION_TAIL} "
                    f"corrections at the {limit} ms limit)")
                return True
            grown = self._grown_streak(errs)
            if grown is not None:
                axis, g, n = grown
                scale, unit = self._unit()
                self._probation_failed(
                    f"{_PROB_FAIL_HEAD} (the {axis.upper() if axis == 'ra' else 'Dec'} "
                    f"error grew {g * scale:.1f} {unit} over {n} corrections "
                    f"at the limit)")
                return True
            # Frames count only from the first correction that REACHED the
            # mount (``_Probation.pulsed``), which also discharges WP-15's
            # (#135) rule for a reused calibration: no claim before the loop's
            # first real pulse has gone through.
            self._probation_passed()
            return False
        if p.loop_frames >= PROBATION_MAX_LOOP_FRAMES:
            self._probation_failed(
                f"{_PROB_FAIL_HEAD} (only {p.frames} of {p.loop_frames} "
                f"frames measured the star)")
            return True
        return False

    def _on_another_star(self, axis: str, streak: dict) -> bool:
        """Whether a streak at the axis limit is running on a star that is not
        the lock star, by the same identity check a re-lock gets (#1083); if
        so the guider has stopped itself and the pulse must not go out. Where
        the error is heading says nothing here: a wrong star's error shrinks
        as the mount chases the old lock. Never raises."""
        try:
            shape = self._star_shape(self._engine.stats())
            other = self._identity.mismatch(*shape) if shape else ""
        except Exception:                       # noqa: BLE001 - no evidence
            return False
        if not other:
            return False
        limit = int((self._axis_limit_ms or {}).get(axis,
                                                    _ENGINE_MAX_DURATION_MS))
        self._stop_for_relock(
            f"{streak['len'] - 1} corrections in a row at the {limit} ms "
            f"limit, {streak['dir']}, on a star that is not the lock star "
            f"({other})")
        return True

    def _grown_streak(self, errs) -> tuple[str, float, int] | None:
        """An open streak whose axis error has grown by G: ``(axis, growth,
        pulses)``, or None."""
        if errs is None or not self._streaks:
            return None
        for i, axis in enumerate(("ra", "dec")):
            s = self._streaks.get(axis)
            if s is None:
                continue
            g = errs[i] - s["e0"]
            if g >= self._growth_px(axis):
                return axis, g, s["len"]
        return None

    def _probation_passed(self) -> None:
        """The calibration held the star: claim it, save it (unless a clear
        came in since it was armed) and arm the first-dither clause."""
        p, self._probation = self._probation, None
        if p is None:
            return
        if p.discard_epoch == self._discard_epoch:
            self._cal_discarded = False
            self._persist_calibration()
        self._first_dither_pending = True
        scale, unit = self._unit()
        n = len(p.errs_px) or 1
        rms_ra = math.sqrt(sum(e[0] ** 2 for e in p.errs_px) / n) * scale
        rms_dec = math.sqrt(sum(e[1] ** 2 for e in p.errs_px) / n) * scale
        bus.log("info",
                f"native guider: the calibration held the star for {p.frames} "
                f"cycles ({rms_ra:.1f}/{rms_dec:.1f} {unit} RMS RA/Dec, no "
                f"correction at the limit on a strong axis)", "guide")
        bus.log("info", "native guider calibrated and guiding", "guide")
        p.verdict = "pass"
        p.done.set()

    def _probation_failed(self, line: str) -> None:
        self._stop_for_bad_calibration(PROBATION_STOP_REASON, line)

    def _stop_for_runaway(self, axis: str, streak: dict, e: float) -> None:
        scale, unit = self._unit()
        limit = int((self._axis_limit_ms or {}).get(axis,
                                                    _ENGINE_MAX_DURATION_MS))
        line = (f"native guider stopped, calibration discarded: its "
                f"corrections drove the star away ({streak['len'] - 1} in a "
                f"row at the {limit} ms limit, {streak['dir']}, "
                f"{streak['e0'] * scale:.0f} to {e * scale:.0f} {unit})")
        self._stop_for_bad_calibration(RUNAWAY_STOP_REASON, line)

    def _stop_for_bad_calibration(self, reason: str, line: str) -> None:
        """The guider stops ITSELF because its calibration is not holding the
        star (runaway, failed probation, failed first dither), and discards
        that calibration (R2). Not ``_lost``: this is not a lost star, and the
        phase says "stopped" with ``stop_reason``. ``is_active()`` goes false,
        so the sequence engine's recovery re-centres and walks a new one. A
        dither waiting on the settle window fails now, not in 90 s."""
        bus.log("error", line, "guide")
        # #1071: the cycles behind this sentence, written BEFORE the clear
        # (which empties the calibration the file summarises), and a look at
        # whether the mount is really tracking now that no pulse is pending.
        runaway = reason == RUNAWAY_STOP_REASON
        self.dump_flight_recorder("cal-discarded-runaway" if runaway
                                  else "cal-discarded-not-held")
        self._schedule_probe("runaway" if runaway else "calibration discarded")
        self._stop_reason = reason
        self._first_dither_pending = False
        self.clear_calibration()
        self._active = False
        self._stop.set()
        if not self._settle_done.is_set():
            self._settle_error = self._settle_error or "guiding stopped itself"
            self._settle_done.set()
        p, self._probation = self._probation, None
        if p is not None and p.verdict is None:
            p.verdict = line
            p.done.set()
        self._last_stats = self.stats()
        bus.publish("guide", **self._last_stats.__dict__)

    async def _await_probation(self, t0: float, bound_s: float) -> None:
        """Wait for the probation's verdict inside the bound the engine
        wrapped ``start_guiding`` in (``bound_s``, from ``t0``), less
        ``_START_MARGIN_S``. A pass returns; a failure raises
        ``PROBATION_FAILED_MSG``; a Stop raises ``GuidingStopped``; a loop that
        died without a verdict raises ``PROBATION_LOOP_DIED_MSG``. A spent
        budget returns with the check still running in the loop, which claims
        nothing until it passes. A cancel stops the loop before it propagates:
        a loop must not outlive a start that did not finish."""
        p, task = self._probation, self._loop_task
        if p is None or task is None:
            return
        budget = bound_s - _START_MARGIN_S - (time.monotonic() - t0)
        if budget <= 0:
            bus.log("info", L_CONTINUES, "guide")
            return
        waiter = asyncio.ensure_future(p.done.wait())
        try:
            await asyncio.wait({waiter, task}, timeout=budget,
                               return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            if p.verdict != "pass":
                self._abandon_probation(task)
                bus.log("info", L_CANCEL, "guide")
                await reap(task)
            raise
        finally:
            if not waiter.done():
                waiter.cancel()
        if p.verdict == "pass":
            return
        # Read BEFORE _end_failed_start, which sets _stop itself. _stop alone
        # cannot tell a Stop from a crash: the loop's own generic except sets
        # it too. stop_guiding is the only thing that takes the task away or
        # cancels it.
        user_stopped = task.cancelled() or self._loop_task is not task
        if p.verdict is not None:
            await self._end_failed_start(task)
            raise DeviceError(PROBATION_FAILED_MSG)
        if task.done() or user_stopped:
            await self._end_failed_start(task)
            if user_stopped:
                self._abort_if_stopped("while the calibration was being checked")
            # A loop that died because its star was lost for good is the guide
            # camera seeing no star (#1488): its own type, same words.
            if getattr(self, "_star_lost_fatal", False):
                raise GuideStarNotFound(PROBATION_LOOP_DIED_MSG)
            raise DeviceError(PROBATION_LOOP_DIED_MSG)
        bus.log("info", L_CONTINUES, "guide")

    def _abandon_probation(self, task: asyncio.Task) -> None:
        """Synchronous half of a cancelled start: nothing here can be
        interrupted."""
        self._active = False
        self._probation = None
        self._phase_hint = None
        self._stop.set()
        task.cancel()
        if self._loop_task is task:
            self._loop_task = None

    async def _end_failed_start(self, task: asyncio.Task) -> None:
        self._active = False
        self._probation = None
        self._stop.set()
        if self._loop_task is task:
            self._loop_task = None
        await reap(task)

    def _first_dither_failed(self) -> None:
        """The first dither after a probation pass did not settle: the
        calibration is not trusted (#848, the issue's own criterion)."""
        if self._first_dither_pending and self._active:
            self._stop_for_bad_calibration(PROBATION_STOP_REASON,
                                           L_FIRST_DITHER)
        self._first_dither_pending = False

    async def _dispatch(self, action: dict) -> None:
        kind = action["action"]
        reason = action.get("reason")

        # Settle-timeout lock_lost (dither only, dossier §12): the star
        # itself was never lost — the guider's settle window blew its
        # deadline. Skip `_handle_lock_lost`'s star-loss/fatal accounting
        # entirely; guiding resumes on the next frame regardless.
        # `_sync_settle_window` (called after this by `_guide_loop`) closes
        # the window and wakes the `dither()` awaiter with this reason.
        if kind == "lock_lost" and reason == "settle_timeout":
            return

        if kind in ("pulse", "pulse_pair"):
            # Applies uniformly whether this pulse is a normal per-axis-
            # algorithm correction or a fast-recenter direct move (dossier
            # §11.2) — the host does not need to tell them apart, it just
            # dispatches the pulse either way.
            self._reacquire = 0
            await self._pulse(action)
        elif kind == "cal_step":
            # Not expected outside calibration, but honor it defensively.
            await self.tel.pulse_guide(action["dir"], int(action["ms"]))
        elif kind == "idle":
            pass  # lock-establishment / recovering frame — no correction
        elif kind == "lock_lost":
            await self._handle_lock_lost(reason)
        # kind == "settle": no host action (dossier §12; the host waits) —
        # falls through with no branch matched.

    def _engine_settling(self) -> bool:
        """Whether the engine's settle window (dither, dossier §12) is
        currently open — the authoritative state, independent of any single
        frame's dispatched Action. A fast-recenter frame (dossier §11.2)
        returns an ordinary ``pulse_pair`` while the window stays open, so
        the Action alone cannot answer this."""
        if self._engine is None:
            return False
        try:
            return bool(self._engine.stats().get("settling", False))
        except Exception:  # pragma: no cover - defensive
            return False

    def _current_phase(self, engine_stats: dict | None = None) -> str:
        """Compose the plain-language narration phase (NOV-7 design doc §1.3)
        from state already tracked host-side — first match wins:

            lost -> (active & settling) -> (active & engine guiding) ->
            _phase_hint -> active (loop up, lock not yet established, ==
            "finding") -> idle

        ``engine_stats`` lets ``stats()`` pass its already-fetched engine dict
        so this doesn't re-query the engine on the hot per-frame path; callers
        without one (the finding/calibrating transition ticks) leave it None
        and this fetches its own when it actually needs the ``guiding`` key."""
        if self._lost:
            return "lost"
        # #848/#849: the guider stopped ITSELF (runaway, failed probation,
        # failed first dither). Not a lost star, and not idle either:
        # ``GuideStats.stop_reason`` says which, and nothing moves the mount.
        if not self._active and self._stop_reason:
            return "stopped"
        # A calibration on probation is still being proven. "calibrating" is
        # one of the engine's GUIDE_MOUNT_BUSY_PHASES, so a run holds its
        # shutter while the check runs.
        if self._active and self._probation is not None:
            return "calibrating"
        # Gated on _active for the same reason `stop_guiding` clears `_lost`:
        # the settle window is engine state that only the guide LOOP closes
        # (`_sync_settle_window`), so a Stop pressed mid-dither cancels the one
        # thing that would ever have shut it, and an ungated read left the panel
        # narrating "Settling after the move…" over a stopped guider forever.
        if self._active and self._engine_settling():
            return "settling"
        if self._active and self._engine is not None:
            s = engine_stats
            if s is None:
                try:
                    s = self._engine.stats()
                except Exception:  # pragma: no cover - defensive
                    s = {}
            if bool(s.get("guiding", False)):
                return "guiding"
        if self._phase_hint:
            return self._phase_hint
        if self._active:
            return "finding"
        return "idle"

    def _sync_settle_window(self, action: dict) -> None:
        """Wire the ``dither()`` settle-wait handshake (``_settle_open``/
        ``_settle_done``) to the REAL engine settle lifecycle (P2-T1
        punch-list #3) via ``stats()["settling"]``, rather than inferring
        window state from a single frame's Action shape — a fast-recenter
        frame (dossier §11.2) returns an ordinary ``pulse_pair`` while the
        window stays open, which the old ``action == "settle"`` toggle would
        have misread as "settled" on the very first recenter pulse."""
        if self._engine_settling():
            self._settle_open = True
            return
        # Outside a window, the next one is a NEW window and gets its own
        # over-cap line (#14). Cleared on every frame outside a window, not
        # only on the one that closes it: the first clipped step of a dither is
        # dispatched before this method has ever seen that window open, so the
        # latch must not depend on having seen it.
        self._settle_clip_said = False
        if not self._settle_open:
            return  # no window was open; nothing to close
        self._settle_open = False
        if (action.get("action") == "lock_lost"
                and action.get("reason") == "settle_timeout"):
            self._settle_error = "settle timed out"
        self._settle_done.set()

    async def _pulse(self, action: dict) -> None:
        """Apply a single-axis pulse or a (RA, Dec) pulse pair (dossier §7:
        up to two pulse-guides per accepted frame). A pulse longer than the
        mount's cap is limited to it here (``_limit_to_mount_cap``).

        #856.1: every correction at or over the axis limit is COUNTED here, by
        direction, before the cap is applied, so a runaway's exactly-at-cap
        pulses are no longer invisible (``_note_saturated``)."""
        if action["action"] == "pulse":
            await self._send_pulse(action["dir"], int(action["ms"]))
            return
        ra = action.get("ra")
        dec = action.get("dec")
        if ra:
            await self._send_pulse(ra["dir"], int(ra["ms"]))
        if dec:
            await self._send_pulse(dec["dir"], int(dec["ms"]))

    async def _send_pulse(self, direction: str, ms: int) -> None:
        """Count, cap and send one guide correction; remember the last Dec
        direction SENT (the BLC judgement reads it)."""
        self._note_saturated(direction, ms)
        sent = self._limit_to_mount_cap(direction, ms)
        self._fr.add_pulse(direction, ms, sent, self._at_limit(direction, ms))
        await self.tel.pulse_guide(direction, sent)
        if direction in ("north", "south"):
            self._last_dec_dir_sent = direction
        p = self._probation
        if p is not None:
            p.pulsed = True

    @staticmethod
    def _axis_of(direction: str) -> str:
        return "ra" if direction in ("east", "west") else "dec"

    def _judged_ms(self, axis: str, direction: str, ms: int) -> int:
        """The correction the engine's ALGORITHM asked for, in ms. On a Dec
        reversal against the last Dec pulse sent, the engine adds the static
        backlash pulse (engine.rs BLC) and clamps to max(limit, blc), so that
        add-on is taken out before the request is judged at the limit."""
        if (axis == "dec" and self._blc_ms > 0
                and self._last_dec_dir_sent not in (None, direction)):
            return max(0, int(ms) - self._blc_ms)
        return int(ms)

    def _at_limit(self, direction: str, ms: int) -> bool:
        axis = self._axis_of(direction)
        limits = self._axis_limit_ms or {}
        limit = int(limits.get(axis, _ENGINE_MAX_DURATION_MS))
        return self._judged_ms(axis, direction, ms) >= limit

    def _note_saturated(self, direction: str, ms: int) -> None:
        """Count one dispatched correction at or over its axis limit."""
        if direction not in _DIRECTIONS or not self._at_limit(direction, ms):
            return
        counts = getattr(self, "_saturated", None)
        if counts is None:
            counts = self._saturated = {d: 0 for d in _DIRECTIONS}
        counts[direction] = counts.get(direction, 0) + 1

    def saturated_pulses(self) -> dict[str, int]:
        """Corrections at or over the axis limit this guider has sent, by
        direction, over its lifetime (#856.1). The engine diffs two reads
        across an exposure."""
        counts = getattr(self, "_saturated", None) or {}
        return {d: int(counts.get(d, 0)) for d in _DIRECTIONS}

    def _mount_pulse_cap_ms(self) -> int | None:
        """The longest single pulse the mount delivers
        (``Telescope.max_pulse_ms``), or None when it publishes none (Alpaca,
        the sim, PHD2's path). Only a finite number that is at least 1 ms
        counts: a Mock or a string attribute must not become a 1 ms cap, a NaN
        or an infinity must not reach ``int()`` (it raises, and an error out of
        a pulse ends the guide loop), and 0.5 must not become a cap of 0 ms
        that zeroes every over-length pulse."""
        cap = getattr(self.tel, "max_pulse_ms", None)
        if (isinstance(cap, bool) or not isinstance(cap, (int, float))
                or not math.isfinite(cap)):
            return None
        cap = int(cap)
        return cap if cap > 0 else None

    def _limit_to_mount_cap(self, direction: str, ms: int) -> int:
        """Return the pulse length to send: ``ms``, or the mount's cap when
        ``ms`` is over it. #14.

        The AM5 driver clips an over-cap pulse itself (``_capped_ms``) and
        warns, at most once a minute. Across three pulled night logs every one
        of those 50 events was a dither: ``dither()`` shifts the lock and the
        engine's fast recenter (a recovery move, so it bypasses the per-axis
        duration clamps) asks for the whole offset in one pulse, the driver
        clips it, and the guide loop closes the rest over the next frames. The
        clip is expected on every dither, which left the driver's line unable
        to tell it from a genuine saturation. So the guider limits the pulse
        FIRST, to the value the driver would have delivered (the bytes on the
        wire do not change), and says which kind it was:

          * inside a settle window: ONE info line per window;
          * anywhere else: a WARNING each time. The engine lowers its own
            ``max_ra/dec_duration_ms`` to the cap (``_build_engine_config``),
            so an over-cap guide correction means that clamp is not holding.

        After this, a source=mount "capped to" line in a night log is an
        anomaly by definition: the driver's clip stays as the backstop for any
        other caller.

        The window is ``_settle_open`` OR the engine's own state. ``dither()``
        opens the engine's window at once, but ``_settle_open`` only flips in
        ``_sync_settle_window`` after this frame's dispatch, and the over-cap
        recenter step is the first frame after ``dither()``: ``_settle_open``
        alone calls exactly that pulse an anomaly. Read at dispatch time, and
        only when a pulse is actually over the cap.

        No cap published, or ``ms`` at or under it (``ms <= 0`` included):
        returned unchanged, nothing said."""
        cap = self._mount_pulse_cap_ms()
        if cap is None or ms <= cap:
            return ms
        settle = self._settle_open or self._engine_settling()
        self._cap_clips["settle" if settle else "guide"] += 1
        if not settle:
            bus.log("warning",
                    f"native guider: {direction} pulse of {ms} ms is over the "
                    f"mount's {cap} ms cap outside a dither settle window; "
                    f"limited to {cap} ms (the engine clamps its own "
                    f"corrections to the cap, so this should not happen; "
                    f"{self._cap_clips['guide']} this session)", "guide")
        elif not self._settle_clip_said:
            self._settle_clip_said = True
            bus.log("info",
                    f"native guider: dither recenter step {direction} {ms} ms "
                    f"limited to the mount's {cap} ms cap; the guide loop "
                    f"closes the rest", "guide")
        return cap

    async def _handle_lock_lost(self, reason: str | None) -> None:
        """Map the engine's ``lock_lost`` reasons to the bus/recovery semantics.
        ``star_lost`` gets a bounded reacquire (the engine self-recovers if the
        star returns); exhausting it — or a ``calibration_failed`` here —
        latches inactive so the sequence engine's recovery sees is_active go
        false (the P1-T7 review contract)."""
        if reason == "star_lost":
            self._reacquire += 1
            # GN-03: arm the re-lock watch. Whatever the engine locks onto next
            # may not be the star we were guiding, and if it is not, the guide
            # error resets to zero around it and the RMS never mentions the gap.
            self._relock_pending = True
            bus.log("warning",
                    f"native guider lost the guide star "
                    f"(reacquire {self._reacquire}/{_REACQUIRE_BUDGET})", "guide")
            if self._reacquire == 1 or self._reacquire >= _REACQUIRE_BUDGET:
                # #1071: one file per spell of losses, not one per lost frame.
                self.dump_flight_recorder("star-lost")
            if self._reacquire >= _REACQUIRE_BUDGET:
                bus.log("error",
                        "native guider: guide star not reacquired — stopping",
                        "guide")
                self._lost = True
                self._star_lost_fatal = True
                self._active = False
                self._stop.set()
            return
        # calibration_failed (unexpected mid-guiding) — fatal.
        bus.log("error",
                f"native guider: guiding stopped ({reason or 'lock lost'})",
                "guide")
        self._lost = True
        self._active = False
        self._stop.set()

    # ------------------------------------------------------------- re-locking

    def _find_stars(self, frame) -> list[tuple[float, float]] | None:
        """Every star ``guide_star_find`` reports on ``frame``, brightest
        first, in guide-camera px: an empty list when the frame has no star,
        None when there is no wheel to ask or the find itself failed (which is
        no evidence about the sky either way).

        WP-41: a rebuilt wheel's ``stats()`` carries the engine's own lock
        position (``_note_lock``'s ``engine_lock``), but never the CURRENTLY
        FOUND primary star -- ``process()``'s Actions carry only pulses, and
        ``stats()["secondaries"]`` is the OTHER tracked stars, empty in
        single-star mode -- so the host still re-derives which star is near
        the lock from the frame it has already paid for. Called only on the
        frames that need it -- the session's first lock, each re-lock, and the
        first settled frame after a dither -- never on the steady-state
        path."""
        if _native is None or frame is None:
            return None
        try:
            stars, _meta = _native.guide_star_find(frame.data)
            return [(float(s["x"]), float(s["y"]))
                    for s in stars_without_trails(stars or [])]
        except Exception:  # pragma: no cover - defensive; a miss is not fatal
            return None

    def _relock_radius_px(self) -> float:
        """The radius around ``_lock_xy`` inside which a star can still be the
        lock star (#204): the engine's local search radius, widened by however
        far a dither may have moved the lock since ``_lock_xy`` was measured.

        Without the widening the guard would stop healthy guiding on a long
        session. Dithers walk the engine's lock (each one shifts it from where
        it is, ``engine.rs`` ``dither``) in a random direction, so 3 px
        dithers leave it an RMS 3 x sqrt(N) px from where it started after N
        of them: the whole 15 px radius by the 25th, and the lock star coming
        back after a loss would then read as no star near the lock at all.
        (The pre-#204 rule had the same hole in another shape: it measured that
        walk as re-lock displacement, 120 arcsec at 21.8 px on this rig; #219.)

        WP-41: with a rebuilt wheel, ``_note_lock`` centres the search on the
        engine's own exact ``stats()["lock"]`` instead of ``_lock_xy`` when
        one is published, which needs no estimate of the dither's size at
        all -- this widening only still MATTERS for a wheel that predates
        that field (``_lock_xy`` is then the host's own last estimate, and
        ``_lock_moved_px`` is the only record of how stale a dither may have
        left it). The call stays unconditional; the extra margin is harmless
        when the exact value is already known.
        """
        try:
            r = float(self.config.get("search_region",
                                      _ENGINE_SEARCH_REGION_PX))
        except (TypeError, ValueError):
            r = _ENGINE_SEARCH_REGION_PX
        if not (r > 0 and math.isfinite(r)):
            r = _ENGINE_SEARCH_REGION_PX
        return r + max(0.0, self._lock_moved_px)

    def _note_lock(self, action: dict, frame, measured: bool) -> None:
        """Track the lock position across a star loss and COUNT the re-locks
        (GN-03).

        The night of 2026-09-06: the guider reported 2.3 arcsec RMS while the
        field walked 40 arcmin in 30 minutes. Nothing was wrong with the RMS —
        it measures the error around the CURRENT lock, and each ``star_lost``
        was followed one frame later by a lock on whatever star was under the
        search box, at which point the error was zero again by construction.
        The walk lived entirely in the gaps, and no signal the host had could
        see it: ``is_active()`` never went false (the reacquire budget was
        never exhausted), so the sequence engine's recovery never fired either.

        So each re-lock is measured against the position we held before the
        loss, narrated with that displacement, and counted into
        ``GuideStats``. A re-lock within ``_RELOCK_SAME_STAR_PX`` is the same
        star returning after a flicker — still counted (a rig re-locking three
        times in ten minutes is not guiding, whatever the displacement), but
        said quietly, or every thin cloud edge would cry wolf.

        THE RE-LOCK IS THE STAR NEAREST THE LOCK, not the brightest (#204).
        This used to take ``stars[0]`` of a brightest-first find over the whole
        frame and measure it against the previous brightest pick. That equals
        the lock distance only while the same star stays brightest. On the M45
        mosaic of 2026-09-23/24 the field held several near-equal, often
        saturated, stars; a cloud or a saturation cut that reordered them read
        as a re-lock of 1733 to 4513 arcsec -- half the guide frame, which no
        re-lock by the engine's search box could produce -- and stopped healthy
        guiding five times. Now the re-lock is the candidate nearest the lock
        within the engine's own search radius (``_relock_radius_px``). A frame
        with no candidate inside it is LOST: nothing is recorded or judged, the
        baseline stays and the watch stays armed. So that "lost" cannot become
        a way to never judge anything, ``RELOCK_UNCONFIRMED_FRAMES`` such
        frames in a row while the engine keeps guiding stop the guider -- the
        engine is guiding on a star that is not the lock star.

        RUST HALF LANDED (WP-41): ``GuideStatsSnapshot`` now carries ``lock``,
        the engine's own camera-frame lock position, through
        ``astrodeck_native``'s ``stats()`` (needs a rebuilt native wheel to
        reach a rig). ``engine_lock`` below reads it, and is ``None`` on an
        older wheel, in every test double here that scripts a bare ``stats()``
        dict with no ``"lock"`` key, and before a session's first star is
        found. When present it REPLACES the host's own guesses at the two
        points they used to be needed: the session's first lock no longer
        takes the brightest-first ``stars[0]`` (wrong whenever
        ``select_primary`` skips a saturated brightest star and locks
        something else), and the re-lock radius is centred on the engine's
        real, dither-exact position instead of the host's own last estimate
        widened by an UNMEASURED dither magnitude (#219's ``_lock_moved_px``
        fallback, kept below for a wheel that predates this field). Absent the
        key entirely, every line below behaves exactly as released in
        0.3.35.

        RUST HALF LANDED (WP-81, #649, WP-41's own residual 1): ``lock`` is
        the engine's FIXED offset reference for the whole guiding session
        (dither aside) -- by design, so a stale loss's full re-acquire never
        moves it, even when the star it reacquires is a different one than
        whatever was originally locked. That left a hole: if the TRUE lock
        star also happens to have returned near its old spot while the
        engine's full re-acquire picked a different, nearby star instead,
        this function's own frame-rescan below finds the TRUE star (nearest
        ``lock``) and reads a healthy, near-zero re-lock, while the engine
        is actually driving every correction against the OTHER one.
        ``GuideStatsSnapshot`` now also carries ``tracking`` -- the engine's
        live search origin, which DOES move with such a re-acquire -- and
        ``engine_tracking`` below reads it. When present (any frame on which
        the engine actually accepted a star into the guiding loop since the
        loss) it REPLACES this function's own re-scanned ``near`` with the
        star the engine is really guiding against, so a different-star
        re-acquire is measured as the real displacement between that star
        and the old lock, not as the zero distance the true star's own
        return would otherwise produce. Absent (an older wheel, or a test
        double that scripts ``stats()`` with no ``"tracking"`` key), this
        falls back to the pre-#649 frame-rescan behaviour unchanged.

        THE RE-LOCK IS ALSO CHECKED FOR WHO IT IS (#1083). Position cannot tell
        the lock star from another star that lands within a few arcsec of it
        (2026-10-17: 7.1 arcsec, 2026-10-19: 4.0 arcsec, both "the same star"
        by ``_RELOCK_SAME_STAR_PX``, both a different star, and the guider
        walked the mount arcminutes chasing the old lock). The engine
        publishes the flux and half-flux diameter of the star it accepted
        (``star_flux``, ``star_hfd``); the guider keeps the lock star's own
        (``StarIdentity``, over its measured frames), and a star re-acquired
        after a loss that does not match it within ``STAR_FLUX_TOLERANCE`` and
        ``STAR_HFD_TOLERANCE`` is refused: the guider stops through
        ``_stop_for_relock`` and the recovery the sequence engine runs for a
        lost guider takes over. The frame's own correction is not sent. While
        a wheel that publishes the shape holds no star yet, the check waits
        and the watch stays armed; a wheel that publishes nothing is not
        checked, as before. ``measured`` is the engine's own record that the
        frame was accepted."""
        kind = action.get("action")
        if kind in ("lock_lost", "cal_step"):
            return
        # The engine reports ``guiding`` from the moment it is asked to guide,
        # INCLUDING on the idle lock-establishment frames after a loss — which
        # is exactly the frame this wants. It reports False while a dither's
        # settle window is open, so a moved lock is re-measured only once the
        # star has been driven onto it.
        try:
            s = self._engine.stats()
            if not s.get("guiding", False):
                return
        except Exception:  # pragma: no cover - defensive
            return
        # WP-41: the engine's own lock, when the wheel publishes one. See the
        # docstring's "RUST HALF LANDED" paragraph.
        engine_lock = s.get("lock")
        if engine_lock is not None:
            engine_lock = (float(engine_lock[0]), float(engine_lock[1]))
        shape = self._star_shape(s)
        if measured and shape is not None and not self._relock_pending:
            self._identity.observe(*shape)
        if (self._lock_xy is not None and not self._relock_pending
                and self._lock_moved_px <= 0.0):
            return                     # steady state: no star-find to pay for
        stars = self._find_stars(frame)
        if stars is None:
            return                     # no wheel, or a failed find: no evidence
        if self._lock_xy is None:
            if engine_lock is None and not stars:
                return                 # nothing locked yet; try the next frame
            # The session's first lock: a baseline, with nothing before it to
            # measure a re-lock against. A loss that came before it leaves no
            # displacement to judge, so the watch it armed is spent too.
            # #204/WP-41: the real engine lock when published, else the
            # pre-fix brightest-first guess (kept for a wheel that predates
            # the field, or a test double that never sets it).
            self._lock_xy = engine_lock if engine_lock is not None else stars[0]
            self._relock_pending = False
            self._relock_unconfirmed = 0
            return
        # #204/WP-41: search around the engine's own lock when it is known --
        # exact, so a dither can never leave it stale -- else the host's own
        # last estimate, widened for an unmeasured dither (#219).
        origin = engine_lock if engine_lock is not None else self._lock_xy
        radius = self._relock_radius_px()
        near = _nearest_within(stars, origin, radius)
        if not self._relock_pending:
            # The first settled frame after a dither: find where the lock is
            # now. Not a re-lock -- nothing was lost -- so nothing is counted.
            # A frame without the star keeps the widened radius and tries
            # again.
            if near is not None:
                self._lock_xy = near
                self._lock_moved_px = 0.0
            return
        if shape is None and "star_flux" in s:
            # The engine reports guiding but holds no accepted star yet (its
            # re-acquire frame was rejected): there is nothing to identify.
            # The watch stays armed for the frame that does.
            return
        # #649/WP-81 (WP-41 residual 1): once a loss has armed the watch,
        # trust the ENGINE's own report of which star it just accepted
        # (``stats()["tracking"]``, the live search origin) over this host's
        # independent re-scan above. ``near`` picks whichever candidate in
        # OUR OWN frame-wide find sits nearest the fixed ``origin`` -- which
        # finds the TRUE lock star whenever it also happens to have returned
        # near its old spot, even when the engine's full re-acquire actually
        # selected a different, nearby star and is driving every correction
        # against THAT one (the exact gap WP-41 left open: "a different star
        # next to the true one reads as a re-acquire on a different star,
        # not a healthy re-lock"). ``tracking`` is only ever set by the
        # engine on a frame it actually accepted a star into the guiding
        # loop, so its presence is proof positive -- never "lost" -- and it
        # IS the star the engine is really guiding against, not a guess.
        # Absent on an older wheel or a test double that never sets it, this
        # falls back to the pre-#649 frame-rescan ``near`` above unchanged.
        engine_tracking = s.get("tracking")
        if engine_tracking is not None:
            near = (float(engine_tracking[0]), float(engine_tracking[1]))
        other = self._identity.mismatch(*shape) if shape is not None else ""
        if other:
            self._stop_for_relock(
                f"the star re-acquired after the loss is not the lock star "
                f"({other})")
            return
        # Same unit contract as ``stats()``'s ``recent``: multiply by the image
        # scale (1.0 when there is none), and let ``is_arcsec`` say what the
        # number means. Only the LOG needs to name the unit out loud.
        scale = self._image_scale if self._image_scale > 0 else 1.0
        unit = "arcsec" if (self._image_scale_known
                            and self._image_scale > 0) else "px"
        if near is None:
            # LOST: no star the engine's local find could have followed here.
            # No displacement exists to record, so none is; the baseline and
            # the armed watch both stay for the next frame.
            self._relock_unconfirmed += 1
            n = self._relock_unconfirmed
            bus.log("warning",
                    f"native guider: no star within {radius:.0f} px of the "
                    f"lock since the star loss ({n}/"
                    f"{RELOCK_UNCONFIRMED_FRAMES})", "guide")
            if n >= RELOCK_UNCONFIRMED_FRAMES:
                if stars:
                    nearest = min(math.hypot(x - origin[0],
                                             y - origin[1])
                                  for x, y in stars)
                    seen = (f"the nearest of {len(stars)} star(s) was "
                            f"{nearest:.0f} px away")
                else:
                    seen = "the frame had no star at all"
                self._stop_for_relock(
                    f"no star was found within {radius:.0f} px of the lock on "
                    f"{n} consecutive frames while the engine kept reporting "
                    f"guiding ({seen}) — it is guiding on a different star")
            return
        prev = self._lock_xy
        self._lock_xy = near
        self._lock_moved_px = 0.0
        self._relock_pending = False
        self._relock_unconfirmed = 0
        # ``_reacquire`` is deliberately NOT reset here. It is the budget for
        # consecutive losses and only a dispatched correction spends it
        # (``_dispatch``), which is the very next frame once the engine is
        # really guiding again; resetting it on the lock-establishment frame
        # would let a rig that re-locks and immediately loses the star again
        # ride the budget forever.
        d_px = math.hypot(near[0] - prev[0], near[1] - prev[1])
        d = d_px * scale
        self._relocks += 1
        self.dump_flight_recorder("reacquire")
        self._relock_arcsec_total += d
        self._relock_events.append({"t": round(time.time(), 3),
                                    "arcsec": round(d, 3)})
        del self._relock_events[:-_RELOCK_EVENTS_MAX]
        # THE GUIDER JUDGES ITSELF, before anything else gets a chance to.
        # Every other re-lock gate in this system belongs to the sequence
        # engine's per-frame loop, so a paused run -- or standalone guiding
        # with no run at all -- has no gate whatever. See
        # `_relock_limit_exceeded`.
        reason = self._relock_limit_exceeded(d)
        if reason:
            self._stop_for_relock(reason)
            return
        if d_px <= _RELOCK_SAME_STAR_PX:
            bus.log("info",
                    f"native guider: re-acquired the same star ({d:.1f} {unit} "
                    f"from the last lock; "
                    f"re-lock {self._relocks} this session)", "guide")
            return
        bus.log("warning",
                f"native guider: re-locked on a star {d:.1f} {unit} from the "
                f"last lock (re-lock {self._relocks} this session)", "guide")

    def _stop_for_relock(self, reason: str) -> None:
        """The guider stops ITSELF over a re-lock, through the honest-death
        path, identical to the camera-fault one: latch ``_lost``, drop
        ``_active`` so ``is_active()`` goes false for the sequence engine's
        recovery, set ``_stop`` so the loop exits on its next pass, and refresh
        the cached snapshot BEFORE publishing so no reader can be handed a
        stale guiding=True from before this. ``reason`` is what the guider
        reports as its own."""
        bus.log("error", f"native guider: {reason} — stopping", "guide")
        self.dump_flight_recorder("relock-stop")
        self._relock_stop_reason = reason
        self._lost = True
        self._active = False
        self._stop.set()
        self._last_stats = self.stats()
        bus.publish("guide", **self._last_stats.__dict__)

    def _relock_arcsec_in_window(self, window_min: float) -> float:
        """Accumulated re-lock displacement inside the window, in arcsec.

        A WINDOW, not a session total: a long clear night legitimately collects
        re-locks as stars flicker behind thin cloud, and a session-total gate
        would eventually stop a healthy run for having been long.
        """
        events = self._relock_events
        if window_min <= 0:
            return sum(float(e.get("arcsec") or 0.0) for e in events)
        floor = time.time() - window_min * 60.0
        return sum(float(e.get("arcsec") or 0.0) for e in events
                   if float(e.get("t") or 0.0) > floor)

    def _relock_limit_exceeded(self, d_arcsec: float) -> str:
        """Why guiding should stop itself, or "" to carry on.

        A re-lock adopts whatever star is under the search box and resets the
        error to zero around it, so the RMS cannot see the jump -- which is why
        a walking field reads as healthy guiding. The engine has gates for this
        (``guide.relock_limit`` in ``guide.relock_window_min``) but they run
        from its PER-FRAME loop, so a paused run, an idle rig or standalone
        guiding has none of them. On 2026-09-10/11 that cost 64 degrees of
        accumulated displacement and put the tube at 10 degrees altitude while
        a paused run took no frames and nothing looked.

        Two limits, either of which is enough:

        * a SINGLE re-lock past ``relock_jump_arcsec`` -- one jump that large
          is a different star, not a flickering one (last night's first was
          573.6 arcsec, and the largest 6141);
        * the ACCUMULATED displacement in the window past
          ``relock_arcsec_limit`` -- the quantity that actually moves the
          field, and the one the engine's count-based gate misses when the
          re-locks are few and large.

        INERT WITHOUT A KNOWN IMAGE SCALE. Without the guide scope's focal
        length the displacements above are pixels, not arcsec (that is what
        ``is_arcsec`` says), and comparing pixels against an arcsec threshold
        would fire at a different sensitivity on every rig. Returning "" is the
        honest answer: this rig cannot judge itself in these units yet.
        """
        if not (self._image_scale_known and self._image_scale > 0):
            return ""
        cfg = self.config
        jump = float(cfg.get("relock_jump_arcsec", 120.0) or 0.0)
        if jump > 0 and d_arcsec >= jump:
            return (f"a single re-lock moved the lock {d_arcsec:.0f} arcsec, "
                    f"at or past the {jump:.0f} arcsec limit — that is a "
                    f"different star, not a flickering one")
        total = float(cfg.get("relock_arcsec_limit", 300.0) or 0.0)
        if total > 0:
            window_min = float(cfg.get("relock_window_min", 10.0) or 10.0)
            acc = self._relock_arcsec_in_window(window_min)
            if acc >= total:
                return (f"re-locks have moved the lock {acc:.0f} arcsec in "
                        f"{window_min:.0f} min, at or past the {total:.0f} "
                        f"arcsec limit — the field is walking")
        return ""

    # -------------------------------------------------------------- exposures

    async def _reopen_dropped_camera(self) -> bool:
        """Ask the hub to reopen the guide camera, ONCE per start, when it
        reads dropped (#1384, owner ruling (a): the guider's start and
        calibration, no hub-level heal). Armed only inside ``start_guiding``.
        The hub applies the ``escalation.reconnect_resume`` gate and does the
        reopen (``Hub.reopen_guide_camera_once``). True only when the camera
        was reopened. Never raises."""
        if not self._reopen_armed or self._camera_reopened:
            return False
        if getattr(self.cam, "connected", True) is not False:
            return False
        self._camera_reopened = True
        try:
            from .. import hub as _hubmod
            return bool(await _hubmod.hub.reopen_guide_camera_once(self.cam))
        except asyncio.CancelledError:
            raise
        except Exception:                   # noqa: BLE001 - the start's own error says what failed
            return False

    async def _expose(self):
        """One guide frame, as ``_expose_retrying`` takes it, with one more
        round of attempts after a reopen of a camera that dropped during the
        start or its calibration walk (#1384)."""
        try:
            return await self._expose_retrying()
        except DeviceError:
            if not await self._reopen_dropped_camera():
                raise
            return await self._expose_retrying()

    async def _expose_retrying(self):
        """Expose one guide frame, absorbing a transient camera fault (A1;
        final-branch-review I2): retry up to _EXPOSE_RETRIES times with
        _EXPOSE_BACKOFF_S backoff. Exhausted retries raise DeviceError, which
        the guide loop counts as one lost frame and the calibration path
        surfaces as a clean calibration abort.

        ANY ``Exception`` from the camera is retried, not just ``DeviceError``
        (#28). The promise here is about transient FAULTS, and the adapters
        under us leak the whole transport family — ``httpx.HTTPError`` from an
        Alpaca camera, ``OSError`` from a serial/USB read, ``struct.error`` from
        a short packet (alpaca.py catches that same triple in ten places) — plus
        whatever an out-of-tree driver raises. Every one of those used to walk
        straight past this envelope and out through ``_guide_loop``'s defensive
        handler, which stops guiding WITHOUT latching ``_lost``, so the sequence
        engine's recovery was never told anything was wrong.
        ``asyncio.CancelledError`` is a ``BaseException``, so the "a stop
        mid-exposure is NOT retried" contract survives the widening untouched.
        """
        last_err: Exception | None = None
        for attempt in range(_EXPOSE_RETRIES + 1):
            try:
                frame = await self.cam.expose(
                    self._exposure_s, self._gain, self._offset,
                    binning=self._binning)
                # ``Camera.expose`` is ANNOTATED ``-> CameraFrame`` and nothing
                # enforces it; a driver that returns None on failure made the
                # next line an AttributeError — unretried and unhandled. Make it
                # a retryable fault by construction rather than by trusting an
                # inventory of today's adapters (the hub guards its own preview
                # path the same way).
                if frame is None:
                    raise DeviceError(f"{self.cam.name} returned no frame")
                self._last_frame = frame.data
                self._last_frame_at = time.monotonic()
                return frame
            except Exception as e:
                last_err = e
                if attempt < _EXPOSE_RETRIES:
                    bus.log("warning",
                            f"native guider: guide exposure failed ({e}); "
                            f"retry {attempt + 1}/{_EXPOSE_RETRIES}", "guide")
                    await asyncio.sleep(_EXPOSE_BACKOFF_S[attempt])
        raise DeviceError(
            f"native guider: guide exposure failed after {_EXPOSE_RETRIES} "
            f"retries: {last_err}")

    async def _read_guide_rates(self) -> tuple[float, float] | None:
        with contextlib.suppress(Exception):
            return await self.tel.guide_rates()
        return None

    def _build_engine_config(self, rates: tuple[float, float] | None) -> dict:
        """Assemble the ``GuideEngine`` config: image scale, per-axis algorithms,
        dec guide mode, plus a calibration pulse duration derived from the
        mount's declared guide rate (so a leg crosses ``calibration_distance`` in
        a sane number of pulses). Any of these may be pinned by the caller's
        config; unset engine tunables take the dossier §15 defaults."""
        cfg = self.config
        # Kept for the post-calibration advisory regrade, which runs long after
        # this and cannot re-read the device mid-walk.
        self._axis_guide_rates = rates
        bus.log("info" if self._image_scale_known else "warning",
                f"native guider: calibration image scale {self._image_scale:g} "
                "arcsec/px " + ("from configured optics" if self._image_scale_known
                else "assumed; set the guide focal length and camera pixel size "
                     "for reliable calibration pulse sizing"), "guide")
        engine_cfg: dict = {
            "image_scale_arcsec": self._image_scale,
            "ra_algorithm": cfg.get("ra_algorithm", "hysteresis"),
            "dec_algorithm": cfg.get("dec_algorithm", "resist_switch"),
            "dec_guide_mode": cfg.get("dec_guide_mode", "auto"),
        }
        # Pass through any explicitly-pinned engine tunables verbatim.
        # "max_stars" (P3-T1 fix round, review ruling #4): the multi-star
        # tracking knob (dossier §2.6/§4) — absent from this allowlist the
        # engine silently stayed at its single-star default of 1.
        for k in ("calibration_distance", "calibration_duration_ms", "max_steps",
                  "assume_orthogonal", "max_ra_duration_ms", "max_dec_duration_ms",
                  "blc_pulse_ms", "search_region", "min_hfd", "max_hfd", "max_adu",
                  "pedestal", "bits_per_pixel", "max_stars",
                  # PRO-12 Tier 2 (T6): per-axis algorithm-tunable sub-dicts.
                  # Forwarding these to the CURRENT wheel is harmless — its
                  # PyO3 parser ignores keys it doesn't know — until the wheel
                  # is rebuilt against the T5 engine change.
                  "ra_params", "dec_params"):
            if k in cfg:
                engine_cfg[k] = cfg[k]

        # #1443: the engine's own floor is 25 binned pixels, a distance that
        # doubles on the sky at binning 2. When the floor would bind (and the
        # caller pinned none), say the same sky distance in binned pixels
        # explicitly. Binning 1 sends nothing, so the engine's default stays.
        divisor = self._sky_px_divisor()
        if "calibration_distance" not in engine_cfg and divisor > 1:
            floor_scale = self._image_scale if self._image_scale > 0 else 1.0
            engine_cfg["calibration_distance"] = float(max(
                math.ceil(_CAL_DISTANCE_FLOOR_UNBINNED_PX / divisor),
                math.ceil(20.0 / floor_scale)))

        if "calibration_duration_ms" not in engine_cfg and rates:
            # One duration serves both axes. Size it for the slower axis;
            # otherwise an asymmetric mount spends twice as many Dec pulses.
            speeds = [abs(float(rate)) for rate in rates
                      if math.isfinite(float(rate)) and float(rate) != 0]
            slow_deg_s = min(speeds) if speeds else 0.0
            scale = self._image_scale if self._image_scale > 0 else 1.0
            px_s = slow_deg_s * 3600.0 / scale
            # Mirror the engine's default_calibration_distance floor so the step
            # count target is consistent with the distance the legs must cross.
            cal_dist = float(engine_cfg.get(
                "calibration_distance", max(25.0, math.ceil(20.0 / scale))))
            if px_s > 0:
                ms = cal_dist / px_s / _CAL_TARGET_STEPS * 1000.0
                engine_cfg["calibration_duration_ms"] = int(
                    max(_CAL_MS_MIN, min(_CAL_MS_MAX, ms)))

        # GN-02 FOLLOW-THROUGH (2026-09-06): honour a mount that caps ONE
        # pulse. The AM5 driver caps every pulse at _PULSE_MAX_MS = 1000 and
        # publishes that as ``Telescope.max_pulse_ms``; until now nothing read
        # it. A calibration step longer than the cap is TRUNCATED by the
        # driver, and the engine still divides the measured travel by the
        # duration it ASKED for — so the px/ms rate comes out low by exactly
        # the truncation ratio and every correction for the rest of the night
        # is scaled down by it. Above ~7.2 arcsec/px of guide scale the derived
        # step already exceeds 1000 ms, so this is the common case on a short
        # guide scope, not a corner. Applied AFTER the derivation above so it
        # catches both the derived duration and a pinned one.
        cap = getattr(self.tel, "max_pulse_ms", None)
        try:
            cap = int(cap) if cap else 0
        except (TypeError, ValueError):  # pragma: no cover - defensive
            cap = 0
        if cap > 0:
            step = int(engine_cfg.get("calibration_duration_ms",
                                      _CAL_DEFAULT_DURATION_MS))
            if step > cap:
                engine_cfg["calibration_duration_ms"] = cap
                bus.log("info",
                        f"native guider: calibration step {step} ms clamped to "
                        f"the mount's {cap} ms pulse cap", "guide")
                # A shorter step crosses less sky, so a leg needs
                # proportionally MORE of them to cross calibration_distance —
                # and the engine fails the calibration at ``max_steps``. Scale
                # the nominal step count by the truncation ratio and keep the
                # engine's own 5x headroom over it (its default max_steps of 60
                # is 5 x _CAL_TARGET_STEPS), so a hard cap lengthens the walk
                # instead of failing it.
                need = math.ceil(_CAL_TARGET_STEPS * step / cap)
                budget = int(need * _CAL_DEFAULT_MAX_STEPS / _CAL_TARGET_STEPS)
                engine_cfg["max_steps"] = max(
                    int(engine_cfg.get("max_steps", _CAL_DEFAULT_MAX_STEPS)),
                    budget)
            lowered = False
            for k in ("max_ra_duration_ms", "max_dec_duration_ms"):
                if int(engine_cfg.get(k, _ENGINE_MAX_DURATION_MS)) > cap:
                    engine_cfg[k] = cap
                    lowered = True
            if lowered:
                bus.log("info",
                        f"native guider: per-axis correction cap clamped to "
                        f"the mount's {cap} ms pulse cap", "guide")
        # #849/#856.1: the limits the engine will clamp each correction to,
        # and the BLC add-on it puts on a Dec reversal, as configured here:
        # what "a correction at the limit" means to the runaway gate, the
        # probation and the saturated counters.
        try:
            self._axis_limit_ms = {
                "ra": int(engine_cfg.get("max_ra_duration_ms",
                                         _ENGINE_MAX_DURATION_MS)),
                "dec": int(engine_cfg.get("max_dec_duration_ms",
                                          _ENGINE_MAX_DURATION_MS))}
            # The engine adds BLC only in the auto Dec mode.
            auto = str(engine_cfg.get("dec_guide_mode", "auto")).lower() == "auto"
            self._blc_ms = (int(engine_cfg.get("blc_pulse_ms", 0) or 0)
                            if auto else 0)
        except (TypeError, ValueError):  # pragma: no cover - defensive
            self._axis_limit_ms = {"ra": _ENGINE_MAX_DURATION_MS,
                                   "dec": _ENGINE_MAX_DURATION_MS}
            self._blc_ms = 0
        self._caps = None
        return engine_cfg

    # ------------------------------------------------------- guiding assistant

    async def run_guiding_assistant(self, opts: dict | None = None,
                                    on_progress=None) -> dict:
        """Guiding Assistant one-shot (design 2026-07-24 §3.2): measure drift /
        periodic error / seeing (Phase A, mount idle) then Dec backlash (Phase B,
        raw N/S pulses), reduce, ``recommend`` guide params, cache + return the
        report. Drives ``self._expose`` + ``_native.guide_star_find`` +
        ``self.tel.pulse_guide`` directly — NO engine calibration state machine,
        NO correction algorithms (the same raw-pulse regime PHD2's GA uses).

        Runs ONLY in the exclusive mount window, and that window is now
        MUTUAL: it refuses while guiding (``_active``), while the mount is parked
        or slewing (MANDATORY SAFETY GUARD 2), AND it holds ``self._start_lock``
        plus ``self._assistant_active`` for its whole duration so a guide start
        arriving from any lane (HTTP or a direct sequence-engine call) is
        refused rather than calibrating on top of the assistant's raw pulses.
        Each measurement pulse is capped at ``MAX_PULSE_MS`` (~1 s) and the
        Phase-B walk halts cleanly on the ``OutOfRoom`` edge guard (SAFETY GUARD
        1). Cancellable via ``self._assistant_stop`` (POST
        /api/guide/assistant/stop), polled between pulses.

        Every failure path (refusal, cancel, star loss, device error) publishes a
        TERMINAL ``{phase: "error", message}`` progress tick before re-raising —
        the panel is spawned as a background task, so without it a failed run
        leaves the progress bar running forever with no message."""
        def _progress(phase: str, pct: float, message: str) -> None:
            payload = {"phase": phase, "pct": round(float(pct), 1),
                       "message": message}
            bus.publish("guide_assistant", **payload)
            if on_progress is not None:
                with contextlib.suppress(Exception):
                    on_progress(payload)

        try:
            # Fast, lock-free refusal for the obvious "already guiding" case so
            # the caller isn't parked on _start_lock behind a live guide start.
            if self._active or (self._loop_task is not None
                                and not self._loop_task.done()):
                raise DeviceError("native guider: stop guiding before running "
                                  "the Guiding Assistant")
            # STRUCTURAL EXCLUSION: hold the same lock ``start_guiding`` takes
            # for the ENTIRE run — there is no window between check and use.
            async with self._start_lock:
                if self._active or (self._loop_task is not None
                                    and not self._loop_task.done()):
                    raise DeviceError(
                        "native guider: stop guiding before running the "
                        "Guiding Assistant")
                self._assistant_active = True
                try:
                    return await self._run_guiding_assistant_locked(
                        opts, _progress)
                finally:
                    self._assistant_active = False
        except asyncio.CancelledError:
            _progress("error", 100.0, "Guiding Assistant cancelled.")
            raise
        except Exception as e:
            _progress("error", 100.0, str(e))
            raise

    async def _run_guiding_assistant_locked(self, opts: dict | None,
                                            _progress) -> dict:
        """The assistant body, run with ``_start_lock`` held and
        ``_assistant_active`` raised (see ``run_guiding_assistant``)."""
        from . import assistant as ga

        # SAFETY: exclusive mount window only.
        try:
            parked = await self.tel.is_parked()
        except Exception:  # pragma: no cover - defensive
            parked = False
        if parked:
            raise DeviceError(
                "native guider: unpark the mount before running the Guiding "
                "Assistant")
        try:
            slewing = await self.tel.is_slewing()
        except Exception:  # pragma: no cover - defensive
            slewing = False
        if slewing:
            raise DeviceError(
                "native guider: wait for the slew to finish before running the "
                "Guiding Assistant")

        opts = dict(opts or {})
        include_backlash = bool(opts.get("include_backlash", True))
        try:
            duration_s = float(opts.get("duration_s") or 75.0)
        except (TypeError, ValueError):
            duration_s = 75.0
        duration_s = max(20.0, min(240.0, duration_s))

        self._assistant_stop.clear()
        scale = self._image_scale if self._image_scale > 0 else 1.0
        known = self._image_scale_known

        bus.log("info", "native guider: Guiding Assistant started", "guide")
        _progress("phase_a", 2.0, _PHASE_A_MSG)

        # ---- Phase A: uncalibrated drift / periodic error / seeing ----
        # One centroid per exposure: in production each exposure takes
        # ``exposure_s`` so the target-sample count IS the ~1-2 min watch window;
        # under a faked dwell (tests) it just runs fast. Wall timestamps still
        # drive the drift slope, so the reduction is cadence-independent.
        cadence = self._exposure_s if self._exposure_s > 0 else 0.5
        target_samples = int(max(20, min(3000, round(duration_s / cadence))))
        samples: list[tuple[float, float, float]] = []
        t0: float | None = None
        no_star_streak = 0
        while len(samples) < target_samples:
            if self._assistant_stop.is_set():
                raise DeviceError("native guider: Guiding Assistant cancelled")
            frame = await self._expose()
            stars, _meta = _native.guide_star_find(frame.data)
            stars = stars_without_trails(stars)
            if not stars:
                no_star_streak += 1
                if no_star_streak >= _REACQUIRE_BUDGET:
                    raise DeviceError(
                        "native guider: Guiding Assistant found no guide star")
                continue
            no_star_streak = 0
            ts = float(frame.timestamp)
            if t0 is None:
                t0 = ts
            samples.append((ts - t0, float(stars[0]["x"]), float(stars[0]["y"])))
            _progress("phase_a",
                      2.0 + 55.0 * min(1.0, len(samples) / target_samples),
                      _PHASE_A_MSG)

        phase_a = ga.reduce_phaseA(samples, scale, known)

        # ---- Phase B: Dec backlash (raw N/S pulses) ----
        backlash = ga.BacklashResult()
        if include_backlash and self._last_frame is not None:
            _progress("phase_b", 60.0, _PHASE_B_MSG)
            data = self._last_frame
            frame_h, frame_w = int(data.shape[0]), int(data.shape[1])
            margin = float(self.config.get("search_region", 15))

            # D2: prefer the real calibration yRate when one is loaded, else the
            # declared guide rate × image scale. Surface which was used.
            rates = await self._read_guide_rates()
            y_rate, y_src = self._assistant_y_rate(scale, rates)
            run = ga.BacklashRun(
                y_rate, phase_a.drift_per_min_px / 60.0,
                frame_w=frame_w, frame_h=frame_h, margin=margin,
                y_rate_source=y_src)

            guard = 0
            max_iters = 2 * ga.MAX_MEASUREMENT_STEPS + ga.MAX_CLEARING_STEPS + 10
            while guard < max_iters:
                guard += 1
                if self._assistant_stop.is_set():
                    raise DeviceError(
                        "native guider: Guiding Assistant cancelled")
                # Keep the bar honest during the multi-minute walk (it used to
                # sit at 60% for the whole of Phase B).
                _progress("phase_b", 60.0 + 35.0 * (guard / max_iters),
                          _PHASE_B_MSG)
                frame = await self._expose()
                stars, _meta = _native.guide_star_find(frame.data)
                stars = stars_without_trails(stars)
                if not stars:
                    # A dropped star mid-walk: treat as out-of-data, stop the
                    # walk and estimate from what we have.
                    break
                x, y = float(stars[0]["x"]), float(stars[0]["y"])
                cmd = run.step(x, y, float(frame.timestamp))
                if cmd.kind == "done":
                    break
                # SAFETY GUARD 1 (belt-and-suspenders): never dispatch a pulse
                # that would walk a near-edge star further off-sensor.
                if run._out_of_room(x, y):
                    break
                # SAFETY GUARD 2: cap every raw pulse.
                ms = int(min(ga.MAX_PULSE_MS, max(0, cmd.ms or 0)))
                if ms > 0:
                    await self.tel.pulse_guide(cmd.direction, ms)
            backlash = run.compute()

        _progress("reducing", 96.0, "Crunching the numbers…")

        current = guide_algo_config()
        recs = ga.recommend(phase_a, backlash, current)
        report = ga.report_dict(phase_a, backlash, recs, current, samples)
        self._last_assistant_report = report
        _progress("done", 100.0, "Recommended settings are ready.")
        bus.log("info",
                f"native guider: Guiding Assistant complete "
                f"({len(recs)} recommendations, backlash "
                f"{backlash.result_code})", "guide")
        return report

    def _assistant_y_rate(self, scale: float,
                          rates: tuple[float, float] | None) -> tuple[float, str]:
        """Dec rate (px/ms) for the backlash phase (open decision D2). Prefers a
        loaded, valid calibration's ``y_rate``; otherwise derives it from the
        mount's DECLARED guide rate × image scale. A wrong declared rate only
        mis-scales the seed, which the user reviews before applying."""
        if self._engine is not None:
            try:
                cal = self._engine.dump_calibration()
                if cal and cal.get("is_valid"):
                    yr = float(cal.get("y_rate", 0.0))
                    if yr > 0:
                        return yr, "calibration"
            except Exception:  # pragma: no cover - defensive
                pass
        if rates:
            dec_deg_s = abs(float(rates[1]))
            if dec_deg_s > 0 and scale > 0:
                return dec_deg_s * 3600.0 / scale / 1000.0, "declared"
        return 0.0, "declared"

    def run_assistant_report(self) -> dict | None:
        """The last cached Guiding Assistant report (GET /api/guide/assistant/
        report), or None when the assistant has not run this session."""
        return self._last_assistant_report

    def stop_guiding_assistant(self) -> None:
        """Cancel an in-flight Guiding Assistant run (POST /api/guide/assistant/
        stop). Sets the stop event the measurement loop polls between pulses."""
        self._assistant_stop.set()

    # ------------------------------------------------------------------ dither

    async def dither(self, pixels: float = 3.0, settle=None) -> None:
        """Dither by ``pixels`` and wait for settle (dossier §11/§12): shifts
        the lock, resets the axis algorithms, and runs a real fast-recenter +
        settle-dwell in the engine (the guide loop dispatches the
        fast-recenter pulses like any other correction). Mirrors
        ``PHD2Guider``'s settle-wait shape (``guide/phd2.py:353-359``): wait
        for the settle handshake or the timeout, whichever comes first.

        UX-24: the engine self-manages the settle pixels/time criteria, so a
        caller-supplied ``settle`` only overrides the WAIT timeout here (the one
        knob honored Python-side); pixels/time are ignored for the native path."""
        # Exclusive-window contract (review fix): never dispatch a dither offset
        # while the Guiding Assistant owns the mount. Unreachable in practice
        # (the assistant refuses to start while guiding, and dither needs an
        # active guide loop) — kept as the explicit third guard alongside
        # start_guiding's, so a future caller cannot re-open the hole.
        if self._assistant_active:
            raise DeviceError(
                "native guider: the Guiding Assistant is using the mount — "
                "cannot dither")
        if self._engine is None or not self._active:
            raise DeviceError("native guider: cannot dither when not guiding")
        # #848: a calibration still on probation is not dithered on: the move
        # would be judged as the calibration's own failure to hold the star.
        # No "settle" in the text, so the engine does not count it as one.
        if self._probation is not None:
            raise DeviceError(DITHER_REFUSED)
        timeout_s = _SETTLE_TIMEOUT_S
        if settle and settle.get("timeout"):
            try:
                timeout_s = max(1.0, float(settle["timeout"]))
            except (TypeError, ValueError):
                timeout_s = _SETTLE_TIMEOUT_S
        ang = random.uniform(0.0, 2 * math.pi)
        # #1443: ``pixels`` is an UNBINNED-frame distance (the setting is a
        # function of the guide scope's scale), so a binned frame moves the lock
        # by that many binned pixels over the binning, the same arcsec.
        frame_px = pixels / self._sky_px_divisor()
        dx = frame_px * math.cos(ang)
        dy = frame_px * math.sin(ang)
        self._settle_error = None
        self._settle_done.clear()
        # The loop's `_sync_settle_window` flips `_settle_open` from
        # `stats()["settling"]`, not from this call — do NOT set it here (a
        # pulse frame already in flight must not prematurely wake us).
        self._engine.dither(dx, dy)
        # #849: A STREAK NEVER SPANS A LOCK MOVE. A capped streak open now
        # measured its starting error against the old lock, so the dither's
        # own step would read as growth and trip the runaway gate on a good
        # calibration (near the pole G is its 2.31 px noise floor, under a
        # 3 px dither). The next capped frame starts a fresh streak, measured
        # from the new lock, so a calibration that drives the star away from
        # it is still caught.
        self._streaks = {"ra": None, "dec": None}
        # #219: the engine's lock just moved by this much, in a camera-frame
        # direction only the engine knows. Widen the re-lock radius by it until
        # the first settled frame re-measures the lock (``_note_lock``).
        self._lock_moved_px += math.hypot(dx, dy)
        # #848: the FIRST dither after a calibration passed its probation is
        # the issue's own convergence test. If it does not settle, the
        # calibration is discarded and the guider stops itself
        # (``_first_dither_failed``); a later dither's failure is just that.
        try:
            await asyncio.wait_for(self._settle_done.wait(),
                                   timeout=timeout_s)
        except asyncio.TimeoutError:
            self._first_dither_failed()
            raise DeviceError("native guider: dither settle timed out") from None
        if self._settle_error:
            self._first_dither_failed()
            raise DeviceError(
                f"native guider: dither settle failed ({self._settle_error})")
        self._first_dither_pending = False
        bus.log("info", f"native guider dithered {pixels:.1f}px and settled",
                "guide")

    # -------------------------------------------------------- meridian flip

    async def flip_calibration(self) -> bool:
        """Handle the stored calibration across a meridian flip (dossier §9
        item 4; hub.meridian_flip and the sequence engine's limit-recovery path
        call this between stopping and restarting guiding).

        Under ``recalibrate_after_pier_change`` (the default, GN-01) the
        calibration is DISCARDED rather than mirrored: the persisted file and
        PPEC model go, and the discard is latched so nothing re-persists them,
        which means the restart calibrates fresh on the new side whatever the
        mount then reports about its pier. That last clause is the 2026-09-06
        post-flip defect: this method used to flip AND persist, ``start_guiding`` reloaded
        the flipped file, and the AM5 — still reporting the pre-flip side —
        made ``_maybe_flip_for_pier`` flip it a second time. Off, the old
        mirror-and-persist behaviour is restored verbatim.

        Returns True when the calibration was handled for the flip (mirrored OR
        discarded) and False when there was nothing valid to handle — in which
        case the flip still completes and guiding re-calibrates on restart."""
        if self._engine is None:
            bus.log("warning", "native guider: no calibration to flip; will rely "
                    "on a fresh calibration after the flip", "guide")
            return False
        cal = self._engine.dump_calibration()
        if not cal or not cal.get("is_valid"):
            bus.log("warning", "native guider: no valid calibration to flip; will "
                    "rely on a fresh calibration after the flip", "guide")
            return False
        if self._recalibrate_after_pier_change:
            # No engine call: ``start_guiding`` builds a NEW GuideEngine, so the
            # in-memory Cal here dies with this session's engine anyway. What
            # has to go is the PERSISTED copy, plus the latch that stops the
            # next persist from writing it back.
            self.clear_calibration()
            bus.log("info", "native guider: meridian flip: discarding the "
                    "calibration; guiding will recalibrate on the new side",
                    "guide")
            return True
        ok = self._engine.flip_calibration(self._flip_requires_dec_flip)
        if ok:
            self._persist_calibration()
            bus.log("info", "native guider: flipped calibration for the meridian "
                    "flip", "guide")
        return ok

    # ------------------------------------------------------------------ stats

    def _note_sample(self) -> None:
        """Append the engine's newest accepted measurement to the trace, in
        the unit ``stats().recent`` carries, and drop what is older than
        ``GUIDE_TRACE_S``. Called on a frame the engine measured, so the
        newest entry of its ring is this frame's. Total: it runs on every
        guide frame and must never stop the loop."""
        try:
            t, ra, dec = self._engine.stats()["recent"][-1]
        except Exception:  # pragma: no cover - defensive; nothing to note
            return
        scale = self._image_scale if self._image_scale > 0 else 1.0
        self._trace.append((round(float(t), 3), round(float(ra) * scale, 3),
                            round(float(dec) * scale, 3)))
        horizon = self._trace[-1][0] - GUIDE_TRACE_S
        while self._trace[0][0] < horizon:
            self._trace.popleft()

    def guide_samples(self, lo: float, hi: float) -> list[dict] | None:
        return [{"t": t, "ra": ra, "dec": dec}
                for t, ra, dec in tuple(self._trace) if lo <= t <= hi]

    def stats(self) -> GuideStats:
        """Map the engine's stats dict onto the shared ``GuideStats`` bus shape.
        ``guiding`` reflects BOTH our host intent (``_active`` and not latched
        lost) AND the engine's own phase, so is_active() goes false on a real
        loss / after stop (the sequence engine's recovery contract).

        UNITS: the engine reports errors in guide-camera PIXELS (its ``recent``
        is ``(t, ra_err_px, dec_err_px)``), but the ``GuideStats`` bus contract
        is ARCSEC (``base.py``'s recent doc; ``phd2.py`` multiplies PHD2's raw
        px by its pixel scale the same way). Convert every error quantity by
        ``self._image_scale`` (arcsec/px) — the SAME scale this guider was
        constructed with (``config["image_scale_arcsec"]``) and handed to the
        engine as ``image_scale_arcsec``; the sim wiring sources it from
        ``rig.guide_scale_arcsec_px``. ``snr`` is unitless and passes through.

        ``phase`` (NOV-7): the plain-language narration phase composed by
        ``_current_phase()`` (design doc §1.3) — additive to the wire shape,
        flows through ``hub.py``'s ``stats().__dict__`` poll and the
        ``bus.publish("guide", **stats().__dict__)`` calls for free."""
        if self._engine is None:
            return GuideStats(guiding=False, phase=self._current_phase(),
                              calibration_image_scale=self._image_scale,
                              image_scale_known=self._image_scale_known,
                              as_of=time.time(),
                              stop_reason=self._stop_reason,
                              **self._relock_fields())
        try:
            s = self._engine.stats()
        except Exception:  # pragma: no cover - defensive
            return self._last_stats
        scale = self._image_scale if self._image_scale > 0 else 1.0
        # is_arcsec only when we have a genuine scale to convert BY; otherwise
        # scale==1.0 leaves the engine's raw pixels unchanged and calling them
        # arcsec would mislead (UX-15).
        arcsec = self._image_scale_known and self._image_scale > 0
        raw_recent = s.get("recent", []) or []
        recent = [{"t": round(float(t), 3), "ra": round(float(ra) * scale, 3),
                   "dec": round(float(dec) * scale, 3)}
                  for t, ra, dec in raw_recent]
        # #856.3: the window the engine's RMS is computed over, by its first
        # and last sample time. Two reads of one window that disagree are two
        # moments, and these say which.
        rms_from = rms_to = None
        with contextlib.suppress(Exception):
            if raw_recent:
                rms_from = float(raw_recent[0][0])
                rms_to = float(raw_recent[-1][0])
        guiding = bool(self._active and not self._lost and s.get("guiding"))
        return GuideStats(
            guiding=guiding,
            rms_ra=round(float(s.get("rms_ra", 0.0)) * scale, 2),
            rms_dec=round(float(s.get("rms_dec", 0.0)) * scale, 2),
            rms_total=round(float(s.get("rms_total", 0.0)) * scale, 2),
            snr=round(float(s.get("snr", 0.0)), 1),
            recent=recent[-120:],
            is_arcsec=arcsec,
            image_scale=round(self._image_scale, 3) if arcsec else 0.0,
            calibration_image_scale=self._image_scale,
            image_scale_known=self._image_scale_known,
            phase=self._current_phase(s),
            as_of=time.time(),
            rms_from=rms_from,
            rms_to=rms_to,
            stop_reason=self._stop_reason,
            **self._relock_fields(),
        )

    def _relock_fields(self) -> dict:
        """The GN-03 re-lock counters as ``GuideStats`` kwargs. A COPY of the
        event list: it is published on the bus and read by the sequence engine
        between frames, and the guide loop appends to the original."""
        return {"relocks": self._relocks,
                "relock_arcsec_total": round(self._relock_arcsec_total, 3),
                "relock_events": list(self._relock_events)}

    def calibration_report(self) -> dict | None:
        """Surface the engine's calibration geometry + advisories (UX-23) so a
        bad/flipped calibration is visible BEFORE it runs the mount away from the
        star. ``ortho_error_deg`` is the orthogonality deviation with the
        Dec-parity reversal FOLDED OUT (GN-06): a rig whose Dec axis runs
        reversed relative to RA calibrates with a raw ``y_angle_error`` near
        +-pi and is perfectly square, and last night's three fresh calibrations
        reported 172-178 deg here while the advisory (which folds) stayed
        silent. The engine dumps the folded value as ``ortho_error`` and the
        hand as ``dec_axis_reversed``; both are re-derived here from the raw
        field for an older wheel or a bare dict. ``declination`` is radians
        (997.0 = unknown sentinel). Rates (px/ms) and raw axis angles are
        intentionally omitted rather than mislabeled. None when there is no
        engine / calibration."""
        if self._engine is None:
            return None
        try:
            cal = self._engine.dump_calibration()
        except Exception:  # pragma: no cover - defensive
            return None
        if not cal:
            return None
        try:
            # Regraded with the same function the log uses, so the panel and
            # the night log cannot disagree about whether this mount has a
            # backlash problem (#14).
            advisories = []
            for m in (self._engine.calibration_advisories() or []):
                graded = regrade_rate_advisory(str(m), cal,
                                               self._axis_guide_rates)
                if graded is not None and graded[0] == "warning":
                    advisories.append(graded[1])
        except Exception:  # pragma: no cover - defensive
            advisories = []
        dec_rad = float(cal.get("declination", _UNKNOWN_DECLINATION))
        dec_deg = math.degrees(dec_rad)
        raw_err = float(cal.get("y_angle_error", 0.0))
        reversed_dec = bool(cal.get("dec_axis_reversed", abs(raw_err) > math.pi / 2))
        # The same fold `_cal_reusable` judges, so what the operator is shown
        # and what the gate acts on cannot disagree (#111).
        ortho_deg = _folded_ortho_deg(cal)
        return {
            "is_valid": bool(cal.get("is_valid")),
            "ortho_error_deg": round(ortho_deg, 2),
            # What the ENGINE said, and separately whether this rig will reuse
            # it. is_valid is the engine's own word and stays that; a
            # calibration can be internally complete and still too far from
            # square to decompose a correction.
            "within_ortho_tolerance": ortho_deg <= _MAX_CAL_ORTHO_ERROR_DEG,
            "ortho_tolerance_deg": _MAX_CAL_ORTHO_ERROR_DEG,
            "dec_axis_reversed": reversed_dec,
            "declination_deg": round(dec_deg, 1) if abs(dec_deg) <= 90.5 else None,
            "pier_side": cal.get("pier_side"),
            "binning": int(cal.get("binning", 1)),
            "advisories": advisories,
            "source": "native",
        }

    # ------------------------------------------------------------ persistence

    def _persist_calibration(self) -> None:
        """Persist the current calibration to ``CONFIG_DIR/guider/<profile>.json``
        so P2 can offer calibration REUSE. Best-effort: a write failure is a
        logged warning, never fatal to guiding.

        Refuses while the calibration is DISCARDED (GN-01): a clear made
        mid-session, or a meridian flip, must not be undone by the next persist
        — and there are three of those (guiding start, the flip itself, and the
        stop's PPEC save alongside it)."""
        if not self.profile_id:
            return
        if (self._far_off_pole_night is not None
                and self._far_off_pole_night == _night_now()):
            bus.log("warning",
                    "native guider: not saving the calibration: the mount was "
                    "judged far off the pole tonight, so it was measured on a "
                    "geometry that will not hold; check polar alignment, and "
                    "the next start calibrates fresh", "guide")
            return
        if self._cal_discarded:
            bus.log("debug",
                    "native guider: not saving the calibration — it was "
                    "discarded (cleared, or dropped for a meridian flip); the "
                    "next start will calibrate fresh", "guide")
            return
        try:
            cal = self._engine.dump_calibration()
            if not cal:
                return
            # SIDECAR key (fix round #1): record the image scale this
            # calibration's px/ms rates were measured under, next to (not
            # inside) the engine's Cal fields — stripped again before
            # load_calibration. Upstream clears a calibration outright on a
            # >=1% image-scale change (mount.cpp:1332 ->
            # HandleImageScaleChange -> ClearCalibration, myframe.cpp:2902);
            # _cal_reusable applies the same 1% gate on reuse.
            cal["image_scale_arcsec"] = self._image_scale
            # Resolve BEFORE mkdir so a refused id creates nothing at all.
            p = self._profile_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(cal, indent=2), encoding="utf-8")
            bus.log("info",
                    f"native guider: saved calibration for profile "
                    f"{self.profile_id}", "guide")
        except Exception as e:  # pragma: no cover - best effort
            bus.log("warning",
                    f"native guider: could not persist calibration: {e}", "guide")

    def note_far_off_pole(self, far_off: bool) -> None:
        """Record that the mount is, or is no longer, judged far off the pole
        tonight (#1448). The resume ladder says so after a re-centre whose
        first error no tolerance accepts (``hub.CENTERING_FAR_OFF_ARCMIN``),
        and again, False, after one that centred clean. While it stands,
        ``_persist_calibration`` refuses to save, so a calibration taken
        there is used for the run and not kept for the next night."""
        self._far_off_pole_night = _night_now() if far_off else None

    def clear_calibration(self) -> bool:
        """Delete this profile's persisted calibration AND its persisted PPEC
        model (``<profile>.json`` + ``<profile>-gp.json``) so the NEXT
        ``start_guiding`` drives a fresh calibration walk and a fresh model
        (dossier §8.4/§6.8.6). Best-effort and non-fatal (used by
        ``DELETE /api/guide/calibration``); returns True when a file was
        removed. Does not disturb an in-flight guide loop.

        LATCHES the discard (GN-01). Deleting the files was never enough: the
        in-memory calibration outlived the delete, and the next
        ``_persist_calibration`` — the stop, or the meridian flip — wrote it
        straight back, so the operator's clear on 2026-09-06 was silently undone and
        the next start reused the very calibration the operator had thrown
        away. Cleared again only by a calibration this session establishes
        (since #848: one whose probation passed with no clear in between,
        which ``_discard_epoch`` tells)."""
        self._cal_discarded = True
        self._discard_epoch = getattr(self, "_discard_epoch", 0) + 1
        self._caps = None
        if not self.profile_id:
            return False
        removed = False
        try:
            for p in (self._profile_path(), self._profile_path("-gp.json")):
                if p.exists():
                    p.unlink()
                    removed = True
            if removed:
                bus.log("info",
                        f"native guider: cleared persisted calibration + PPEC "
                        f"model for profile {self.profile_id}", "guide")
        except Exception as e:  # pragma: no cover - best effort
            bus.log("warning",
                    f"native guider: could not clear calibration: {e}", "guide")
        return removed

    def _load_persisted_calibration(self) -> dict | None:
        """Read this profile's persisted calibration
        (``CONFIG_DIR/guider/<profile>.json`` — the file ``_persist_calibration``
        writes), or ``None`` if there is no profile, no file, or the file is
        unreadable/corrupt. Never raises — any failure here just means
        ``start_guiding`` falls back to a fresh calibration."""
        if not self.profile_id:
            return None
        try:
            p = self._profile_path()
            if not p.exists():
                return None
            data = json.loads(p.read_text(encoding="utf-8"))
            # CORRUPT-PERSISTENCE HARDENING (fix round #3a): valid JSON that
            # is not a dict (a list, a string...) must not reach
            # _cal_reusable's ``cal.get()`` and AttributeError out of the
            # reuse decision.
            if not isinstance(data, dict):
                bus.log("warning",
                        f"native guider: persisted calibration for profile "
                        f"{self.profile_id} is not a JSON object; ignoring",
                        "guide")
                return None
            return data
        except Exception as e:  # pragma: no cover - defensive
            bus.log("warning",
                    f"native guider: could not read persisted calibration: "
                    f"{e}", "guide")
            return None

    def _persist_gp_window(self) -> None:
        """Persist the trained PPEC gear-time model to
        ``CONFIG_DIR/guider/<profile>-gp.json`` on guiding stop (A5, dossier
        §6.8.6) as ``{"dumped_at": <wall epoch s>, "window": [[t, m, v, c],
        ...]}`` — ``dumped_at`` feeds the restore-side retain-or-reset
        downtime gate (amended spec §3-A5). Best-effort; nothing to save for a
        non-PPEC RA algorithm or an untrained model (the dump — completed
        measurements only, no pending row — is empty or a single point).

        Refuses while the calibration is discarded, for the same reason
        ``_persist_calibration`` does (GN-01): ``clear_calibration`` deletes
        BOTH files, the model is only ever restored alongside a reused
        calibration, and the stop that follows a clear must not put half of
        what was cleared back.

        ``dumped_at`` IS WHEN THE MODEL WAS LAST FED, not when this runs
        (#210). The restore re-phases the model by ``now - dumped_at``, so
        the stamp has to name the moment the model stopped learning. Stamped
        at write time, a stop that came minutes after the loop's last frame (a
        hung exposure, an idle stop) told the next start the model was fresh,
        and it was restored out of phase by the difference. ``now`` only when
        nothing has fed it this session.

        ONLY A MODEL THAT HAS MEASURED ENOUGH IS SAVED, AND NEVER OVER A
        BETTER ONE (#243). The window used to be saved whenever it had two
        rows. A session that locked and then lost the star holds only
        dead-reckoned rows, stamped with the dark-guiding variance and
        measuring nothing, and its stop replaced a model trained on a good
        night; the next start restored it as current. So the window must hold
        ``GP_MIN_MEASURED_POINTS`` measured rows, as many as the engine needs
        before it predicts, and at least as many as the saved model's
        window. A skipped save says why, once; the saved model stays as it
        was, byte for byte.

        A SAVED MODEL PROTECTS ITSELF ONLY WHILE IT COULD STILL BE RESTORED
        (#253, S2 orchestrator ruling 3). The engine restores a saved window
        only when ``now - dumped_at`` is under ``gp_restore_horizon_s`` (80 s
        on the default engine), so an older file will never be restored
        again. #243's rule counted it anyway, and after one long guided night
        its count blocked every shorter session's save: each quick stop and
        start (the stand-down every mosaic hop makes, spec 6.10) then began
        PPEC from nothing instead of keeping the model it had moments
        before."""
        if not self.profile_id or self._engine is None:
            return
        if self._cal_discarded:
            return
        try:
            window = self._engine.dump_gp_window()
            if not window:
                # A reactive RA algorithm has no model to save, and a PPEC one
                # that never saw a frame has nothing in it: not worth a line.
                return
            measured = _gp_measured_points(window)
            if measured < GP_MIN_MEASURED_POINTS:
                bus.log("info",
                        f"native guider: PPEC model for profile "
                        f"{self.profile_id} not saved: this session's window "
                        f"holds {measured} measured point(s) of the "
                        f"{GP_MIN_MEASURED_POINTS} the model needs before it "
                        f"predicts; any saved model is kept", "guide")
                return
            # 0 for a file the next start could no longer restore (#253, S2
            # orchestrator ruling 3): its count protects nothing.
            saved = self._saved_gp_measured_points()
            if saved > measured:
                bus.log("info",
                        f"native guider: PPEC model for profile "
                        f"{self.profile_id} not saved: this session's window "
                        f"holds {measured} measured points and the saved "
                        f"model's {saved}; the saved model is kept", "guide")
                return
            fed_at = self._gp_fed_at
            dumped_at = time.time() if fed_at is None else float(fed_at)
            p = self._profile_path("-gp.json")     # resolve before mkdir
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"dumped_at": dumped_at, "window": window}),
                         encoding="utf-8")
            bus.log("info",
                    f"native guider: saved PPEC model for profile "
                    f"{self.profile_id}", "guide")
        except Exception as e:  # pragma: no cover - best effort
            bus.log("warning",
                    f"native guider: could not persist PPEC model: {e}", "guide")

    def _saved_gp_measured_points(self) -> int:
        """How many measured rows the profile's saved PPEC window holds (#243),
        0 when there is no file, it cannot be read, or the next start could
        no longer restore it (#253, S2 orchestrator ruling 3). Quiet, unlike
        ``_load_gp_window``: this runs at a stop, where "starting fresh" would
        be the wrong sentence, and a file the restore would ignore has nothing
        in it worth protecting from a save."""
        try:
            p = self._profile_path("-gp.json")
            if not p.exists():
                return 0
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(
                    data.get("window"), list):
                return 0
            # The restore's own parse, so a file it rejects counts as none:
            # without a stamp, or with rows that are not four numbers, the
            # restore raises and starts fresh, and a count that skipped these
            # let a file nothing will ever restore block every save.
            dumped_at = float(data["dumped_at"])
            window = [(float(t), float(m), float(v), float(c))
                      for t, m, v, c in data["window"]]
            # #253, S2 orchestrator ruling 3: the count means something only
            # while the restore would still take the file, asked with the
            # restore's own downtime (``_restore_gp_window``: now minus the
            # stamp). Past the horizon it never will again, and a count kept
            # anyway blocks every shorter session's save. A stamp after now
            # is refused too, as the restore refuses it: the clock has stepped
            # back by an unknown amount, and a file that protected itself
            # until the clock caught up could block saves for as long as the
            # step was, which is #253 again from the other end.
            if not gp_could_restore(time.time() - dumped_at,
                                    data.get("period_s")):
                return 0
            return _gp_measured_points(window)
        except Exception:  # noqa: BLE001 - an unreadable file protects nothing
            return 0

    def _load_gp_window(self) -> tuple[float, list] | None:
        """Read this profile's persisted GP window
        (``CONFIG_DIR/guider/<profile>-gp.json``) as ``(dumped_at, points)``
        where ``points`` is a list of ``(t, measurement, variance, control)``
        tuples, or None when absent / corrupt. Never raises — a corrupt file
        logs and yields None (fresh model), mirroring the
        calibration-persistence hardening."""
        if not self.profile_id:
            return None
        try:
            p = self._profile_path("-gp.json")
            if not p.exists():
                return None
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(
                    data.get("window"), list):
                bus.log("warning",
                        f"native guider: persisted GP window for profile "
                        f"{self.profile_id} has an unexpected shape; ignoring",
                        "guide")
                return None
            dumped_at = float(data["dumped_at"])
            points = [(float(t), float(m), float(v), float(c))
                      for t, m, v, c in data["window"]]
            return dumped_at, points
        except Exception as e:  # pragma: no cover - defensive
            bus.log("warning",
                    f"native guider: could not read persisted GP window "
                    f"({e}); starting fresh", "guide")
            return None

    def _restore_gp_window(self) -> None:
        """Restore the persisted PPEC model into the live engine on the
        calibration-reuse path (A5). The engine applies the upstream
        retain-or-reset gate (amended spec §3-A5; ``GuidingStarted``,
        dossier §6.8.6): the ENTIRE window is restored — re-phased by the
        downtime since the dump — only when that downtime is within
        ``GpParams::retain_max_pct_period`` (40%) of one period (the threshold
        lives in the Rust engine; this side passes only the downtime).
        Otherwise the model starts fresh (logged). No-op for a non-PPEC RA
        algorithm or when there is no persisted window."""
        if not self.profile_id or self._engine is None:
            return
        loaded = self._load_gp_window()
        if not loaded:
            return
        dumped_at, points = loaded
        downtime_s = time.time() - dumped_at
        try:
            if self._engine.restore_gp_window(points, downtime_s):
                # #210: the restored window was last fed when the file says,
                # not now. The engine keeps the points' own timestamps and
                # carries the downtime separately, so a session stopped before
                # its loop feeds a frame must re-persist THIS stamp; stamping
                # the stop instead would hand the next restore a downtime short
                # by however long this session sat.
                self._gp_fed_at = dumped_at
                bus.log("info",
                        f"native guider: restored PPEC model for profile "
                        f"{self.profile_id} (downtime {downtime_s:.0f}s)",
                        "guide")
            else:
                bus.log("info",
                        f"native guider: PPEC model for profile "
                        f"{self.profile_id} not restored (downtime "
                        f"{downtime_s:.0f}s outside the retention window); "
                        f"starting fresh", "guide")
        except Exception as e:  # pragma: no cover - defensive
            bus.log("warning",
                    f"native guider: could not restore PPEC model ({e}); "
                    f"starting fresh", "guide")

    def _cal_reusable(self, cal: dict, current_dec_rad: float | None = None,
                      *, announce: bool = True) -> bool:
        """P2 reuse-compatibility gate (dossier §8.4 calibration data model +
        §9 items 3/4/6 "calibration adjustments at guide start"): a persisted
        calibration is safe to hand straight to
        ``GuideEngine.load_calibration`` + ``begin_guiding`` only when it is

        1. ``is_valid`` — a partial/failed calibration was never really
           stored as usable in the first place.
        2. recorded at the SAME camera binning as this session — §9 item 3's
           binning rescale (``rate *= old_binning/new_binning``) is not
           implemented here, so reusing a different-binning calibration's
           px/ms rates verbatim would silently misguide.
        3. carries a KNOWN declination (not the ``UNKNOWN_DECLINATION``
           sentinel) — §9 item 6's live RA dec-compensation, and sanity
           check #3 on the next flip, both need a real calibration
           declination to mean anything; a sentinel there means this
           calibration was never really scope-anchored.
        4. carries a KNOWN pier side (not "unknown") — the guiding-start
           auto-flip host contract (§9 item 4, ``_maybe_flip_for_pier``)
           can only detect and correct a pier-side CHANGE since calibration
           when the stored side is actually known; an unknown stored pier
           would silently skip that safety net.
        5. was measured at (within 1% of) THIS session's image scale — the
           ``image_scale_arcsec`` sidecar ``_persist_calibration`` writes
           (fix round #1). Upstream clears a calibration outright on a
           >= 1% image-scale change (mount.cpp:1332 ->
           ``HandleImageScaleChange`` -> ``ClearCalibration``,
           myframe.cpp:2902); a missing sidecar (a pre-fix-round persisted
           file) is treated as not reusable.

        A pier-side MISMATCH (known but different from the mount's current
        side) is deliberately NOT disqualifying here — that is exactly what
        ``_maybe_flip_for_pier`` (called by ``start_guiding`` right after
        this gate, for both the fresh and reused paths) corrects, the same
        way it would for a freshly-measured calibration."""
        def refuse(why: str) -> bool:
            # One announce-guarded line, in words only: no declination, scale
            # or pier value goes into the log (#1432). announce=False is the
            # dry-run call and stays silent.
            if announce:
                bus.log("warning",
                        f"native guider: refusing a persisted calibration "
                        f"{why} - calibrating afresh", "guide")
            return False

        if not cal or not cal.get("is_valid"):
            return refuse("that is empty or marked invalid")
        try:
            if int(cal.get("binning", -1)) != self._binning:
                return refuse("walked at a different guide camera binning")
            dec = cal.get("declination")
            if dec is None or float(dec) == _UNKNOWN_DECLINATION:
                return refuse("saved without a known declination")
            old_scale = cal.get("image_scale_arcsec")
            if old_scale is None:
                return refuse("saved without an image scale")
            old_scale = float(old_scale)
            if old_scale <= 0 or self._image_scale <= 0:
                return refuse("with an unusable image scale")
            if abs(1.0 - old_scale / self._image_scale) >= 0.01:
                if announce:
                    bus.log("warning",
                            f"native guider: refusing a persisted calibration measured at "
                            f"{old_scale:g} arcsec/px, this session is at "
                            f"{self._image_scale:g} - calibrating afresh", "guide")
                return False
        except (TypeError, ValueError):
            return refuse("with a field that could not be read")
        if cal.get("pier_side") in (None, "unknown"):
            return refuse("saved without a known pier side")
        # 6. is SQUARE enough to decompose a correction (#111). The engine
        #    raises its own advisory at this angle and nothing read it, so a
        #    calibration 39.83 degrees out of square was reused off disk by a
        #    stop-and-start -- the operator's most natural remedy handing the
        #    bad calibration straight back. Refusing here drives a fresh
        #    calibration walk instead, which is what the caller already does
        #    for every other arm of this gate.
        # 7. was walked at a declination where the RA rate still means what it
        #    meant (#18). An RA pulse moves the star by cos(dec), so a
        #    calibration walked at one declination under- or over-corrects at
        #    another by cos(now)/cos(then). On 2026-09-14 the guider reused a
        #    +34.4 calibration at +66.1, which is 49 per cent of the rate: it
        #    asked for a 1742 ms RA pulse against the 1000 ms cap and 88 to 98
        #    per cent of stars trailed.
        #
        #    The test is on the RATE RATIO, not on degrees. A fixed degree
        #    threshold is the wrong shape, as the issue notes: cos falls away
        #    sharply near the pole, so six degrees is nothing at +34 and
        #    everything at +66. The ratio says that by construction.
        if current_dec_rad is not None:
            cal_dec = cal.get("declination")
            if cal_dec is not None and float(cal_dec) != _UNKNOWN_DECLINATION:
                ratio = _ra_rate_ratio(float(cal_dec), current_dec_rad)
                if ratio is None or abs(ratio - 1.0) > _MAX_CAL_RA_RATE_DRIFT:
                    if announce:
                        bus.log("warning",
                                f"native guider: refusing a persisted calibration "
                                f"walked at declination "
                                f"{math.degrees(float(cal_dec)):.1f} deg for a "
                                f"target at {math.degrees(current_dec_rad):.1f} deg "
                                f"- the RA rate there is "
                                f"{'unusable' if ratio is None else f'{ratio:.0%}'} "
                                f"of what was measured - calibrating afresh", "guide")
                    return False
        ortho = _folded_ortho_deg(cal)
        if ortho > _MAX_CAL_ORTHO_ERROR_DEG:
            if announce:
                bus.log("warning",
                        f"native guider: refusing a persisted calibration whose "
                        f"axes are {ortho:.1f} deg from orthogonal (limit "
                        f"{_MAX_CAL_ORTHO_ERROR_DEG:.1f}) - calibrating afresh",
                        "guide")
            return False
        return True

    # ------------------------------------------------------------ guide frame

    async def guide_frame(self) -> bytes | None:
        """An auto-stretched PNG of the guide camera for the live UI.
        While the guide loop runs this is a tile cropped around the brightest
        pixel of the last looped frame. Otherwise it is the FULL frame, no crop,
        width-capped at ``_IDLE_PREVIEW_MAX_WIDTH``; when connected but idle the
        frame is grabbed on demand, again once the cached one is older than
        ``_IDLE_PREVIEW_TTL_S``, so the panel keeps getting new pictures instead
        of the first one forever. Never raises — returns None on any failure so
        the endpoint answers 404 rather than 500."""
        try:
            data = self._last_frame
            loop_running = self._loop_task is not None and not self._loop_task.done()
            # AGE, not emptiness: nothing empties the cache, so `data is None`
            # alone stopped asking the camera after the very first frame.
            stale = (data is None
                     or (time.monotonic() - self._last_frame_at) > _IDLE_PREVIEW_TTL_S)
            if self.shares_the_imaging_sensor:
                # OAG rig: our "guide camera" IS the imaging camera. Re-exposing
                # it on AGE would take the sensor out from under the imaging
                # train, mid-sequence, every couple of seconds, for a panel
                # nobody is guiding with. Emptiness still grabs, so this rig
                # keeps exactly the one-grab-per-panel-open behaviour it had
                # before the age gate existed — the fix above is for rigs with a
                # camera of their own to expose.
                #
                # The hub refuses this case on the guide-CAMERA path
                # (_guide_preview_source), but reaches that test only when no
                # guider answered, so a native guider walks straight past it.
                # Deliberately NOT re-deriving the hub's source order here: two
                # copies of that order silently diverged once already
                # (test_guide_preview_source.py). This asks the only question
                # this object can answer about itself.
                stale = data is None
            if stale and self.connected and not loop_running:
                # Idle but connected: the guide camera can produce a frame on
                # demand (don't touch the camera while the loop owns it). A
                # failed grab leaves ``data`` on the previous frame — old-but-real
                # beats blanking a panel that had a picture a moment ago.
                with contextlib.suppress(Exception):
                    fresh = await self._idle_preview_frame()
                    if fresh is not None:
                        data = fresh
            if data is None:
                return None
            import numpy as np

            from ..imaging.processing import to_png

            a = np.asarray(data)
            if a.ndim != 2 or a.size == 0:
                return None
            if not loop_running:
                # Idle: the panel is asking for the guide FIELD, not a star.
                return to_png(a, stretch=True, max_width=_IDLE_PREVIEW_MAX_WIDTH)
            y, x = np.unravel_index(int(np.argmax(a)), a.shape)
            r = 48
            y0, y1 = max(0, int(y) - r), min(a.shape[0], int(y) + r)
            x0, x1 = max(0, int(x) - r), min(a.shape[1], int(x) + r)
            tile = a[y0:y1, x0:x1]
            return to_png(tile, stretch=True, max_width=max(int(tile.shape[1]), 192))
        except Exception:
            return None

    async def _idle_preview_frame(self):
        """ONE on-demand preview exposure, SHARED by every poller that asks
        while it is in flight.

        The panel starts a new request every 2.5 s whether or not the previous
        one landed (GuideFramePreview.tsx), and a guide exposure plus USB
        readout plus a PNG encode can outlast that — so once the idle branch
        fires on age rather than on emptiness, two overlapping pollers would
        both reach ``expose()`` and race two readouts over one buffer. The
        hub's single-flight (``Hub.guide_preview_png``) guards only its own
        guide-CAMERA branch and never reaches this one.

        Shielded: a client that drops the ``<img>`` load cancels its own WAIT,
        never the exposure — a camera killed mid-readout stays wedged for the
        run that follows. A COMPLETED task is replaced rather than re-awaited,
        so sequential polls each reach the sensor (that is the whole point)."""
        task = self._preview_task
        if task is None or task.done():
            task = asyncio.ensure_future(self._expose_preview_frame())
            self._preview_task = task
        return await asyncio.shield(task)

    async def _expose_preview_frame(self):
        """The preview exposure itself, in its own coroutine so overlapping
        callers can share one in-flight frame. Stamps the cache so the next
        poll's age test is measured from THIS frame."""
        frame = await self.cam.expose(self._exposure_s, self._gain,
                                      self._offset, binning=self._binning)
        data = frame.data
        self._last_frame = data
        self._last_frame_at = time.monotonic()
        return data
