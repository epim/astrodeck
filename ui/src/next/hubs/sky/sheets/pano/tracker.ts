// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// The panorama scanner's keyframe tracker (SPEC-v2 4.3, 4.6-4.8, 4.10, 4.11), stages v0 (T19) and 2 (T27).
//
// From sensors only, the tracker decides which camera frames become keyframes (the rule of 4.3), keeps each
// keyframe's central strip, places it and paints it into the band panorama. v0 places every keyframe by the
// predictor: the correction C is the identity, so a keyframe's pose is its prediction G. Sensor-only mode (7.7) keeps
// that path exactly.
//
// Stage 2 (T27, when `sensorOnly` is false) aligns each committed frame against the previous keyframe, or the nearest
// one for a revisit (`alignPair`, 4.6), fuses the image pose with the gyro-predicted one by their variances (4.7), grades
// the result against the innovation gate, keeps the chain of image edges, runs the steady-pair focal ratios of 4.8 and,
// at the lock, re-solves every edge at the locked focal, re-fuses the chain, recomputes the sigmas and repaints through
// `pump`. It also chains the exposure gains (4.10), revisits amber stretches (rule 5) and feeds the latency estimator
// with dOmega, the change of heading rate between the two keyframes of a pair (4.5).
//
// Stage 3 (T28) closes the loop (4.9). From |unwrappedDeg| = 350, with one of the first 4 keyframes within 15 degrees of the
// newest one's axis (loop.ts), the newest keyframe is matched against it with the closure window of `alignPair`. A match is
// tried only where the view does not repeat along the yaw direction inside the window (S36: a lock one texture period off is
// as good a match as the truth, and no gyro gate can tell them apart, see `matchClosure`) and is accepted only when its
// residual against the gyro is within 3 sigma of the gyro's own uncertainty and its zncc reaches ACCEPT.closureZnccMin. An
// accepted match starts the closure solve (below) and, when that settles, is applied in order: the focal from the closure
// (`closeLoop`, only on a locked focal, S19), every edge as the solve measured it at that focal and the chain re-fused, the
// residual that is left spread linearly in cumulative angle along the chain (rotation and log gain), sigmas recomputed with
// sg = 0.00139, and the whole ring repainted through `pump`. A ring that never locked, a RangeError from `closeLoop`, a solve
// that does not settle, or no match by |unwrappedDeg| = 381.5 closes by gyro: no correction, the focal kept as it is, and
// `loop.why` says why.
//
// WP 16.2 (#1344), the closure solve. A closure match read from a chain that is a few degrees wrong lands in the wrong basin of the
// same texture, so the closed focal inherited the match's error; and an edge re-solved from the correspondences of a read taken off
// the true focal keeps that read's pinhole offset (1.5 % short at a focal 5 % off, the same on every edge). The solve therefore
// iterates the focal and the chain together, at most SOLVE_MAX_PASSES times: each pass re-MEASURES every edge at the candidate focal
// (alignPair again), fuses the chain on those edges, reads the closure match again from that chain's own seed, and takes the next
// focal from the ring residual (the 1 / f law, then secant steps), until the residual of the ring is under SOLVE_TOL of the turn.
// It runs on private copies, one pump tick at a time with at most SOLVE_CALLS_PER_TICK aligner calls a tick: until it settles the
// tracker is exactly what it was (the ring is open, `loop.closed` false, the chain, focal, raster and keyframe poses untouched, and
// keyframes keep being committed at the lock's focal). Then it is adopted at once, or it is dropped and nothing was changed: a solve
// that does not settle publishes no focal, edge or pose it did not measure and the ring closes by gyro. Finish completes a solve in
// flight on the spot (`closeAtFinish`). A keyframe committed meanwhile is chained after the closing keyframe at adoption.
//
// #1201 stage 2b (#1341, #1344), the lock refresh. A lock more than about 4.5 % off makes the chain turn too far and leaves the closure no true match to
// find, so the lock is refreshed while the ring turns, at 90, 180 and 270 degrees: the same passes as the closure solve (every edge re-measured at a trial
// focal, the chain fused on private copies, a few aligner calls a pump tick) until the image yaw of the image-led steps equals the gyro's. The lock becomes the
// gyro-degree focus of the chain so far, the same at every prior, and the ring then closes by image at each (`maybeStartRefresh` to `refreshAdopt`). A
// refresh that does not settle writes nothing. `TrackerOptions.refreshLock` false turns it off, for tests that grade the closure on a lock they give it.
//
// T30 (integration, SPEC-v2 12.4): a closure partner must have been taken at the ring's own rate (`atRingRate`), the closed focal is
// refined by secant steps (S44; since WP 16.2 over re-measured edges), the residual is spread from the early partner on, a ring that turned a
// full circle and has no closure is closed by gyro at Finish (S42), a gyro-placed keyframe past a full turn continues the chain
// (S43), and the latency estimator is fed only from gyro rates (S46). The steady-pair limit is widened to 5 deg/s (STEADY_SPAN_DEG_S).
//
// Conventions kept from the spec, because a sign here shows only as a lock that never comes (S19):
//   * qBA is the b-from-a camera rotation, qBA = qinv(P_b) . P_a (S1); the prediction is qinv(C_a . G_b) . P_a =
//     qinv(G_b) . G_a with C_a = P_a . G_a^-1 (C of the newest keyframe on a chain step), and the image pose is
//     P_a . qinv(qBA).
//   * the innovation v = log(P_g^-1 . P_img) and every variance are in the camera axes of the candidate: x pitch, y
//     yaw, z roll (S38).
//   * every rate behind dOmega and the steady-pair test is the magnitude PoseTrack.rateAt hands in (the mapped gyro once
//     its axis mapping is confirmed, else its own orientation chord; S33, S41) with the sign of the predictor's heading
//     chord, never two consecutive samples (S10, S31). A gyro that reads quiet while the predictor turns is not believed.
// Everything here is synchronous plain TypeScript over typed arrays, so the replay harness times the production path (3.1).
import { DEG, pixelLuminance } from '../photosphereGeometry';
import { alignPair } from './align';
import type { RgbStrip } from './align';
import { CLOSURE_MIN_DEG, CLOSURE_RETRY_MAX_DEG, closureCandidates, distributeClosure, repeatsAlongYaw } from './loop';
import { REFOCUS_MAX_FACTOR } from './focal';
import { CHORD_MAX_MS, CHORD_MIN_MS } from './poseTrack';
import { buildPyramid, prepareTemplate } from './pyramid';
import {
  angleBetweenDeg, axisSeparationDeg, elevationDeg, expSO3, headingDeg, intrinsicsAt, logSO3, qinv, qmul, qrotate, rotationFromRays,
  unprojectPixel, worldYaw,
} from './rotation';
import { PixClass } from './types';
import type {
  AlignResult, AnalysisFrame, BandPanoramaLike, CaptureRecord, Edge, FocalLike, FocalSnapshot, FrameDetail, FrameOutcome, FrameStep,
  Intrinsics, KeyClass, Keyframe, LatencyLike, LockRefreshRecord, LoopState, LoopWhy, PredictorMode, Prediction, Pyramid, Quat, SliceSource, Template,
  TrackerOptions, V3,
} from './types';

export const STEP_DEG = 4, WINDOW_DEG = 2, FIRST_KF_MAX_WAIT_MS = 300, MAX_KEYFRAMES = 140, STRIP_HALF_DEG = 10, TRAILING_MAX_DEG = 10;
  // a trailing-fill commit keeps its strip out to 3 + trailingDeg on the trailing side (at most 13 degrees), so a fill of up to
  // TRAILING_MAX_DEG meets the previous slice with no alpha or coverage hole (4.11, S12); off the level its trailingDeg is
  // (d - S) / cos(pitch), capped at TRAILING_MAX_DEG, which is where the raster clamps it (S34)

// ---- Predictor variance, placement sigma and the innovation gate (4.7) ------

/** Gyro drift, 2 deg/min. */
const DRIFT_DEG_S = 2 / 60;
/** Gyro scale sd (sg): 2 % before closure; 0.5 degrees of closure noise over 360 after an image closure. */
const SCALE_SD = 0.02, SCALE_SD_CLOSED = 0.00139;
/** EIS offset: 0.3 between keyframes whose heading rates differ by under 2 deg/s, else 1.0 (ASSUMED until D0). */
const EIS_STEADY_DEG = 0.3, EIS_ACCEL_DEG = 1.0, EIS_STEADY_BELOW_DEG_S = 2;
/** The extra term of the absolute-only predictor (no usable gyro). */
const ABSOLUTE_ONLY_DEG = 1.0;
/** Per chain step of an aligned keyframe (the LK precision, ASSUMED), and the gravity-level floor of the rest. */
const ALIGNED_STEP_DEG = 0.05, PLACEMENT_FLOOR_DEG = 0.5;

/** Sigma_g of 4.7, deg^2 per axis: (0.02 dPsi)^2 + (drift dt)^2 + (sigma_tau dOmega)^2 + sigma_eis^2, plus 1.0^2 in
 *  absolute-only mode. sigma_tau is the latency sigma in seconds. The worked cases of a 4-degree step at
 *  4.6 keyframes/s give 0.311 (steady, tau applied), 0.321 (steady, prior tau), 1.006 (accelerating) and 1.047
 *  (absolute-only, steady). */
export function predictorVarianceDeg2(mode: PredictorMode, dPsiDeg: number, dtS: number, dOmegaDegS: number, sigmaTauMs: number): number {
  const eis = Math.abs(dOmegaDegS) < EIS_STEADY_BELOW_DEG_S ? EIS_STEADY_DEG : EIS_ACCEL_DEG;
  const v = (SCALE_SD * dPsiDeg) ** 2 + (DRIFT_DEG_S * dtS) ** 2 + (sigmaTauMs / 1000 * dOmegaDegS) ** 2 + eis ** 2;
  return mode === 'absolute-only' ? v + ABSOLUTE_ONLY_DEG ** 2 : v;
}

/** The placement sigma of 4.7, degrees. Aligned: 0.05 sqrt(max(1, s)) with s the chain steps to the gauge
 *  (keyframe 0). Otherwise sqrt((sg dPsi)^2 + (drift dt)^2 + 0.3^2 + (sigma_tau omega)^2 + sigma_anchor^2), at least
 *  0.5, where dPsi and dt run to the nearest anchor in chain order and 0.3 is the steady EIS term. The caller
 *  resolves the closure: after an image closure it passes s = min(s, K - s), the nearer anchor on either side, and
 *  `closed`, which switches sg from 0.02 to 0.00139 (a gyro closure measures no scale, so it passes false). */
export function placementSigmaDeg(o: { aligned: boolean; stepsToGauge: number; dPsiToAnchorDeg: number; dtToAnchorS: number;
  omegaDegS: number; sigmaTauMs: number; anchorSigmaDeg: number; closed: boolean }): number {
  if (o.aligned) return ALIGNED_STEP_DEG * Math.sqrt(Math.max(1, o.stepsToGauge));
  const sg = o.closed ? SCALE_SD_CLOSED : SCALE_SD;
  const s = Math.sqrt((sg * o.dPsiToAnchorDeg) ** 2 + (DRIFT_DEG_S * o.dtToAnchorS) ** 2 + EIS_STEADY_DEG ** 2
    + (o.sigmaTauMs / 1000 * o.omegaDegS) ** 2 + o.anchorSigmaDeg ** 2);
  return Math.max(PLACEMENT_FLOOR_DEG, s);
}

/** |v| <= 1 + 3 sigma_g once the focal is locked or has at least 3 ratios (v is then re-solved at f_best); before
 *  that the gate widens by 0.5 |dPsi_gyro|, 2 degrees at a 4-degree step. */
export function innovationGateDeg(o: { locked: boolean; ratios: number; dPsiGyroDeg: number; sigmaGDeg: number }): number {
  const gate = 1 + 3 * o.sigmaGDeg;
  return o.locked || o.ratios >= 3 ? gate : gate + 0.5 * Math.abs(o.dPsiGyroDeg);
}

// ---- The tracker ------------------------------------------------------------

/** Degrees into [-180, 180). */
const wrap180 = (deg: number) => ((((deg + 180) % 360) + 360) % 360) - 180;
/** The camera looks along its own -z (3.2). */
const FORWARD: V3 = [0, 0, -1];
/** Commits and replacements compare a rate with these fractions of rateMax and of the held candidate's rate (4.3). */
const STEADY_FRAC = 0.3, REPLACE_FRAC = 0.8;
/** The gap cue's threshold: an unpainted run this wide is a gap (gapDeg) and, bracketed by two keyframes, fires rule 8. */
const GAP_MIN_DEG = 2;
/** A slice's feather reaches 0 this far from its centre, or 3 + trailingDeg on the trailing side of a fill (4.11). */
const FEATHER_EDGE_DEG = 3;
/** sliceMsP50 is the median over this many of the newest slice paints. */
const SLICE_MS_WINDOW = 32;

// ---- Stage 2 (T27) -------------------------------------------------------------

/** Rule 5 (4.3): the slit under the frame is 2 x this many degrees wide, and a revisit needs a rate this fraction of rateMax. */
const SLIT_HALF_DEG = 3, REVISIT_RATE_FRAC = 0.5;
/** Class (4.7): aligned needs W_yaw at least this, computed without the focal term. */
const ALIGNED_W_YAW = 0.5;
/** Steady pairs (4.8): the heading rates of every keyframe in the span differ by less than this (strict), and the span
 *  starts this long after the onset, which is the first keyframe or the last time the rate rose through ONSET_RATE.
 *  The spec says 2 deg/s. T30 widened it to 5 (R17 names the widening): a rate read from the gyro at one frame wobbles by 3 to 5
 *  deg/s under the hand tremor of the realism pan routes (13.3: 0.3 degrees at 0.5 to 3 Hz), so four keyframes within 2 of each
 *  other are rare, and on the chart yard and treeline cases the focal locked at keyframe 32 to 68 of about 78 where 4.8 expects
 *  about 8 to 13, which left the whole first ring on the prior's 10 % error, the live overlay drifting by 3 degrees and the
 *  closure's candidates gone. Measured on the treeline, the chart yard and its 33-degree lens: a limit of 2 locks at keyframes 49,
 *  49 and 68, of 4 at 15, 15 and 31, of 5 at 10, 10 and 23, of 6 at 10, 10 and 12, of 8 at 8, 8 and 9 (the T30 report has the gate
 *  tables). 6 is the first limit at which trackerAlign.test.ts's 80 ms latency ring reads tau 13 ms high (92.9 against 80): a span
 *  of unequal rates read before tau is applied carries the latency times dOmega into its ratio, 0.15 degrees at 5 deg/s with a
 *  30 ms prior error, and a stabiliser's offset, which saturates at its margin and does not follow dOmega, is not in it. */
const STEADY_SPAN_DEG_S = 5, ONSET_SKIP_MS = 500, ONSET_RATE_DEG_S = 5;
/** A heading rate below this is no motion: its sign is whatever, and the heading chord is not needed. */
const STILL_RATE_DEG_S = 0.5;
/** The gyro's magnitude takes the heading chord's sign only when the chord shows at least this fraction of it, so a
 *  nod (a large |omega| and no heading change) is not read as a pan. */
const HEADING_SHARE = 0.3;
/** A gyro rate below the heading chord by more than this factor and this margin is not the same turn (S33). */
const QUIET_GYRO_FACTOR = 2, QUIET_GYRO_DEG_S = 1;
/** Chained gains (4.10): each step's ratio of overlap means is clamped to this range. */
const GAIN_STEP_MIN = 0.67, GAIN_STEP_MAX = 1.5;
/** The tilt of C is pulled toward zero (4.5, Level). The gravity-referenced predictor's tilt is good to TILT_SIGMA_DEG, and the
 *  image chain adds a random walk of ALIGNED_STEP_DEG a keyframe to the tilt of C, so the steady-state gain of that walk
 *  observed through the pull is 0.05 / 0.5 = 0.1 of C's tilt a keyframe. A pull of 1 %, which is what the image's own sigma
 *  alone would give, let a 2-degree tilt of C build over a ring: the image chain turns about a slightly tilted axis whenever
 *  its focal is a little off, and nothing but this pull holds it to gravity. */
const TILT_SIGMA_DEG = 0.5, TILT_PULL = ALIGNED_STEP_DEG / TILT_SIGMA_DEG;
/** Horn re-solve needs at least this many correspondences (the grid gives up to 16). */
const HORN_MIN_CORR = 4;
/** A chain commit aligns against the previous keyframe unless the gyro puts it farther than this from it, and then against
 *  the nearest one in the corrected frame (a turn back past the first keyframes). Past 20 degrees less than half of a
 *  41-degree frame overlaps. */
const CHAIN_REF_MAX_DEG = 20;
/** The S34 widening of a trailing fill is 1 / cos(pitch), with the cosine kept from collapsing near the zenith. */
const MIN_COS_PITCH = 0.25;
/** S32: a relative sample within this long of Begin replaces a first keyframe taken from an absolute-only sample. */
const REANCHOR_WITHIN_MS = 1000;
/** Samples of the predictor's heading kept for the heading chord, ms. */
const HEADING_KEEP_MS = 600;
/** An unknown heading-rate change is treated as an accelerating one (|dOmega| = 2 is not below 2). */
const UNKNOWN_DOMEGA_DEG_S = 2;

// ---- Stage 3 (T28) -------------------------------------------------------------

/** The closure's residual against the gyro-predicted closure must be within this many sigma of the gyro's uncertainty (S36). */
const CLOSURE_GATE_SIGMAS = 3;
/** A closure partner turned at least this fraction of the ring's typical rate (see `atRingRate`). */
const CLOSURE_RATE_FRAC = 0.75;
/** The closure solve (WP 16.2). At most SOLVE_CALLS_PER_TICK aligner calls run in one `pump`, which the scanner calls once a frame: an
 *  edge re-measured with its template costs 2.78 ms on the dev PC (align.bench.ts: alignPair with RGB strips 2.566 ms = 0.575 reference
 *  units, prepareTemplate 0.211 ms = 0.047 units), so two are 5.6 ms, 17 % of a 30 fps frame there, and under one frame on a device up
 *  to 4.5 times slower; the bench has not been run on a phone. A ring's solve is 150 to 230 calls, so 75 to 115 frames (2.5 to 4 s at 30
 *  fps), and Finish completes what is left on the spot. The solve is settled when the ring's residual is under SOLVE_TOL of its turn
 *  (0.1 %, 0.36 degrees: the closed focal's own sd is 0.139 %), and gives up after SOLVE_MAX_PASSES passes. */
export const SOLVE_CALLS_PER_TICK = 2, SOLVE_MAX_PASSES = 6, SOLVE_TOL = 0.001;
/** The lock refresh (#1201 stage 2b, #1341), the cure for a lock that is short or long by more than the ring closure can recover from: a lock more than
 *  about 4.5 % short makes the chain turn too far, keyframing stops while the camera is still 25 to 35 degrees short of keyframe 0, and the ring's
 *  closure has no true match to find (WP 16.2 design, section 3). So the lock is refreshed while the ring turns, at each of these turns, to the
 *  gyro-degree focus of the chain so far. Measured on the synthetic ring (priors 0.90 to 1.10): the ring closes by image at every prior, the closed
 *  focal -0.33 % of the truth at each (spread 0.00 points; before, -4.16 % from a false match to no closure), the worst keyframe 0.14 degrees (before
 *  0.34 to 18.5), for 115 to 135 more aligner calls a ring in three bursts. What it costs: the live overlay before the closure sits at the
 *  gyro-degree focus, 2.4 to 2.9 degrees p95 off in the simulator where it was 1.0 to 3.0 depending on the prior; the owner accepted that (#1341).
 *  A refresh starts no later than REFRESH_UNTIL_DEG, and is conditional on nothing: the chain's deviation from the gyro at the first refresh does not
 *  tell the rings that close from those that do not (-1.09 to +1.82 % in the rig, -0.4 to -1.6 % in the simulator). */
/** A refresh runs REFRESH_CALLS_PER_TICK aligner calls in a pump, twice the closure solve's SOLVE_CALLS_PER_TICK: while it runs the live overlay is the old
 *  lock's, and a refresh that takes twice as long leaves the overlay that much longer on it. Measured on the two built simulator cases replayed through
 *  the pano scanner at their focal priors 0.9, 1.0 and 1.1 (raw p95 of the overlay after the ring's own correction, the gated figure; the gate is 1.0):
 *  treeline at 1.1, 2 calls a tick 1.070 (gate failed), 3 calls 1.008 (failed), 4 calls 0.966, 8 calls 0.861; run to completion in one commit 0.903. At 4 calls
 *  treeline passes every gate at every prior and chartyard's verdicts are what they were but for `no_omissions` (#1416). Four calls are 11 ms on the dev PC
 *  (align.bench.ts: 2.78 ms an edge), a third of a 30 fps frame; the bench has not been run on a phone. */
export const REFRESH_CALLS_PER_TICK = 4;
export const REFRESH_AT_DEG = [90, 180, 270] as const, REFRESH_UNTIL_DEG = 340;
const finite = (x: number | null | undefined): x is number => typeof x === 'number' && Number.isFinite(x);
const RAD_TO_DEG2 = (180 / Math.PI) ** 2;
const IDENTITY: Quat = [1, 0, 0, 0];
const UP: V3 = [0, 0, 1];

/** What onFrame decided for a frame it asked the scanner to read back, kept until hold() brings the pixels. */
interface Ask {
  commit: boolean; d: number | null; nearest: number; unwrapped: number;
  revisit: boolean;      // rule 5: held apart from the window's candidate, and aligned against `nearest`
  gUnwrapped: number;    // the predictor's unwrapped heading at this frame
  omega: number | null;  // the signed heading rate at this frame, deg/s (null when unknown)
  omegaGyro: boolean;    // omega's magnitude is a gyro rate, not the orientation chord (S46)
}

/** A trailing fill (4.3 rule 6): the extra degrees painted on one side, -1 the image's left, +1 its right, 0 none. */
interface Fill { deg: number; side: -1 | 0 | 1 }

/** The held candidate (4.3 rule 3): everything a keyframe needs, extracted at hold() because the camera may reuse
 *  the readback buffer. */
interface Candidate {
  frameId: number; t: number; pred: Quat; rate: number; up: V3; extrapolatedMs: number;
  strip: Uint8Array; stripX0: number; stripW: number; stripH: number; skyLuma: number;
  d: number | null;      // axis distance to the nearest keyframe; null for the first keyframe
  nearest: number;       // that keyframe's id; -1 for the first
  unwrapped: number;     // the unwrapped heading of the frame (see trackHeading)
  fill: Fill;            // decided at hold(), because the strip is sized from it
  // Stage 2 only:
  pyr: Pyramid | null;   // L1 and L2 luma of the frame, built at hold() for the same reason as the strip
  mode: PredictorMode;   // the predictor that produced `pred` (Sigma_g reads it)
  tauMs: number;         // the latency the prediction was taken at (tauUsed of 4.5)
  revisit: boolean;
  gUnwrapped: number;
  omega: number | null;
  omegaGyro: boolean;
}

/** What the fusion needs to run again for a keyframe, kept per id: the lock re-fuses the whole chain from these. */
interface Link {
  ref: number;               // the keyframe this one was aligned against (-1 for keyframe 0)
  revisit: boolean;
  edge: Edge | null;         // the accepted image edge; null when the gyro placed the keyframe
  fMeas: number;             // the fNorm edge.qBA is expressed at
  mode: PredictorMode;
  dPsiDeg: number;           // heading change of the predictor from ref to this keyframe, signed
  dPitchDeg: number;         // elevation change likewise
  dtS: number;               // |t - t_ref|, seconds
  dOmega: number | null;     // signed heading rate here minus there, deg/s
  omega: number | null;      // signed heading rate here
  omegaGyro: boolean;        // omega's magnitude is a gyro rate (S46): only such pairs feed the latency estimator
  gUnwrapped: number;        // the predictor's unwrapped heading
  tauMs: number;
  /** A keyframe taken past a full turn (|unwrappedDeg| >= 360): when no image edge places it, the gyro continues from the keyframe
   *  committed just before it, which is the closed chain, and never from `ref`, the early keyframe the live axis has come back to,
   *  whose correction knows nothing of the whole turn's gyro error (S43). */
  wrapped: boolean;
  fast: boolean;             // committed above rateMax: class blurred whatever the image says
  steps: number;             // chain steps to the gauge (keyframe 0)
  mismatch: boolean;         // textured and refused, or accepted by alignPair and refused by the gate
  wYaw: number | null;       // W_yaw of the last fuse (with the focal term); null when the gyro placed the keyframe
}

/** The closure solve in flight (WP 16.2): the candidate focal, the edges re-measured at it and where the pass stands. Everything here is
 *  private to the solve; the chain is written only when it settles. */
interface PassState {
  last: number;                     // the solve works on keyframes 0..last, a later commit is chained after it at adoption
  f: number;                        // this pass's candidate focal
  measured: Map<number, Edge>;      // this pass's re-measured edges by link id
  poses: Quat[]; edges: (Edge | null)[]; wYaw: (number | null)[];   // the chain fused on this pass's edges, per keyframe id
  sdPct: number;                    // the lock's sd, which the passes fuse with (a provisional closeLoop sets the closed sd on the estimator)
  stored: { edge: Edge | null; fMeas: number }[];   // each link's edge (a copy, with the rotation it had) and the focal it was read at as the solve began:
                                                    // the passes read these, never the links, which a provisional closure re-solves (and may gate) in place
}

interface ClosureSolve extends PassState {
  a: Keyframe; b: Keyframe;         // the early partner and the keyframe the ring closed at (the newest when the solve began); last is b.id
  res: AlignResult;                 // the closure match as last read
  fLock: number;                    // the focal the ring was read at when the solve began (the estimator's lock)
  aPose0: Quat; bPose0: Quat;       // the poses of the partners when the solve began: loop.preDeg is taken against them
  dir: 1 | -1;
  pass: number;
  phase: 'measure' | 'match';
  ids: number[];                    // the links to re-measure this pass, in order; none on pass 1, which holds the chain as it stands
  cursor: number;
  prevF: number; prevG: number;     // the previous pass's focal and ring residual, for the secant step
  calls: number;                    // aligner calls the solve has made
  snap: ClosureSnapshot | null;     // the chain at the closing commit, when a provisional closure was applied (what dropping or adopting restores first)
}

/** The lock refresh in flight (#1201 stage 2b): the same passes as the closure solve (re-measure every edge at the candidate focal, fuse the chain on
 *  private copies, take the next focal from the residual), with no closure match: the residual is the image yaw of the image-led steps minus the
 *  gyro's over the same steps, so it settles on the gyro-degree focus of the chain so far. */
interface LockRefresh extends PassState {
  f0: number;                       // the focal the lock stood at when the refresh began
  dir: 1 | -1;
  pass: number;
  ids: number[];                    // the links to re-measure this pass, in order; none on pass 1, which holds the chain as it stands
  cursor: number;
  prevF: number; prevG: number;
  calls: number;
  turnedDeg: number;                // |loop.unwrappedDeg| when it began
}

/** The chain as the closing commit left it, for keyframes 0..last: what a provisional closure changes and a drop must put back exactly. */
interface ClosureSnapshot {
  last: number;
  poses: Quat[]; cls: KeyClass[]; gains: [number, number, number][]; sigma: number[]; cYaw: number[];
  edges: (Edge | null)[]; qBA: (Quat | null)[]; fMeas: number[]; wYaw: (number | null)[];
  edgeList: Edge[]; tpl: { id: number; f: number; tpl: Template } | null; focal: FocalSnapshot;
}

/** A pass's numbers (see `solveEvaluate`). */
interface SolveEval { trueDeg: number; thetaImg: number; thetaGyro: number; gyroTotal: number; target: number; g: number }

/** The outcome of fusing one keyframe: what the capture log, the class and the latency estimator need. */
interface Fused {
  accepted: boolean; innovationDeg: number | null; wYaw: number | null;
  imgMinusGyroDeg: number | null;   // heading of the image pose minus heading of the gyro pose: the r of 4.5
}

export class Tracker {
  private readonly pano: BandPanoramaLike;
  private readonly focal: FocalLike;
  private readonly latency: LatencyLike;
  private readonly frameW: number;
  private readonly frameH: number;
  private readonly maxKeyframes: number;
  /** True is the control (7.7): the v0 sensor placement, no alignment. False aligns, fuses and locks the focal (T27). */
  protected readonly sensorOnly: boolean;
  private active = false;
  private rateMax = 40;

  private readonly kfs: Keyframe[] = [];
  /** Per keyframe id: the trailing fill it was committed with (4.3 rule 6), repainted with it. */
  private readonly trailing: Fill[] = [];
  /** Per keyframe id: the unwrapped heading of its frame. */
  private readonly unwrappedAt: number[] = [];
  private readonly edgeList: Edge[] = [];
  private readonly records: CaptureRecord[] = [];
  private readonly loopState: LoopState = {
    closed: false, method: null, why: null, matchZncc: null, preDeg: null, postDeg: null, match: null, unwrappedDeg: 0,
  };
  /** The closure solve in flight (see the header, WP 16.2), or null. */
  private solve: ClosureSolve | null = null;
  private refresh: LockRefresh | null = null;
  private readonly refreshLog: LockRefreshRecord[] = [];
  private refreshedAtDeg = 0;         // the largest of REFRESH_AT_DEG a refresh has been started for
  private readonly refreshOn: boolean;
  /** What the image closure did to the focal: the locked value, the closed one and the gyro scale (the gyro's own turn over the ring
   *  against the true turn, s_g = T_gyro / T_true - 1; the edges are measured at the closed focal, so they are in true degrees and
   *  `closeLoop`'s own figure, which assumes gyro degrees, is not used). Null until an image closure (a gyro closure measures none of it). */
  private closure: { fLock: number; fClosed: number; gyroScale: number } | null = null;

  private frames = 0;                 // onFrame calls: the frame number of a record whose frame was never read back
  private lastT = 0;                  // t of the newest onFrame call
  private beginT: number | null = null;   // t of the first active frame, from which rule 0's 300 ms run
  private wasActive = false;
  private capNoted = false;
  private heading: number | null = null;
  private unwrapped = 0;
  /** The span of the unwrapped live heading over active frames since keyframe 0, relative to it. */
  private visitedLo = 0;
  private visitedHi = 0;
  private ask: Ask | null = null;
  private cand: Candidate | null = null;
  /** Rule 5: the revisit's candidate, held apart so that the window's candidate survives it (T19: turning back and forth
   *  does not read it again). It lives from hold() to the commit() that follows in the same frame. */
  private rev: Candidate | null = null;
  private readonly staleAt: number[] = [];
  /** Rule 8: the nearest keyframe of the previous frame with a prediction (-1 for none), and how many keyframes existed then. */
  private prevNearest = -1;
  private prevCount = 0;

  private queue: number[] = [];       // keyframe ids awaiting a repaint after scheduleRerender()
  private renderYawDeg = 0;           // 0 while scanning (scan frame); the world yaw after renderAll
  private readonly sliceMs: number[] = [];
  private sliceNext = 0;
  private sliceP50 = 0;

  // Stage 2 state (unused when sensorOnly):
  private readonly links: Link[] = [];
  /** Per keyframe id: the yaw of C in degrees (heading of the pose minus heading of the prediction), unwrapped along the ids. */
  private readonly cYaw: number[] = [];
  /** Per 0.5-degree coverage cell: a keyframe placed there was blurred or refused its match, so rule 5 may revisit it once. */
  private readonly revisitCells = new Uint8Array(720);
  /** The newest template (gradients, Jacobian, Hessian of a keyframe's L1 and L2) and what it was built for: only the live
   *  one is cached, an older keyframe's is rebuilt from its pyramid (a revisit). */
  private tplCache: { id: number; f: number; tpl: Template } | null = null;
  private mismatches = 0;
  /** The predictor's unwrapped heading over frames with a prediction, active or not, and the recent history for the chord. */
  private gHeading: number | null = null;
  private gUnwrapped = 0;
  private readonly gHist: { t: number; u: number }[] = [];
  private frameOmega: number | null = null;
  private frameOmegaGyro = false;
  private lastRate: number | null = null;
  private riseT = -Infinity;          // the last time the rate rose through ONSET_RATE_DEG_S

  constructor(o: TrackerOptions) {
    this.pano = o.pano;
    this.focal = o.focal;
    this.latency = o.latency;
    this.frameW = o.frameW;
    this.frameH = o.frameH;
    this.sensorOnly = o.sensorOnly ?? false;
    this.maxKeyframes = o.maxKeyframes ?? MAX_KEYFRAMES;
    this.refreshOn = o.refreshLock ?? true;
  }

  setActive(active: boolean): void { this.active = active; }
  setRateMax(degS: number): void { this.rateMax = degS; }

  get keyframes(): readonly Keyframe[] { return this.kfs; }
  get edges(): readonly Edge[] { return this.edgeList; }
  get loop(): LoopState { return this.loopState; }
  /** Whether a lock refresh is in flight: the chain, focal and raster are then exactly what the commits made them (the refresh writes only when it settles). */
  get refreshing(): boolean { return this.refresh !== null; }
  /** Every lock refresh the ring has made or dropped, in order (the scorer reads the first and last focal; the report may carry the count). */
  get lockRefreshes(): readonly LockRefreshRecord[] { return this.refreshLog; }
  /** The focal before and after the image closure, and the gyro scale it reported (the report's `closurePct`, `gyroScale`). */
  get closureFocal(): { fLock: number; fClosed: number; gyroScale: number } | null { return this.closure; }
  get log(): readonly CaptureRecord[] { return this.records; }
  /** Consecutive textured mismatches: a frame with texture whose match was refused by the acceptance tests or the gate
   *  (2.6). Any other commit resets it. Always 0 in sensor-only mode. */
  get mismatchRun(): number { return this.mismatches; }
  get staleInLastSecond(): number { return this.staleAt.length; }
  get pendingSlices(): number { return this.queue.length; }
  get sliceMsP50(): number { return this.sliceP50; }

  /** Painted cells times the cell width: 720 cells of 0.5 degree, so the count / 2. */
  get coveredDeg(): number {
    const cov = this.pano.coverage;
    let n = 0;
    for (let i = 0; i < cov.length; i++) if (cov[i] !== 0) n++;
    return n * 360 / cov.length;
  }

  /** The largest unpainted run of coverage cells, 2 degrees or more, inside the swept range: between the lowest and
   *  the highest unwrapped keyframe heading, or the whole ring once the active live axis has turned through 360
   *  degrees. Unpainted cells beyond the keyframes are the part not yet turned to, not a gap. The full turn needs its
   *  own test because the seam between the newest keyframe and keyframe 0 is behind the user by then while no
   *  keyframe lies beyond it: the frames past the seam are within S of keyframe 0. Null while a re-render is
   *  pending, because the raster is then partly cleared on purpose and a gap cue would send the user back for
   *  nothing. */
  get gapDeg(): number | null {
    const n = this.kfs.length;
    if (n === 0 || this.queue.length > 0) return null;
    const cov = this.pano.coverage, cells = cov.length, cellDeg = 360 / cells;
    let lo = 0, hi = 0;
    for (let k = 1; k < n; k++) {
      const u = this.unwrappedAt[k] - this.unwrappedAt[0];
      if (u < lo) lo = u;
      if (u > hi) hi = u;
    }
    const base = headingDeg(this.kfs[0].pose) + this.renderYawDeg;
    let first: number, count: number;
    if (this.visitedHi - this.visitedLo >= 360) {
      // The whole ring: start just after a painted cell so a run across column 0 is counted once.
      let painted = -1;
      for (let i = 0; i < cells; i++) if (cov[i] !== 0) { painted = i; break; }
      if (painted < 0) return 360;
      first = painted + 1; count = cells;
    } else {
      // Cells whose centre (i + 0.5) cellDeg lies in [base + lo, base + hi].
      first = Math.ceil((base + lo) / cellDeg - 0.5);
      count = Math.floor((base + hi) / cellDeg - 0.5) - first + 1;
    }
    const deg = this.unpaintedRunDeg(first, count);
    return deg >= GAP_MIN_DEG ? deg : null;
  }

  /** The keyframe rule of 4.3, from sensors only. Order: inactive (rule 1), stale pose (rule 1), the cap (rule 7),
   *  the first keyframe (rule 0), the bracketed gap (rule 8), then the step and its window (rules 2-4, with rule 6 for
   *  a frame past the window). */
  onFrame(t: number, pred: Prediction | null, rateDegS: number | null, rateSource: 'gyro' | 'chord' | null = 'gyro'): FrameStep {
    this.frames++;
    this.lastT = t;
    this.ask = null;   // a read the scanner did not follow with hold() was a failed readback
    while (this.staleAt.length > 0 && this.staleAt[0] <= t - 1000) this.staleAt.shift();
    const live = this.livePose(pred);
    if (live) this.trackHeading(live);
    if (pred && !this.sensorOnly) this.trackPredictor(t, pred, rateDegS, rateSource);
    // The nearest keyframe and the axis distance d to it, on every frame with a prediction, active or not, because rule 8
    // compares it with the previous such frame's.
    let d = Infinity, nearest = -1;
    if (live) {
      for (const kf of this.kfs) {
        const s = axisSeparationDeg(kf.pose, live);
        if (s < d) { d = s; nearest = kf.id; }
      }
    }
    const crossed = live ? this.crossedFrom(nearest) : -1;

    const wasActive = this.wasActive;
    this.wasActive = this.active;
    if (!this.active) {
      if (wasActive && this.beginT !== null) this.note(t, this.frames, 'inactive');
      return { read: false, commit: false, why: 'inactive' };
    }
    if (this.beginT === null) this.beginT = t;
    if (!pred || !live) {
      this.staleAt.push(t);
      this.note(t, this.frames, 'stale-pose');
      return { read: false, commit: false, why: 'stale-pose' };
    }
    // S32: a first keyframe taken from an absolute-only sample, with a relative sample following within 1 s of Begin, is
    // dropped and taken again from the relative one: the compass wanders by degrees while the phone stands still, and
    // the scan frame's yaw zero would carry that wander. Rule 0 below then runs for this frame.
    if (!this.sensorOnly && this.kfs.length === 1 && this.links[0].mode === 'absolute-only' && pred.mode === 'relative'
      && t - this.beginT <= REANCHOR_WITHIN_MS) this.dropFirstKeyframe();
    if (this.kfs.length > 0) {
      const u = this.unwrapped - this.unwrappedAt[0];
      if (u < this.visitedLo) this.visitedLo = u;
      if (u > this.visitedHi) this.visitedHi = u;
    }
    if (this.kfs.length >= this.maxKeyframes) {
      if (!this.capNoted) { this.capNoted = true; this.note(t, this.frames, 'cap'); }
      return { read: false, commit: false, why: 'cap' };
    }

    // An unknown rate is never steady enough for an early commit and never preferred to a known one.
    const rate = rateDegS ?? Infinity;
    const steady = rate <= STEADY_FRAC * this.rateMax;
    if (this.kfs.length === 0) {
      // Rule 0: a steady frame, or any frame once 300 ms have passed since the first active one.
      if (steady || t - this.beginT >= FIRST_KF_MAX_WAIT_MS) return this.read(true, 'first', null, -1);
      return { read: false, commit: false, why: 'waiting-sharper' };
    }
    const held = this.cand;
    // Rule 4: a held candidate commits as soon as it is steady, which after hold() only a raised rateMax can make it.
    if (held && held.rate <= STEADY_FRAC * this.rateMax) return { read: false, commit: true, why: 'step' };

    // Rule 8, the bracketed gap: the axis has crossed the midpoint between two keyframes with an unpainted run of at
    // least GAP_MIN_DEG between them, which the window cannot fill: between keyframes w degrees apart d peaks at w / 2,
    // so for w < 12 it never reaches S + 2, and for w < 8 the window never opens (the ring seam is one such region). The
    // held candidate commits, else this frame is read and committed; either way d < S does not stop it. Not while a
    // re-render is pending, because the raster is then cleared on purpose (as gapDeg).
    if (crossed >= 0 && this.queue.length === 0 && this.unpaintedBetween(crossed, nearest) >= GAP_MIN_DEG) {
      if (held) return { read: false, commit: true, why: 'step' };
      return this.read(true, 'step', d, nearest);
    }
    // Rule 2, with rule 5 (revisit) inside it: when d < S but the 6-degree slit under the frame is painted only sensor or
    // blurred, and the rate is at most 0.5 rateMax, the frame is read back and committed as a revisit, aligned against
    // the nearest keyframe (never in sensor-only mode, which has no alignment). The held candidate is kept, so turning
    // back and forth does not read it again.
    if (d < STEP_DEG) {
      if (!this.sensorOnly && rateDegS !== null && rate <= REVISIT_RATE_FRAC * this.rateMax && this.queue.length === 0
        && this.slitIsAmber(live)) return this.read(true, 'revisit', d, nearest);
      return { read: false, commit: false, why: 'covered' };
    }
    // Rule 4 at the far end of the window: the held candidate commits. Without one, a stall, a stale run or an
    // inactive stretch carried the axis past the window, and this frame is read and committed with trailing fill.
    if (d >= STEP_DEG + WINDOW_DEG) {
      if (held) return { read: false, commit: true, why: 'step' };
      return this.read(true, 'step', d, nearest);
    }
    // Rule 3, the window: the first frame is held; a later one replaces it only when clearly slower.
    if (!held || rate < REPLACE_FRAC * held.rate) return this.read(steady, 'step', d, nearest);
    return { read: false, commit: false, why: 'waiting-sharper' };
  }

  /** Keep this candidate's pixels: the kept strip and the sky luma. Call only after an onFrame that asked to read. */
  hold(f: AnalysisFrame, pred: Prediction, rateDegS: number, up: V3): void {
    const ask = this.ask;
    if (!ask) throw new Error('Tracker.hold: the last onFrame did not ask for a read');
    this.ask = null;
    if (f.w !== this.frameW || f.h !== this.frameH) {
      throw new RangeError(`Tracker.hold: frame ${f.w} x ${f.h}, analysis frame ${this.frameW} x ${this.frameH}`);
    }
    // The kept strip: the columns within +-10 degrees of the centre at L0, 2 f tan 10 wide, as RGB (4.11). A slice paints
    // only what its strip holds, so a trailing-fill commit, which paints its trailing side out to 3 + trailingDeg (up to
    // 13 degrees), keeps that side of the strip out as far (ruling S12); a fill of 7 or less needs nothing beyond 10.
    const fill = this.fillFor(ask.d, ask.nearest, pred.q);
    const k0 = intrinsicsAt(0, this.frameW, this.frameH, this.focal.fBest);
    const plainW = Math.min(this.frameW, Math.ceil(2 * k0.f * Math.tan(STRIP_HALF_DEG * DEG)));
    let x0 = Math.max(0, Math.min(this.frameW - plainW, Math.round(k0.cx - plainW / 2))), x1 = x0 + plainW;
    const reach = FEATHER_EDGE_DEG + fill.deg;
    if (reach > STRIP_HALF_DEG) {
      const ext = k0.f * Math.tan(reach * DEG);
      if (fill.side < 0) x0 = Math.max(0, Math.min(x0, Math.floor(k0.cx - ext)));
      else x1 = Math.min(this.frameW, Math.max(x1, Math.ceil(k0.cx + ext)));
    }
    const stripX0 = x0, stripW = x1 - x0, stripH = this.frameH;
    const strip = new Uint8Array(stripW * stripH * 3);
    for (let y = 0; y < stripH; y++) {
      let src = (y * this.frameW + stripX0) * 4, dst = y * stripW * 3;
      for (let x = 0; x < stripW; x++, src += 4, dst += 3) {
        strip[dst] = f.rgba[src]; strip[dst + 1] = f.rgba[src + 1]; strip[dst + 2] = f.rgba[src + 2];
      }
    }
    const c: Candidate = {
      frameId: f.frameId, t: f.t, pred: pred.q, rate: rateDegS, up, extrapolatedMs: pred.extrapolatedMs,
      strip, stripX0, stripW, stripH, skyLuma: skyLumaOf(f.rgba, f.w, f.h),
      d: ask.d, nearest: ask.nearest, unwrapped: ask.unwrapped, fill,
      // Stage 2: the pyramid of the frame (L0 luma is dropped here), and what the fusion needs to know about the prediction.
      pyr: this.sensorOnly ? null : buildPyramid(f.rgba, f.w, f.h).pyr,
      mode: pred.mode, tauMs: this.latency.tauMs, revisit: ask.revisit, gUnwrapped: ask.gUnwrapped, omega: ask.omega,
      omegaGyro: ask.omegaGyro,
    };
    if (ask.revisit) this.rev = c; else this.cand = c;
    if (!ask.commit) {
      const r: CaptureRecord = { at: this.lastT, frameId: f.frameId, outcome: 'waiting-sharper', rateDegS, extrapolatedMs: pred.extrapolatedMs };
      if (ask.d !== null) r.stepDeg = ask.d;
      this.records.push(r);
    }
  }

  /** The step's readback returned null (3.5 step 5): log 'read-failed' for this frame, with the onFrame count as its
   *  frame id, and drop the step. The scanner then calls neither hold() nor commit() for it. An earlier held candidate
   *  stays held; with none, nothing is held and the next frame in the window reads again (ruling S28). */
  noteReadFailed(t: number): void {
    this.ask = null;
    this.note(t, this.frames, 'read-failed');
  }

  /** Commit the held candidate (a revisit's, when this frame was one). Sensor-only: place it by the predictor
   *  (P = C . G with C the identity) and paint it. Otherwise align it against its reference keyframe, fuse the two poses,
   *  grade the match, chain the gains and the edge, and feed the focal and latency estimators (T27). */
  commit(): Keyframe {
    const rev = this.rev, c = rev ?? this.cand;
    if (!c) throw new Error('Tracker.commit: no candidate is held');
    if (rev) this.rev = null; else this.cand = null;
    this.ask = null;
    const id = this.kfs.length;
    const cls: KeyClass = c.rate > this.rateMax ? 'blurred' : 'sensor';
    const kf: Keyframe = {
      id, frameId: c.frameId, t: c.t, pred: c.pred, pose: c.pred, cls, rate: c.rate, up: c.up, sigmaDeg: 0,
      gainRGB: [1, 1, 1], strip: c.strip, stripX0: c.stripX0, stripW: c.stripW, stripH: c.stripH, pyr: c.pyr,
      skyLuma: c.skyLuma,
    };
    // Rule 6: the trailing fill decided at hold() (see fillFor).
    this.kfs.push(kf);
    this.trailing.push(c.fill);
    this.unwrappedAt.push(c.unwrapped);
    this.loopState.unwrappedDeg = c.unwrapped - this.unwrappedAt[0];
    if (!this.sensorOnly) return this.commitAligned(kf, c);
    kf.sigmaDeg = this.sigmaFor(kf);
    this.paintKeyframe(kf);

    let detail: FrameDetail = cls;
    if (id === 0) detail = 'first';
    else if (c.d !== null && c.d - STEP_DEG > TRAILING_MAX_DEG) detail = 'gap';   // beyond the fill: the gap stays grey
    const r: CaptureRecord = { at: this.lastT, frameId: c.frameId, outcome: 'accepted', detail, kf: id, rateDegS: c.rate, extrapolatedMs: c.extrapolatedMs };
    if (c.d !== null) r.stepDeg = c.d;
    this.records.push(r);
    return kf;
  }

  /** Repaint up to maxSlices keyframes of a pending re-render; returns how many are still pending. With none pending, a closure solve in
   *  flight takes its tick (at most SOLVE_CALLS_PER_TICK aligner calls); settling it queues the whole ring for a repaint. */
  pump(maxSlices: number): number {
    for (let i = 0; i < maxSlices && this.queue.length > 0; i++) {
      const id = this.queue.shift() as number;
      this.paintKeyframe(this.kfs[id]);
    }
    if (this.queue.length === 0) this.solveTick();
    return this.queue.length;
  }

  livePose(pred: Prediction | null): Quat | null {
    if (!pred) return null;
    const newest = this.kfs[this.kfs.length - 1];
    if (!newest) return pred.q;
    // C_k = P_k . G_k^-1 (4.5): the identity in v0, where every keyframe is placed by its prediction.
    return qmul(qmul(newest.pose, qinv(newest.pred)), pred.q);
  }

  /** The yaw of C at t, degrees, linear between the keyframes' corrections (4.12: NorthAnchor subtracts it from the compass
   *  offset). A keyframe's correction is the heading of its pose minus the heading of its prediction; before the first it is
   *  that keyframe's, after the newest it is held. Sensor-only never corrects, so 0. */
  correctionYawAt(t: number): number {
    const n = this.kfs.length;
    if (this.sensorOnly || n === 0 || !finite(t)) return 0;
    // Keyframes are in commit order, which is not time order once a revisit has been committed ahead of a held candidate.
    let before = -1, after = -1;
    for (let i = 0; i < n; i++) {
      const ti = this.kfs[i].t;
      if (ti <= t && (before < 0 || ti >= this.kfs[before].t)) before = i;
      if (ti >= t && (after < 0 || ti <= this.kfs[after].t)) after = i;
    }
    if (before < 0) return this.cYaw[after];
    if (after < 0 || before === after) return this.cYaw[before];
    const t0 = this.kfs[before].t, t1 = this.kfs[after].t;
    return t1 > t0 ? this.cYaw[before] + (this.cYaw[after] - this.cYaw[before]) * (t - t0) / (t1 - t0) : this.cYaw[before];
  }

  /** Finish: clear the raster and repaint every keyframe with worldYaw(worldYawDeg) composed, which ADDS the yaw to
   *  every azimuth. A pending re-render is dropped, because this repaints everything. The chained gains are first
   *  normalised so that the median keyframe gain is 1 per channel (4.10); sensor-only gains are all 1 already. */
  renderAll(worldYawDeg: number): void {
    this.queue = [];
    this.renderYawDeg = worldYawDeg;
    if (!this.sensorOnly) this.normaliseGains();
    this.pano.clear();
    for (const kf of this.kfs) this.paintKeyframe(kf);
  }

  /** Clear the raster and queue every keyframe for a repaint through pump(): T27 calls this after the focal lock,
   *  T28 after a closure, once the sigmas are recomputed. A keyframe committed meanwhile paints at once and is not
   *  queued. Calling it again restarts the queue. */
  protected scheduleRerender(): void {
    this.pano.clear();
    this.queue = this.kfs.map(kf => kf.id);
  }

  // ---- Internals ----------------------------------------------------------

  private read(commit: boolean, why: 'first' | 'step' | 'revisit', d: number | null, nearest: number): FrameStep {
    this.ask = {
      commit, d, nearest, unwrapped: this.unwrapped, revisit: why === 'revisit', gUnwrapped: this.gUnwrapped, omega: this.frameOmega,
      omegaGyro: this.frameOmegaGyro,
    };
    return { read: true, commit, why };
  }

  /** Rule 6: a frame read at d >= S + 2 came from no window, so it paints its trailing side to meet the slice of the
   *  keyframe d was measured to, min((d - S) / cos(pitch), 10) degrees. The side is where that keyframe's axis falls in
   *  the image of `q`, the pose the frame is placed at (its prediction in v0). The painted limit is a tangent angle in
   *  the image and a degree of it spans only cos(pitch) degrees of azimuth off the level, so at ring pitch 23 the plain
   *  d - S left alpha-0 columns between the slices; the extension is widened by 1 / cos of the optical axis's altitude
   *  (ruling S34), and the strip is cut out as far (hold). The raster clamps a slice's fill at TRAILING_MAX_DEG. */
  private fillFor(d: number | null, nearest: number, q: Quat): Fill {
    if (d === null || d < STEP_DEG + WINDOW_DEG) return { deg: 0, side: 0 };
    const prev = qrotate(qinv(q), qrotate(this.kfs[nearest].pose, FORWARD));
    const cosPitch = Math.max(MIN_COS_PITCH, Math.cos(elevationDeg(q) * DEG));
    return { deg: Math.min((d - STEP_DEG) / cosPitch, TRAILING_MAX_DEG), side: prev[0] < 0 ? -1 : 1 };
  }

  /** Rule 8's trigger, called once per frame with a prediction: the previous such frame's nearest keyframe P when this
   *  frame's nearest differs from it and both existed at that frame, so the axis has crossed the midpoint between them;
   *  else -1. A keyframe committed since that frame has an id at or past its count, so a new commit does not count. */
  private crossedFrom(nearest: number): number {
    const p = this.prevNearest, existed = this.prevCount;
    this.prevNearest = nearest;
    this.prevCount = this.kfs.length;
    return p >= 0 && nearest >= 0 && nearest !== p && nearest < existed ? p : -1;
  }

  /** The largest unpainted run, degrees, of the coverage cells whose centres lie on the shorter arc between the headings
   *  of keyframes a and b. */
  private unpaintedBetween(a: number, b: number): number {
    const cellDeg = 360 / this.pano.coverage.length;
    const ha = headingDeg(this.kfs[a].pose), hb = ha + wrap180(headingDeg(this.kfs[b].pose) - ha);
    const lo = Math.min(ha, hb) + this.renderYawDeg, hi = Math.max(ha, hb) + this.renderYawDeg;
    const first = Math.ceil(lo / cellDeg - 0.5);
    return this.unpaintedRunDeg(first, Math.floor(hi / cellDeg - 0.5) - first + 1);
  }

  /** The largest run of unpainted coverage cells among `count` cells from `first` (wrapping), degrees. */
  private unpaintedRunDeg(first: number, count: number): number {
    const cov = this.pano.coverage, cells = cov.length;
    let run = 0, best = 0;
    for (let j = 0; j < count; j++) {
      if (cov[(((first + j) % cells) + cells) % cells] === 0) { run++; if (run > best) best = run; } else run = 0;
    }
    return best * 360 / cells;
  }

  /** Unwrapped heading of the live pose, accumulated over every frame with a prediction, active or not, so a turn
   *  made while paused is counted. Each frame-to-frame change is wrapped to [-180, 180). */
  private trackHeading(live: Quat): void {
    const h = headingDeg(live);
    if (this.heading !== null) this.unwrapped += wrap180(h - this.heading);
    this.heading = h;
  }

  // ---- Stage 2: alignment, fusion and the focal lock (T27) -------------------------

  /** Per frame with a prediction: the predictor's unwrapped heading, the signed heading rate at this frame, and the onset
   *  of the motion. The rate's magnitude is the mapped gyro's (`rateDegS`: PoseTrack reads it only once the axis mapping
   *  is confirmed, else from its own orientation chord; S33, S41), and its sign is the heading chord's, taken over more
   *  than CHORD_MIN_MS and at most CHORD_MAX_MS of the predictor, never over two consecutive frames (S10, S31). With no
   *  gyro rate the chord's own rate stands in, and with no chord the rate is unknown unless the phone is still. `omegaGyro`
   *  records whether the magnitude of omega is the gyro's, which only a rate that PoseTrack read from a motion sample can be
   *  (S46): the latency estimator takes pairs from those alone. */
  private trackPredictor(t: number, pred: Prediction, rateDegS: number | null, rateSource: 'gyro' | 'chord' | null): void {
    const h = headingDeg(pred.q);
    if (this.gHeading !== null) this.gUnwrapped += wrap180(h - this.gHeading);
    this.gHeading = h;
    const hist = this.gHist;
    hist.push({ t: pred.t, u: this.gUnwrapped });
    while (hist.length > 2 && hist[0].t < pred.t - HEADING_KEEP_MS) hist.shift();
    let j = hist.length - 2;
    while (j >= 0 && pred.t - hist[j].t <= CHORD_MIN_MS) j--;
    const chord = j >= 0 && pred.t - hist[j].t <= CHORD_MAX_MS ? (this.gUnwrapped - hist[j].u) / ((pred.t - hist[j].t) / 1000) : null;
    const rate = finite(rateDegS) ? rateDegS : null;
    const fromGyro = rateSource === 'gyro';
    let omega: number | null, gyro = false;
    if (rate === null) omega = chord;
    // A gyro quieter than the predictor's own turn is a unit not yet confirmed (rad/s read as deg/s) or a dead sensor: the
    // chord is the rate (S33).
    else if (chord !== null && Math.abs(chord) > QUIET_GYRO_FACTOR * rate + QUIET_GYRO_DEG_S) omega = chord;
    else if (rate < STILL_RATE_DEG_S) { omega = 0; gyro = fromGyro; }
    else if (chord !== null && Math.abs(chord) >= HEADING_SHARE * rate) { omega = Math.sign(chord) * rate; gyro = fromGyro; }
    else omega = chord;
    this.frameOmega = omega;
    this.frameOmegaGyro = gyro;
    if (rate !== null) {
      if (this.lastRate !== null && this.lastRate < ONSET_RATE_DEG_S && rate >= ONSET_RATE_DEG_S) this.riseT = t;
      this.lastRate = rate;
    }
  }

  /** Rule 5's test: the 6-degree slit under the live heading holds a cell that a blurred or refused keyframe painted and
   *  that no revisit has tried (`revisitCells`), none of its painted cells is aligned, and it is not yet aligned over. */
  private slitIsAmber(live: Quat): boolean {
    const cov = this.pano.coverage, cells = cov.length, cellDeg = 360 / cells;
    const h = headingDeg(live) + this.renderYawDeg;
    const first = Math.ceil((h - SLIT_HALF_DEG) / cellDeg - 0.5), last = Math.floor((h + SLIT_HALF_DEG) / cellDeg - 0.5);
    let amber = false;
    for (let i = first; i <= last; i++) {
      const c = ((i % cells) + cells) % cells, v = cov[c];
      if (v === PixClass.Aligned) return false;
      if (v !== PixClass.None && this.revisitCells[c] !== 0) amber = true;
    }
    return amber;
  }

  /** Sets (on) or clears the revisit cells within the slit's half width of `headingDeg`. */
  private markRevisit(heading: number, on: boolean): void {
    const cells = this.revisitCells.length, cellDeg = 360 / cells;
    const first = Math.ceil((heading - SLIT_HALF_DEG) / cellDeg - 0.5), last = Math.floor((heading + SLIT_HALF_DEG) / cellDeg - 0.5);
    for (let i = first; i <= last; i++) this.revisitCells[((i % cells) + cells) % cells] = on ? 1 : 0;
  }

  /** S32: forget the first keyframe, its raster, its capture record and everything chained to it, and start again. The log
   *  holds one 'accepted' record for each keyframe, in order (the scanner pairs them by index), so the retaken keyframe 0
   *  must not be the second record to say 'first'. */
  private dropFirstKeyframe(): void {
    this.kfs.length = 0; this.trailing.length = 0; this.unwrappedAt.length = 0; this.links.length = 0; this.cYaw.length = 0;
    this.edgeList.length = 0;
    for (let i = this.records.length - 1; i >= 0; i--) if (this.records[i].kf !== undefined) this.records.splice(i, 1);
    this.tplCache = null; this.cand = null; this.rev = null; this.queue = [];
    this.visitedLo = 0; this.visitedHi = 0; this.prevNearest = -1; this.prevCount = 0;
    this.loopState.unwrappedDeg = 0;
    this.mismatches = 0;
    this.revisitCells.fill(0);
    this.pano.clear();
  }

  /** The template of a keyframe at the focal LK runs at: the live one is cached, an older one is rebuilt from its pyramid. */
  private templateFor(kf: Keyframe, k: { l1: Intrinsics; l2: Intrinsics }, f: number): Template {
    const cached = this.tplCache;
    if (cached && cached.id === kf.id && cached.f === f) return cached.tpl;
    const tpl = prepareTemplate(kf.pyr as Pyramid, k.l1, k.l2);
    this.tplCache = { id: kf.id, f, tpl };
    return tpl;
  }

  /** alignPair (4.6) of the candidate against its reference keyframe at the focal LK runs at (the prior until the lock).
   *  The prediction is qinv(C_ref . G_b) . P_a = qinv(G_b) . G_a, the gyro's own rotation between the two instants. */
  private alignAgainst(a: Keyframe, b: Keyframe, pyr: Pyramid): AlignResult {
    const f = this.focal.fMeasure, k = this.intrinsicsSet(f);
    return this.alignKeyframes(this.templateFor(a, k, f), a, b, pyr, k);
  }

  /** The intrinsics of the three pyramid levels at focal `f`. */
  private intrinsicsSet(f: number): { l0: Intrinsics; l1: Intrinsics; l2: Intrinsics } {
    return {
      l0: intrinsicsAt(0, this.frameW, this.frameH, f), l1: intrinsicsAt(1, this.frameW, this.frameH, f),
      l2: intrinsicsAt(2, this.frameW, this.frameH, f),
    };
  }

  /** The keyframe window of alignPair for the pair (template of `a`, `b`), predicted by the gyro's own rotation between them. */
  private alignKeyframes(tpl: Template, a: Keyframe, b: Keyframe, pyr: Pyramid, k: { l0: Intrinsics; l1: Intrinsics; l2: Intrinsics }): AlignResult {
    const rgbA: RgbStrip = { strip: a.strip, x0: a.stripX0, w: a.stripW, h: a.stripH };
    const rgbB: RgbStrip = { strip: b.strip, x0: b.stripX0, w: b.stripW, h: b.stripH };
    return alignPair(tpl, pyr, qmul(qinv(b.pred), a.pred), k, { window: 'keyframe', rgbA, rgbB });
  }

  /** An edge read again at focal `f` for the closure solve: the same pair as `alignAgainst` (reference `ref`, keyframe `kf`), the template built
   *  here and not through `templateFor`, so the live cache is left as the commits made it. Protected so that a test can perturb the read. */
  protected measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    const k = this.intrinsicsSet(f);
    return this.alignKeyframes(prepareTemplate(ref.pyr as Pyramid, k.l1, k.l2), ref, kf, kf.pyr as Pyramid, k);
  }

  /** The rotation of an edge re-solved at `fNorm` from its correspondences (Horn): a pixel displacement is what LK measured,
   *  and the focal turns it into an angle (4.8). */
  private resolveAt(e: Edge, fNorm: number): Quat {
    const k0 = intrinsicsAt(0, this.frameW, this.frameH, fNorm);
    const a: V3[] = [], b: V3[] = [];
    for (const c of e.corr) { a.push(unprojectPixel(k0, c.ua, c.va)); b.push(unprojectPixel(k0, c.ub, c.vb)); }
    return rotationFromRays(a, b);
  }

  /** The edge as it reads at focal `fTarget`: re-solved from its correspondences when it was read at `fMeas` (4.8), else the edge itself. */
  private edgeAt(e: Edge, fMeas: number, fTarget: number): Edge {
    return Math.abs(fTarget - fMeas) > 1e-9 * fMeas && e.corr.length >= HORN_MIN_CORR ? { ...e, qBA: this.resolveAt(e, fTarget) } : e;
  }

  /** Fuse keyframe `id` with its reference (4.7): the pose, class and weight it gets from the edge `e` (read at `fMeas`, re-solved at `fTarget`
   *  when they differ) and the poses of the keyframes before it, which `poseOf` gives. Writes nothing: `fuse` applies it to the chain, and the
   *  closure solve runs it on candidate edges and its own poses.
   *    P_g = C_ref . G_k            the gyro-predicted pose (C_ref = P_ref . G_ref^-1, the newest C on a chain step)
   *    P_img = P_ref . qinv(qBA)    the image pose, from the edge re-solved at fTarget (the Horn re-solve of 4.8)
   *    v = log(P_g^-1 . P_img)      the innovation, in the candidate's camera axes (x pitch, y yaw, z roll)
   *    W = Sigma_g / (Sigma_g + Sigma_img) per axis;  P_k = P_g . exp(W v);  then the tilt pull.
   *  Sigma_img is the edge's covariance in deg^2 plus the focal term diag((sdF dPsi_pitch)^2, (sdF dPsi_yaw)^2, 0) (S38).
   *  The class is blurred above rateMax; else aligned when the gate passes and W_yaw WITHOUT the focal term is at least
   *  0.5, so a good match is aligned whatever the focal state; else sensor. A match beyond the gate is refused and the
   *  gyro places the keyframe (`fused.accepted` false, `wYaw` null). */
  private fuseCore(id: number, e: Edge | null, fMeas: number, fTarget: number, sdPct: number, poseOf: (i: number) => Quat):
    { pose: Quat; cls: KeyClass; wYaw: number | null; fused: Fused } {
    const kf = this.kfs[id], L = this.links[id];
    const none: Fused = { accepted: false, innovationDeg: null, wYaw: null, imgMinusGyroDeg: null };
    const gyroCls: KeyClass = L.fast ? 'blurred' : 'sensor';
    if (L.ref < 0) return { pose: kf.pred, cls: gyroCls, wYaw: null, fused: none };
    const from = !e && L.wrapped ? id - 1 : L.ref;   // S43
    const pGyro = qmul(qmul(poseOf(from), qinv(this.kfs[from].pred)), kf.pred);
    if (!e) return { pose: pullTilt(pGyro, kf.pred, 1 - TILT_PULL), cls: gyroCls, wYaw: null, fused: none };

    const f = this.focal;
    const qBA = Math.abs(fTarget - fMeas) > 1e-9 * fMeas && e.corr.length >= HORN_MIN_CORR ? this.resolveAt(e, fTarget) : e.qBA;
    const pImg = qmul(poseOf(L.ref), qinv(qBA));
    const v = logSO3(qmul(qinv(pGyro), pImg));
    const innovationDeg = Math.hypot(v[0], v[1], v[2]) / DEG;
    const imgMinusGyroDeg = wrap180(headingDeg(pImg) - headingDeg(pGyro));

    const sg2 = predictorVarianceDeg2(L.mode, Math.abs(L.dPsiDeg), L.dtS, L.dOmega ?? UNKNOWN_DOMEGA_DEG_S, this.latency.sigmaMs);
    const cov = e.covRad2, sdF = sdPct / 100;
    const cx = cov[0] * RAD_TO_DEG2, cy = cov[4] * RAD_TO_DEG2, cz = cov[8] * RAD_TO_DEG2;
    const ix = cx + (sdF * L.dPitchDeg) ** 2, iy = cy + (sdF * L.dPsiDeg) ** 2, iz = cz;
    const weight = (img: number) => { const w = sg2 / (sg2 + img); return Number.isFinite(w) ? w : 0; };
    const wYaw = weight(iy), wYawNoFocal = weight(cy);
    const gate = innovationGateDeg({ locked: f.state !== 'prior', ratios: f.ratios, dPsiGyroDeg: L.dPsiDeg, sigmaGDeg: Math.sqrt(sg2) });
    const accepted = Number.isFinite(innovationDeg) && innovationDeg <= gate;
    let pose = pGyro, cls: KeyClass = gyroCls;
    if (accepted) {
      pose = qmul(pGyro, expSO3([weight(ix) * v[0], wYaw * v[1], weight(iz) * v[2]]));
      if (!L.fast && wYawNoFocal >= ALIGNED_W_YAW) cls = 'aligned';
    }
    return { pose: pullTilt(pose, kf.pred, 1 - TILT_PULL), cls, wYaw: accepted ? wYaw : null, fused: { accepted, innovationDeg, wYaw, imgMinusGyroDeg } };
  }

  /** Fuse keyframe `id` with its reference (4.7) and set its pose and class. Everything is read from the link, so the lock
   *  can run it again for the whole chain. The edge is re-solved at f_best once the focal is locked or has 3 ratios. */
  private fuse(id: number): Fused {
    const kf = this.kfs[id], L = this.links[id], f = this.focal;
    const fTarget = f.state !== 'prior' || f.ratios >= 3 ? f.fBest : L.fMeas;
    const r = this.fuseCore(id, L.edge, L.fMeas, fTarget, f.sdPct, i => this.kfs[i].pose);
    kf.pose = r.pose; kf.cls = r.cls; L.wYaw = r.wYaw;
    return r.fused;
  }

  /** Stage 2 of commit(): the keyframe is pushed; align it, fuse it, chain the gain and the edge, feed the estimators, run
   *  the focal ratio and the lock, paint, and log. */
  private commitAligned(kf: Keyframe, c: Candidate): Keyframe {
    const id = kf.id, fast = c.rate > this.rateMax;
    // 4.6: the pair is (template = the previous keyframe, candidate). A revisit aligns against the nearest keyframe in the
    // corrected frame (rule 5): it is somewhere the map already is, perhaps long ago. So does a commit the previous keyframe is
    // too far from to overlap. Time order beats nearness otherwise: at the ring seam the nearest keyframe in the corrected
    // frame can be keyframe 0, 350 degrees of chain away, while the step before is 5 degrees of gyro away (and the gyro's own
    // frame has lapped even earlier, so its nearest is keyframe 0 as well).
    const ref = id === 0 ? -1
      : c.revisit || axisSeparationDeg(this.kfs[id - 1].pred, c.pred) > CHAIN_REF_MAX_DEG ? c.nearest : id - 1;
    const a = ref >= 0 ? this.kfs[ref] : null, la = ref >= 0 ? this.links[ref] : null;
    const link: Link = {
      ref, revisit: c.revisit, edge: null, fMeas: this.focal.fMeasure, mode: c.mode,
      dPsiDeg: a ? wrap180(headingDeg(c.pred) - headingDeg(a.pred)) : 0,
      dPitchDeg: a ? elevationDeg(c.pred) - elevationDeg(a.pred) : 0,
      dtS: a ? Math.abs(c.t - a.t) / 1000 : 0,
      dOmega: la && la.omega !== null && c.omega !== null ? c.omega - la.omega : null,
      omega: c.omega, omegaGyro: c.omegaGyro, gUnwrapped: c.gUnwrapped, tauMs: c.tauMs, wrapped: id > 1 && Math.abs(this.loopState.unwrappedDeg) >= 360,
      fast, steps: la ? la.steps + 1 : 0, mismatch: false, wYaw: null,
    };
    this.links.push(link);

    let res: AlignResult | null = null;
    if (a) {
      res = this.alignAgainst(a, kf, c.pyr as Pyramid);
      if (res.ok) {
        link.edge = {
          a: ref, b: id, kind: c.revisit ? 'revisit' : 'chain', qBA: res.qBA, covRad2: res.covRad2, corr: res.corr, zncc: res.zncc,
          meanA: res.meanA, meanB: res.meanB, n: res.n,
        };
      }
    }
    const fused = this.fuse(id);
    if (link.edge && !fused.accepted) link.edge = null;   // beyond the gate: the match is refused and the gyro placed it
    link.mismatch = res !== null && (res.ok ? !fused.accepted : res.textured);
    this.mismatches = link.mismatch ? this.mismatches + 1 : 0;

    if (a) kf.gainRGB = link.edge ? chainGain(a.gainRGB, link.edge) : [a.gainRGB[0], a.gainRGB[1], a.gainRGB[2]];
    if (link.edge) {
      this.edgeList.push(link.edge);
      if (!c.revisit && ref === id - 1 && kf.cls === 'aligned' && fused.imgMinusGyroDeg !== null) this.feedLatency(id, fused.imgMinusGyroDeg);
    }
    kf.sigmaDeg = this.sigmaFor(kf);
    this.refreshCYaw(id);
    if (c.revisit) this.markRevisit(headingDeg(kf.pose), false);
    else if (kf.cls === 'blurred' || (kf.cls === 'sensor' && link.mismatch)) this.markRevisit(headingDeg(kf.pose), true);

    const locked = link.edge !== null && !c.revisit && this.tryRatio(id);
    if (locked) this.onLock(); else this.paintKeyframe(kf);
    const closure = id > 0 && !locked ? this.tryClose(kf, c.revisit) : null;
    if (id > 0 && !locked && !closure && !c.revisit) this.maybeStartRefresh();

    let detail: FrameDetail;
    if (id === 0) detail = 'first';
    else if (closure) detail = closure;
    else if (c.d !== null && c.d - STEP_DEG > TRAILING_MAX_DEG) detail = 'gap';   // beyond the fill: the gap stays grey
    else if (locked) detail = 'focal-lock';
    else if (kf.cls === 'aligned') detail = 'aligned';
    else if (kf.cls === 'blurred') detail = 'blurred';
    else detail = link.mismatch ? 'mismatch' : res !== null && !res.ok && !res.textured ? 'no-texture' : 'sensor';
    const r: CaptureRecord = {
      at: this.lastT, frameId: c.frameId, outcome: c.revisit ? 'revisit' : 'accepted', detail, kf: id, rateDegS: c.rate,
      extrapolatedMs: c.extrapolatedMs,
    };
    if (c.d !== null) r.stepDeg = c.d;
    if (res) { r.psr = res.psr; r.zncc = res.zncc; }
    if (fused.innovationDeg !== null) r.innovationDeg = fused.innovationDeg;
    if (fused.wYaw !== null) r.wYaw = fused.wYaw;
    this.records.push(r);
    return kf;
  }

  /** latency.addPair for an aligned chain pair (a, b) (4.5): r is the image yaw minus the predictor yaw over the pair, both
   *  at the tau used for the frames, and dOmega is the SIGNED heading rate at b minus that at a. The model is
   *  r = a + (tauUsed - tau) dOmega / 1000 for one tauUsed; when tau was applied between the two frames the two differ and
   *  the single value that reproduces r is (tau_b omega_b - tau_a omega_a) / dOmega. */
  private feedLatency(id: number, rDeg: number): void {
    const b = this.links[id], a = this.links[b.ref];
    if (a.omega === null || b.omega === null) return;
    // S46 (issue 1030): a rate that came from the orientation chord shares its pump-age jitter with the residual r, and the
    // fit would read that as latency. Gyro rates only.
    if (!a.omegaGyro || !b.omegaGyro) return;
    // Issue 1056: a pair across a reversal (rates of opposite signs) is no lag measurement. A camera's stabiliser sits on its crop
    // margin on the side the turn is going, so the image's offset from the gyro changes sign with the turn: a jump of twice the
    // margin, which the pair's dOmega (30 to 40 deg/s at a reversal) turns into 100 ms or more of apparent latency, and which a
    // fit on dOmega cannot tell from lag.
    if (a.omega * b.omega < 0) return;
    const dOmega = b.omega - a.omega;
    if (!(Math.abs(dOmega) > 0)) return;
    const tauUsed = (b.tauMs * b.omega - a.tauMs * a.omega) / dOmega;
    this.latency.addPair(rDeg, dOmega, finite(tauUsed) ? tauUsed : b.tauMs);
  }

  /** The onset of the motion for the steady-pair rule: the first keyframe, or the last time the rate rose through 5 deg/s. */
  private onsetT(): number { return Math.max(this.kfs[0].t, this.riseT); }

  /** 4.8: every keyframe of the span (a..k) is an aligned chain step of the one before it, the heading rates differ by
   *  less than 2 deg/s over the span (strict), and the span starts 0.5 s or more after the onset. */
  private steadySpan(a: number, k: number): boolean {
    if (this.kfs[a].t - this.onsetT() < ONSET_SKIP_MS) return false;
    let lo = Infinity, hi = -Infinity;
    for (let i = a; i <= k; i++) {
      const L = this.links[i];
      if (this.kfs[i].cls !== 'aligned' || L.omega === null) return false;
      if (i > a && (L.revisit || !L.edge || L.ref !== i - 1)) return false;
      if (L.omega < lo) lo = L.omega;
      if (L.omega > hi) hi = L.omega;
    }
    return hi - lo < STEADY_SPAN_DEG_S;
  }

  /** The chain's composed image yaw over keyframes a..k, degrees, measured at the focal LK ran at (4.8): the edges'
   *  rotations composed, applied to the predictor's pose at a, and the change of heading that results. The gyro's yaw over
   *  the same span is the predictor's heading change, so the two share their base and only the rotation differs. */
  private chainYawDeg(a: number, k: number): number {
    let q: Quat = IDENTITY;
    for (let i = a + 1; i <= k; i++) q = qmul((this.links[i].edge as Edge).qBA, q);
    const base = this.kfs[a].pred;
    return wrap180(headingDeg(qmul(base, qinv(q))) - headingDeg(base));
  }

  /** One focal ratio per aligned chain commit, over k-3 or, when that span is not steady, k-2 (4.8). True when this ratio
   *  locks the focal. */
  private tryRatio(k: number): boolean {
    if (this.focal.state !== 'prior') return false;
    for (const j of [3, 2]) {
      const a = k - j;
      if (a < 0 || !this.steadySpan(a, k)) continue;
      return this.focal.addRatio(this.chainYawDeg(a, k), this.links[k].gUnwrapped - this.links[a].gUnwrapped) === 'locked-now';
    }
    return false;
  }

  /** The focal has locked (4.8): re-solve every edge from its correspondences at f_lock, re-fuse the chain in order with the
   *  locked sd (classes follow), recompute the sigmas and the corrections, and repaint every keyframe through pump(). */
  private onLock(): void {
    this.reintegrate();
    for (const kf of this.kfs) { kf.sigmaDeg = this.sigmaFor(kf, true); this.refreshCYaw(kf.id); }
    this.scheduleRerender();
  }

  /** Re-solve every edge from its correspondences at the focal the estimator now holds (`fBest`) and re-fuse the chain in order,
   *  so that poses, classes and weights follow it. A match the gate now refuses is dropped and the gyro places that keyframe. */
  private reintegrate(): void {
    const target = this.focal.fBest;
    for (const L of this.links) {
      if (L.edge && Math.abs(L.fMeas - target) > 1e-9 * target && L.edge.corr.length >= HORN_MIN_CORR) { L.edge.qBA = this.resolveAt(L.edge, target); L.fMeas = target; }
    }
    this.tplCache = null;
    for (let id = 1; id < this.kfs.length; id++) {
      const L = this.links[id], fused = this.fuse(id);
      if (L.edge && !fused.accepted) {
        const at = this.edgeList.indexOf(L.edge);
        if (at >= 0) this.edgeList.splice(at, 1);
        L.edge = null;
      }
    }
  }

  // ---- Stage 3: loop closure (T28) --------------------------------------------------

  /** Try the closure for the keyframe just committed (4.9). Null while it is not due, has no match yet (it is tried again on
   *  the next keyframe) or a solve is already in flight; 'closure-gyro' when this keyframe closed the loop by gyro. An accepted
   *  match does not close the loop here: it starts the closure solve (`startSolve`), which finishes from `pump`. Due from
   *  |unwrappedDeg| = 350 with a candidate among the first 4 keyframes; past CLOSURE_RETRY_MAX_DEG (360 + hFoV / 2) the ring closes
   *  by gyro whatever the candidates, on a revisit commit too (a ring whose seam is all amber revisits commits no other keyframe
   *  past the seam). A focal that is not locked cannot be closed (S19: before the lock Theta_img is 0 and every step is
   *  gyro-led), so such a ring closes by gyro as soon as it is due. A revisit commit never searches for a match: its place in the
   *  chain is its reference's, not the end of the ring. */
  private tryClose(kf: Keyframe, revisit: boolean): FrameDetail | null {
    const loop = this.loopState;
    if (loop.closed || this.solve) return null;
    const turned = Math.abs(loop.unwrappedDeg);
    if (!(turned >= CLOSURE_MIN_DEG)) return null;
    while (this.refresh) this.refreshStep();   // a refresh still running at the closure's turn finishes on the spot: the closure starts from its lock
    if (turned > CLOSURE_RETRY_MAX_DEG) return this.closeByGyro(loop.why ?? 'no-partner');
    if (revisit) return null;
    // The first keyframes the ring started on at its own rate: a keyframe taken at a standstill or while the turn was still building
    // is not a partner (see `atRingRate`), and the first four of the rest are the candidates loop.ts picks from.
    const candidates = closureCandidates(this.kfs.filter(k => k.id === kf.id || this.atRingRate(k.id)), kf, loop.unwrappedDeg);
    if (candidates.length === 0) { loop.why = 'no-partner'; return null; }
    if (this.focal.state !== 'locked') return this.closeByGyro('not-locked');
    for (const id of candidates) {
      const match = this.matchClosure(this.kfs[id], kf);
      if (match) return this.startSolve(this.kfs[id], kf, match);
    }
    return null;
  }

  /** A closure partner must have been taken at the ring's typical rate: what a frame shows lags the device by an amount that
   *  depends on the rate (the camera's latency, a stabiliser that holds the view behind the turn), so a keyframe taken at a
   *  standstill or while the turn was still building is offset from the steady ones, and a match between it and a steady one
   *  carries that offset as a rotation the ring does not have. The same reason as the steady-pair rule of 4.8, applied to the
   *  closure. The typical rate is the median |omega| of the chain keyframes.
   *
   *  #1415 measured what keyframe 0 would give as the partner (2026-12-07, tree 25fef93d, this rule bypassed): in the rig (priors 0.95
   *  to 1.10, 10 to 30 deg/s, no stabiliser) it was the partner on 11 of 12 rings (0.95 at 20 deg/s closes on neither), the closed focal
   *  within 0.011 points of the run on keyframe 1 and the worst keyframe yaw error at most 0.234 degrees. In the simulator the closed focal
   *  moved by +0.027 points on chartyard-pan1-41 (stabiliser, margin 1.8 degrees), -0.015 on its no-stabiliser control, +0.020 on the
   *  perfect-gyro variant and -0.016 on treeline-pan1-41, but the closure match's rotation error against the truth went from 0.11 to 1.83
   *  degrees with the stabiliser (0.76 to 1.82 on the variant) and from 0.05 to 0.12 and 0.04 to 0.10 without it: the standstill offset is
   *  in the match, not in the focal. So the rule stands: keyframe 0 is not a closure partner, not even as a last resort. No real
   *  recording was measured (#1415). */
  private atRingRate(id: number): boolean {
    const rates: number[] = [];
    for (const L of this.links) if (!L.revisit && L.omega !== null) rates.push(Math.abs(L.omega));
    if (rates.length === 0) return true;
    rates.sort((x, y) => x - y);
    const typical = rates[rates.length >> 1], own = this.links[id].omega;
    return own !== null && Math.abs(own) >= CLOSURE_RATE_FRAC * typical;
  }

  /** S42: a ring that turned CLOSURE_MIN_DEG or more and has no closure when Finish comes (keyframes can stop short of the
   *  retry limit, and the over-limit rule fires only on a commit) takes the gyro closure, so every finished ring is closed one
   *  way or the other. A solve in flight is completed first, on the spot: it ends adopted or dropped with a reason, never half done.
   *  A ring that turned less than that stays open and says so (`loop.why` 'ring-short'). */
  closeAtFinish(): void {
    const loop = this.loopState;
    if (loop.closed || this.kfs.length === 0) return;
    this.refresh = null;   // a refresh in flight worked on private copies: nothing of it was written, and Finish closes by gyro whatever it would have changed
    while (this.solve) this.solveStep();
    if (loop.closed) return;
    // The turn is the live axis's, not the newest keyframe's: past the seam the axis is within S of keyframes that exist, and no
    // keyframe is taken, so `loop.unwrappedDeg` (set at a commit) stops where the last one was.
    const turned = Math.max(Math.abs(loop.unwrappedDeg), Math.abs(this.unwrapped - this.unwrappedAt[0]));
    if (!(turned >= CLOSURE_MIN_DEG)) { loop.why = 'ring-short'; return; }
    this.closeByGyro(loop.why ?? 'no-partner');
  }

  /** No correction: the loop is closed, by gyro, the focal stays as it is (4.9 Fallback), and `why` says what stopped the image closure. */
  private closeByGyro(why: LoopWhy): FrameDetail {
    const loop = this.loopState;
    loop.closed = true; loop.method = 'gyro'; loop.why = why;
    return 'closure-gyro';
  }

  /** Remember why a closure match was refused and, when the read got as far as the zncc test (`reachedZncc`: a read refused for texture, a
   *  missing peak, overlap or divergence has no zncc worth keeping, over a small overlap it reads near 1), how well the best refused one read.
   *  The report carries both, so that a real recording can calibrate ACCEPT.closureZnccMin. */
  private noteRefusal(why: LoopWhy, zncc: number, reachedZncc: boolean): void {
    const loop = this.loopState;
    loop.why = why;
    if (reachedZncc && Number.isFinite(zncc) && !(typeof loop.matchZncc === 'number' && loop.matchZncc >= zncc)) loop.matchZncc = zncc;
  }

  /** The closure window of alignPair between the early keyframe `a` (the template) and the newest `b`, at the focal LK runs at,
   *  predicted by the poses as they stand. Null when either view repeats along the yaw direction inside the window, when
   *  alignPair refuses the match (its zncc floor included), or when its rotation against the gyro-predicted closure is beyond 3
   *  sigma of the gyro's uncertainty over the whole turn, scale error included (S36).
   *
   *  The 3-sigma gate alone cannot refuse a lock one texture period off: the gyro's scale error is 2 % of a 360-degree turn,
   *  which is 7.2 degrees at one sigma and 21.6 at three, wider than the closure window (reliable to 15 degrees, accepted to
   *  12), and the prior on the gyro scale favours the wrong tooth as often as the right one. What tells an ambiguous view is
   *  the view itself, so a pair whose frames repeat along yaw with a period inside the window is not tried (`repeatsAlongYaw`):
   *  the ring then closes by gyro at 381.5, which is safe, where a false closure would close the focal on a wrong turn. */
  private matchClosure(a: Keyframe, b: Keyframe): AlignResult | null {
    if (repeatsAlongYaw((a.pyr as Pyramid).l2) || repeatsAlongYaw((b.pyr as Pyramid).l2)) return null;
    return this.readClosure(a, b, this.focal.fMeasure, qmul(qinv(b.pose), a.pose));
  }

  /** One read of the closure window at focal `f` from `seed`, the b-from-a rotation the chain predicts: the match when it is accepted
   *  and inside the gyro's gate, else null with the reason noted. Protected so that a test can perturb the read. */
  protected readClosure(a: Keyframe, b: Keyframe, f: number, seed: Quat): AlignResult | null {
    const k = this.intrinsicsSet(f);
    const tpl = prepareTemplate(a.pyr as Pyramid, k.l1, k.l2);
    const rgbA: RgbStrip = { strip: a.strip, x0: a.stripX0, w: a.stripW, h: a.stripH };
    const rgbB: RgbStrip = { strip: b.strip, x0: b.stripX0, w: b.stripW, h: b.stripH };
    const res = alignPair(tpl, b.pyr as Pyramid, seed, k, { window: 'closure', rgbA, rgbB });
    if (!res.ok) { this.noteRefusal(res.reason === 'low-zncc' ? 'low-zncc' : 'no-match', res.zncc, res.reason === 'low-zncc' || res.reason === 'few-inliers'); return null; }
    const la = this.links[a.id], lb = this.links[b.id];
    const sigma = Math.sqrt(predictorVarianceDeg2(lb.mode, Math.abs(lb.gUnwrapped - la.gUnwrapped), Math.abs(b.t - a.t) / 1000, 0, this.latency.sigmaMs));
    if (angleBetweenDeg(res.qBA, qmul(qinv(b.pred), a.pred)) > CLOSURE_GATE_SIGMAS * sigma) { this.noteRefusal('no-match', res.zncc, true); return null; }
    return res;
  }

  // ---- The closure solve (WP 16.2) ----------------------------------------------------

  /** The yaw of the edge `qBA` into keyframe `id`, degrees: its rotation applied to the predictor's pose at the reference, and the
   *  change of heading that results (as chainYawDeg, for one step). */
  private stepYawOf(id: number, qBA: Quat): number {
    const base = this.kfs[this.links[id].ref].pred;
    return wrap180(headingDeg(qmul(base, qinv(qBA))) - headingDeg(base));
  }

  /** Everything a closure writes, for keyframes 0..last, as the closing commit left it (the poses, classes, gains, sigmas and yaws of C, each
   *  link's edge with its rotation and the focal it was read at and its weight, the edge list, the template cache, the estimator's values). */
  private takeSnapshot(last: number): ClosureSnapshot {
    const ks = this.kfs.slice(0, last + 1), ls = this.links.slice(0, last + 1);
    return {
      last, poses: ks.map(k => k.pose), cls: ks.map(k => k.cls), gains: ks.map(k => [k.gainRGB[0], k.gainRGB[1], k.gainRGB[2]] as [number, number, number]),
      sigma: ks.map(k => k.sigmaDeg), cYaw: this.cYaw.slice(0, last + 1),
      edges: ls.map(l => l.edge), qBA: ls.map(l => (l.edge ? l.edge.qBA : null)), fMeas: ls.map(l => l.fMeas), wYaw: ls.map(l => l.wYaw),
      edgeList: this.edgeList.slice(), tpl: this.tplCache, focal: (this.focal.snapshot as () => FocalSnapshot)(),
    };
  }

  /** Put keyframes 0..last, the edge list and the estimator back to a snapshot. An edge that `reintegrate` re-solved in place gets its rotation
   *  back, one it dropped gets back into the link and the list. The edges of keyframes committed since stay in the list, after the snapshot's. */
  private restoreSnapshot(snap: ClosureSnapshot): void {
    for (let id = 0; id <= snap.last; id++) {
      const kf = this.kfs[id], L = this.links[id];
      kf.pose = snap.poses[id]; kf.cls = snap.cls[id]; kf.gainRGB = [snap.gains[id][0], snap.gains[id][1], snap.gains[id][2]];
      kf.sigmaDeg = snap.sigma[id]; this.cYaw[id] = snap.cYaw[id];
      L.edge = snap.edges[id]; L.fMeas = snap.fMeas[id]; L.wYaw = snap.wYaw[id];
      if (L.edge) L.edge.qBA = snap.qBA[id] as Quat;
    }
    this.edgeList.length = 0;
    this.edgeList.push(...snap.edgeList);
    for (let id = snap.last + 1; id < this.kfs.length; id++) { const e = this.links[id].edge; if (e) this.edgeList.push(e); }
    (this.focal.restore as (s: FocalSnapshot) => void).call(this.focal, snap.focal);
    this.tplCache = this.kfs.length === snap.last + 1 ? snap.tpl : null;
  }

  /** Keyframes committed after `last` while a provisional closure was on the chain were read at its focal, placed on its poses and chained from its
   *  gains. Re-attach them to the chain `restoreSnapshot` brought back, by their own measured edges: the gains chained again from the references'
   *  and, with `fuse`, the poses fused again at the estimator's focal with the sigmas and yaws of C that follow. Without `fuse` (adoption) the
   *  poses are re-fused by the `reintegrate` that follows. */
  private reattachLater(last: number, fuse: boolean): void {
    for (let id = last + 1; id < this.kfs.length; id++) {
      const kf = this.kfs[id], L = this.links[id], ref = this.kfs[L.ref];
      if (fuse) {
        const fused = this.fuse(id);
        if (L.edge && !fused.accepted) {
          const at = this.edgeList.indexOf(L.edge);
          if (at >= 0) this.edgeList.splice(at, 1);
          L.edge = null;
        }
      }
      kf.gainRGB = L.edge ? chainGain(ref.gainRGB, L.edge) : [ref.gainRGB[0], ref.gainRGB[1], ref.gainRGB[2]];
      if (fuse) { kf.sigmaDeg = this.sigmaFor(kf); this.refreshCYaw(id); }
    }
  }

  /** Begin the closure solve for the match `res` of `a` (early) and `b` (the newest keyframe). Pass 1 is the chain as it stands, whose match is `res`,
   *  evaluated here with no aligner call. It either settles at once (a lock that is already good: the closure is applied at this commit), or its own
   *  result, the focal the 1 / f law gives, is applied as a PROVISIONAL closure at this commit so that the live overlay is corrected at the closing
   *  frame as it always was, and the later passes refine on private copies. 'closure' or 'closure-gyro' when this commit ended it. */
  private startSolve(a: Keyframe, b: Keyframe, res: AlignResult): FrameDetail | null {
    const s: ClosureSolve = {
      a, b, last: b.id, res, fLock: this.focal.fMeasure, f: this.focal.fMeasure, aPose0: a.pose, bPose0: b.pose,
      dir: this.loopState.unwrappedDeg < 0 ? -1 : 1, pass: 1, ids: [], cursor: 0, measured: new Map(), phase: 'measure',
      poses: [], edges: [], wYaw: [], prevF: 0, prevG: 0, calls: 0, snap: null,
      sdPct: this.focal.sdPct, stored: this.links.slice(0, b.id + 1).map(l => ({ edge: l.edge ? { ...l.edge } : null, fMeas: l.fMeas })),
    };
    this.solve = s;
    this.solveFuse(s);
    const ev = this.solveEvaluate(s);
    return ev === null ? this.dropSolve('not-a-ring') : this.advanceSolve(s, ev, true);
  }

  /** Sigmas are those of a closed ring (sg = 0.00139) once it is closed by image, and while a provisional closure stands. */
  private sigmaClosed(): boolean { return this.loopState.method === 'image' || (this.solve !== null && this.solve.snap !== null); }

  /** Whether a closure solve is in flight: the ring is then open (`loop.closed` false), the chain and the overlay carry the provisional closure, and
   *  `focal.state` reads 'closed' at the provisional focal until the solve settles or is dropped. */
  get closing(): boolean { return this.solve !== null; }

  /** Up to SOLVE_CALLS_PER_TICK aligner calls of the solve in flight, between repaint slices (see `pump`). */
  private solveTick(): void {
    const per = this.solve ? SOLVE_CALLS_PER_TICK : REFRESH_CALLS_PER_TICK;
    for (let calls = 0; (this.solve || this.refresh) && calls < per;) if (this.solve ? this.solveStep() : this.refreshStep()) calls++;
  }

  /** One unit of the solve: one aligner call (an edge re-measured, or the closure match read), or the instant step between calls (the chain
   *  fused on the pass's edges, the pass decided). True when it made an aligner call. */
  private solveStep(): boolean {
    const s = this.solve as ClosureSolve;
    if (s.phase === 'measure') {
      if (s.cursor < s.ids.length) {
        const id = s.ids[s.cursor++], L = this.links[id], old = s.stored[id].edge as Edge;
        const r = this.measureEdge(this.kfs[L.ref], this.kfs[id], s.f);
        s.calls++;
        if (r.ok) {
          s.measured.set(id, { a: L.ref, b: id, kind: old.kind, qBA: r.qBA, covRad2: r.covRad2, corr: r.corr, zncc: r.zncc, meanA: r.meanA, meanB: r.meanB, n: r.n });
        }
        return true;
      }
      this.solveFuse(s);
      s.phase = 'match';
      return false;
    }
    const r = this.readClosure(s.a, s.b, s.f, qmul(qinv(s.poses[s.last]), s.poses[s.a.id]));
    s.calls++;
    if (r === null) this.dropSolve(this.loopState.why ?? 'no-match');
    else { s.res = r; this.solveDecide(s); }
    return true;
  }

  // ---- The lock refresh (#1201 stage 2b, #1341) -------------------------------------------

  /** Start a lock refresh when the ring has turned through the next of REFRESH_AT_DEG (once per crossing: a lock that comes late is refreshed once, not
   *  once per threshold it is already past). Not while a solve or another refresh is in flight, before the focal locks, once the ring is closed, or on a
   *  focal that cannot be refocused. Pass 1 re-measures every edge at the lock (unlike the closure solve, whose pass 1 holds the chain as it stands to show
   *  a provisional closure): an edge read at another focal and re-solved from its correspondences carries that read's pinhole offset, which would make
   *  pass 1's residual and pass 2's two different models and send the secant step out of reach (measured at a focal prior 30 % long). */
  private maybeStartRefresh(): void {
    const loop = this.loopState, f = this.focal;
    if (!this.refreshOn || this.refresh || this.solve || loop.closed || f.state !== 'locked' || typeof f.refocus !== 'function') return;
    const turned = Math.abs(loop.unwrappedDeg);
    if (!(turned < REFRESH_UNTIL_DEG)) return;
    let due = 0;
    for (const d of REFRESH_AT_DEG) if (d > this.refreshedAtDeg && turned >= d) due = d;
    if (due === 0) return;
    this.refreshedAtDeg = due;
    const s: LockRefresh = {
      last: this.kfs.length - 1, f: f.fMeasure, f0: f.fMeasure, sdPct: f.sdPct, dir: loop.unwrappedDeg < 0 ? -1 : 1, pass: 1, ids: [], cursor: 0,
      measured: new Map(), poses: [], edges: [], wYaw: [], prevF: 0, prevG: 0, calls: 0, turnedDeg: turned,
      stored: this.links.map(l => ({ edge: l.edge ? { ...l.edge } : null, fMeas: l.fMeas })),
    };
    for (let id = 1; id <= s.last; id++) if (s.stored[id].edge !== null) s.ids.push(id);
    this.refresh = s;
  }

  /** One unit of the refresh: one aligner call (an edge re-measured at the pass focal), or, once the pass has measured every edge, the instant step
   *  that fuses the chain on them and decides the pass. True when it made an aligner call. */
  private refreshStep(): boolean {
    const s = this.refresh as LockRefresh;
    if (this.kfs.length <= s.last) { this.refresh = null; return false; }
    if (s.cursor < s.ids.length) {
      const id = s.ids[s.cursor++], L = this.links[id], old = s.stored[id].edge as Edge;
      const r = this.measureEdge(this.kfs[L.ref], this.kfs[id], s.f);
      s.calls++;
      if (r.ok) s.measured.set(id, { a: L.ref, b: id, kind: old.kind, qBA: r.qBA, covRad2: r.covRad2, corr: r.corr, zncc: r.zncc, meanA: r.meanA, meanB: r.meanB, n: r.n });
      return true;
    }
    this.solveFuse(s);
    this.refreshDecide(s);
    return false;
  }

  /** The residual of a refresh pass: the image yaw of the image-led steps (an aligned edge into the previous keyframe, W_yaw at least 0.5) minus the
   *  gyro's yaw over the same steps, as the pass holds them. It is zero at the gyro-degree focus. Null when there is no image-led yaw to read. */
  private refreshEvaluate(s: LockRefresh): { thetaImg: number; gyroLed: number; g: number } | null {
    let thetaImg = 0, gyroLed = 0, prev = 0;
    for (let id = 1; id <= s.last; id++) {
      const L = this.links[id];
      if (L.revisit) continue;
      const e = s.edges[id], w = s.wYaw[id];
      if (e && L.ref === prev && w !== null && w >= ALIGNED_W_YAW) {
        thetaImg += s.dir * this.stepYawOf(id, e.qBA);
        gyroLed += s.dir * (L.gUnwrapped - this.links[prev].gUnwrapped);
      }
      prev = id;
    }
    return gyroLed > 0 && thetaImg > 0 ? { thetaImg, gyroLed, g: thetaImg - gyroLed } : null;
  }

  /** What a refresh pass leads to: settled (the residual under SOLVE_TOL of the image-led turn: adopted, or 'unchanged' on pass 1, where the lock stood
   *  at the gyro-degree focus already and nothing is rewritten or repainted), dropped (no image-led yaw, out of passes, a next
   *  focal out of reach: the lock is kept and nothing was written), or the next focal from the 1 / f law first and then secant steps, with every edge to be
   *  re-measured at it. */
  private refreshDecide(s: LockRefresh): void {
    const ev = this.refreshEvaluate(s);
    if (ev === null) return this.refreshEnd(s, 'not-a-ring');
    if (Math.abs(ev.g) / ev.gyroLed < SOLVE_TOL) return s.pass === 1 ? this.refreshEnd(s, 'unchanged') : this.refreshAdopt(s);
    if (s.pass >= SOLVE_MAX_PASSES) return this.refreshEnd(s, 'not-converged');
    let next = s.f * ev.thetaImg / ev.gyroLed;
    if (s.pass > 1 && Math.abs(ev.g - s.prevG) > 1e-9) {
      const secant = s.f - ev.g * (s.f - s.prevF) / (ev.g - s.prevG);
      if (secant > 0.5 * s.f && secant < 2 * s.f) next = secant;
    }
    if (!(next > s.f0 / REFOCUS_MAX_FACTOR && next < s.f0 * REFOCUS_MAX_FACTOR)) return this.refreshEnd(s, 'out-of-reach');
    s.prevF = s.f; s.prevG = ev.g; s.f = next; s.pass++;
    s.ids = [];
    for (let id = 1; id <= s.last; id++) if (s.stored[id].edge !== null) s.ids.push(id);
    s.cursor = 0; s.measured = new Map();
  }

  private refreshEnd(s: LockRefresh, why: LockRefreshRecord['why'], toF: number | null = null): void {
    this.refresh = null;
    this.refreshLog.push({ turnedDeg: s.turnedDeg, fromF: s.f0, toF, why, passes: s.pass, calls: s.calls });
  }

  /** Apply a settled refresh in one step: the focal the passes settled on becomes the lock, the edges the last pass measured replace the stored ones
   *  (labelled with the focal they were read at), the chain is re-fused on it (`reintegrate` also re-solves the keyframes committed while the refresh ran,
   *  which were read at the old lock), sigmas and the corrections are recomputed as at the lock, and the ring is queued for a repaint. A focal the
   *  estimator refuses leaves everything as it was. */
  private refreshAdopt(s: LockRefresh): void {
    try { (this.focal.refocus as (f: number) => void).call(this.focal, s.f); }
    catch (e) {
      if (e instanceof RangeError) return this.refreshEnd(s, 'out-of-reach');
      throw e;
    }
    for (const [id, e] of s.measured) {
      const L = this.links[id], at = this.edgeList.indexOf(L.edge as Edge);
      if (at >= 0) this.edgeList[at] = e;
      L.edge = e; L.fMeas = s.f;
    }
    this.reintegrate();
    for (const kf of this.kfs) { kf.sigmaDeg = this.sigmaFor(kf, true); this.refreshCYaw(kf.id); }
    this.scheduleRerender();
    this.refreshEnd(s, 'adopted', s.f);
  }

  /** Fuse keyframes 0..last in order on this pass's edges: the ones just measured at the candidate focal, else the stored ones (re-solved at it
   *  when they were read elsewhere). An edge the gate now refuses is dropped from the pass, as `reintegrate` would. Writes nothing to the chain. */
  private solveFuse(s: PassState): void {
    s.poses = [this.kfs[0].pose]; s.edges = [null]; s.wYaw = [null];
    for (let id = 1; id <= s.last; id++) {
      const measured = s.measured.get(id), stored = s.stored[id];
      const e = measured ?? (stored.edge && this.edgeAt(stored.edge, stored.fMeas, s.f));
      const r = this.fuseCore(id, e, s.f, s.f, s.sdPct, i => s.poses[i]);
      s.poses[id] = r.pose;
      s.edges[id] = e !== null && r.fused.accepted ? e : null;
      s.wYaw[id] = r.wYaw;
    }
  }

  /** A pass's numbers: the ring's turn from the closure match against keyframe 0, the image-led and gyro-led parts of the chain as the pass holds
   *  them, and the residual of the ring. Null when they do not describe a ring. */
  private solveEvaluate(s: ClosureSolve): SolveEval | null {
    const pose0 = qmul(s.poses[s.a.id], qinv(s.res.qBA));
    const trueDeg = 360 + s.dir * wrap180(headingDeg(pose0) - headingDeg(s.poses[0]));
    let thetaImg = 0, thetaGyro = 0, gyroTotal = 0, prev = 0;
    for (let id = 1; id <= s.last; id++) {
      const L = this.links[id];
      if (L.revisit) continue;
      const step = s.dir * (L.gUnwrapped - this.links[prev].gUnwrapped), e = s.edges[id], w = s.wYaw[id];
      gyroTotal += step;
      if (e && L.ref === prev && w !== null && w >= ALIGNED_W_YAW) thetaImg += s.dir * this.stepYawOf(id, e.qBA);
      else thetaGyro += step;
      prev = id;
    }
    const target = trueDeg - thetaGyro;
    return target > 0 && thetaImg > 0 ? { trueDeg, thetaImg, thetaGyro, gyroTotal, target, g: thetaImg - target } : null;
  }

  /** Decide a pass that ended in a tick. */
  private solveDecide(s: ClosureSolve): void {
    const ev = this.solveEvaluate(s);
    if (ev === null) this.dropSolve('not-a-ring');
    else this.advanceSolve(s, ev, false);
  }

  /** What a decided pass leads to. Settled (the residual of the ring under SOLVE_TOL of its turn): adopt. Out of passes, or the next focal out of
   *  reach: drop. Otherwise the next focal, from the 1 / f law first and then secant steps over the passes' (focal, residual) pairs; at the start
   *  (`atStart`, pass 1) that focal is first applied as the provisional closure. */
  private advanceSolve(s: ClosureSolve, ev: SolveEval, atStart: boolean): FrameDetail | null {
    if (Math.abs(ev.g) / ev.target < SOLVE_TOL) { this.adoptSolve(s, ev); return atStart ? 'closure' : null; }
    if (s.pass >= SOLVE_MAX_PASSES) return this.dropSolve('not-converged');
    let next = s.f * ev.thetaImg / ev.target;
    if (s.pass > 1 && Math.abs(ev.g - s.prevG) > 1e-9) {
      const secant = s.f - ev.g * (s.f - s.prevF) / (ev.g - s.prevG);
      if (secant > 0.5 * s.f && secant < 2 * s.f) next = secant;
    }
    if (!(next > 0.5 * s.fLock && next < 2 * s.fLock)) return this.dropSolve('not-converged');
    if (atStart && this.focal.snapshot && this.focal.restore && !this.applyProvisional(s, ev, next)) return this.dropSolve('not-a-ring');
    s.prevF = s.f; s.prevG = ev.g; s.f = next; s.pass++;
    s.ids = [];
    for (let id = 1; id <= s.last; id++) if (s.stored[id].edge !== null) s.ids.push(id);
    s.cursor = 0; s.measured = new Map(); s.phase = 'measure';
    return null;
  }

  /** The provisional closure: `closeLoop` at pass 1's focal and the closure applied to the chain as `applyClosure` does for a settled one, with the
   *  edges re-solved at that focal, after taking the snapshot that withdraws it. The loop record, the closure record and the capture record are left
   *  alone (the ring is not closed yet). False when `closeLoop` refuses the numbers. */
  private applyProvisional(s: ClosureSolve, ev: SolveEval, f: number): boolean {
    const snap = this.takeSnapshot(s.last);
    try { this.focal.closeLoop(f / s.fLock * ev.target, ev.thetaGyro, ev.trueDeg); }
    catch (e) {
      if (e instanceof RangeError) return false;
      throw e;
    }
    s.snap = snap;
    this.applyClosure(s, new Map());
    return true;
  }

  /** The solve did not settle, or its numbers are not a ring: drop it. A provisional closure is withdrawn exactly: the snapshot's parts put back, the
   *  keyframes committed since re-attached by their own edges, the ring repainted from the restored poses. The solve measured on private copies, so
   *  nothing else needs undoing. The ring closes by gyro and says why; the closing keyframe's capture record says so too. */
  private dropSolve(why: LoopWhy): FrameDetail {
    const s = this.solve as ClosureSolve;
    this.solve = null;
    if (s.snap) {
      this.restoreSnapshot(s.snap);
      this.reattachLater(s.last, true);
      this.scheduleRerender();
    }
    const detail = this.closeByGyro(why);
    this.markClosingRecord(s.b.id, 'closure-gyro');
    return detail;
  }

  private markClosingRecord(kfId: number, detail: FrameDetail): void {
    const r = this.records.find(x => x.kf === kfId && (x.outcome === 'accepted' || x.outcome === 'revisit'));
    if (r) r.detail = detail;
  }

  /** Apply a settled solve (4.9, 4.8, 4.10), in one step, from the chain as the closing commit left it (a provisional closure is withdrawn first, so
   *  that the settled one is never applied on top of it):
   *    1. the focal: `closeLoop` is told the ring that gives the solved focal (its focal is f_lock x Theta_img / (T_true - Theta_gyro), so
   *       Theta_img = f / f_lock x (T_true - Theta_gyro)); a RangeError closes by gyro with the locked focal kept (S19);
   *    2. `applyClosure`: the edges the solve measured replace the stored ones, every edge is re-solved at that focal where it was read elsewhere and
   *       the chain re-fused (`reintegrate`: a keyframe committed during the solve is chained here), the rotation that is still left between the closing
   *       keyframe and the match, and the log-gain residual of the match's overlap means against the chained gains, are spread linearly in cumulative
   *       angle (`distributeClosure`), a keyframe after the closing one taking all; sigmas are recomputed with sg = 0.00139, the aligned ones from the
   *       nearer anchor on either side of the ring; the ring is repainted through pump().
   *  `loop.preDeg` is the chain's error at the closing keyframe as the user saw it: the match's pose for it against the pose it had when the
   *  solve began. `postDeg` is what is left between the corrected chain's early-to-late rotation and the match. */
  private adoptSolve(s: ClosureSolve, ev: SolveEval): void {
    const b = s.b, a = s.a, res = s.res, loop = this.loopState;
    const withdrawn = s.snap !== null;
    if (s.snap) { this.restoreSnapshot(s.snap); this.reattachLater(s.last, false); s.snap = null; }
    this.solve = null;
    let closed: { fNorm: number; gyroScale: number };
    try { closed = this.focal.closeLoop(s.f / s.fLock * ev.target, ev.thetaGyro, ev.trueDeg); }
    catch (e) {
      if (e instanceof RangeError) {
        // `solveEvaluate` has already refused numbers that are not a ring, so this is not reached with FocalEstimator; it is handled because the
        // provisional closure is already withdrawn: the keyframes committed since are fused again on the restored chain and the raster, which
        // `closeByGyro` leaves alone, is repainted from it.
        if (withdrawn) { this.reattachLater(s.last, true); this.scheduleRerender(); }
        this.closeByGyro('not-a-ring'); this.markClosingRecord(b.id, 'closure-gyro');
        return;
      }
      throw e;
    }
    const pre = logSO3(qmul(qmul(s.aPose0, qinv(res.qBA)), qinv(s.bPose0)));
    this.closure = { fLock: s.fLock, fClosed: closed.fNorm, gyroScale: ev.gyroTotal / ev.trueDeg - 1 };
    this.applyClosure(s, s.measured);
    loop.closed = true; loop.method = 'image'; loop.why = null; loop.matchZncc = res.zncc;
    loop.preDeg = [pre[0] / DEG, pre[1] / DEG, pre[2] / DEG];
    loop.postDeg = angleBetweenDeg(qmul(qinv(a.pose), b.pose), qinv(this.edgeList[this.edgeList.length - 1].qBA));
    loop.match = { early: a.id, late: b.id };
    this.markClosingRecord(b.id, 'closure');
  }

  /** The chain side of a closure, after `closeLoop` has set the focal: `measured` edges replace the stored ones (labelled with the focal they were
   *  read at), the closure edge is the match re-solved at the estimator's focal and the last edge of the list, the chain is re-fused, the residual is
   *  spread, sigmas are those of a closed ring, and the whole ring is queued for a repaint. The provisional closure runs it with no measured edges. */
  private applyClosure(s: ClosureSolve, measured: Map<number, Edge>): void {
    const a = s.a, b = s.b, res = s.res, last = s.last;
    for (const [id, e] of measured) {
      const L = this.links[id], at = this.edgeList.indexOf(L.edge as Edge);
      if (at >= 0) this.edgeList[at] = e;
      L.edge = e; L.fMeas = s.f;
    }
    const edge: Edge = {
      a: a.id, b: b.id, kind: 'closure', qBA: res.qBA, covRad2: res.covRad2, corr: res.corr, zncc: res.zncc,
      meanA: res.meanA, meanB: res.meanB, n: res.n,
    };
    this.reintegrate();
    if (edge.corr.length >= HORN_MIN_CORR) edge.qBA = this.resolveAt(edge, this.focal.fBest);
    this.edgeList.push(edge);

    // What is left after the focal, spread by cumulative angle along the chain (a revisit inherits its reference's).
    const n = this.kfs.length;
    const rest = logSO3(qmul(qmul(a.pose, qinv(edge.qBA)), qinv(b.pose)));
    const cum: number[] = [0];
    for (let id = 1; id < n; id++) {
      const L = this.links[id];
      cum[id] = cum[L.ref] + axisSeparationDeg(this.kfs[L.ref].pred, this.kfs[id].pred);
    }
    // The residual is the ring's between the match's early keyframe and the closing one, so it is spread from the early keyframe on:
    // the keyframes before it take nothing, and the corrected chain satisfies the match exactly (loop.postDeg is zero). A keyframe
    // committed after the closing one while the solve ran takes all of it.
    const from = cum[a.id];
    const along = cum.slice(0, last + 1).map(c => Math.max(0, Math.min(c, cum[last]) - from));
    const logGain: [number, number, number] = [0, 0, 0];
    if (res.n > 0) {
      for (let ch = 0; ch < 3; ch++) {
        if (!(res.meanA[ch] > 0 && res.meanB[ch] > 0)) continue;
        const ratio = Math.min(GAIN_STEP_MAX, Math.max(GAIN_STEP_MIN, res.meanA[ch] / res.meanB[ch]));
        logGain[ch] = Math.log(a.gainRGB[ch] * ratio / b.gainRGB[ch]);
      }
    }
    const spread = distributeClosure(along, [rest[0] / DEG, rest[1] / DEG, rest[2] / DEG], logGain);
    for (let id = 0; id < n; id++) {
      const kf = this.kfs[id], r = spread.rot[Math.min(id, last)], g = spread.logGain[Math.min(id, last)];
      kf.pose = qmul(expSO3([r[0] * DEG, r[1] * DEG, r[2] * DEG]), kf.pose);
      for (let ch = 0; ch < 3; ch++) kf.gainRGB[ch] *= Math.exp(g[ch]);
    }
    const ringSteps = this.links[last].steps;
    // The closing keyframe and those before it take the nearer anchor on either side; a keyframe committed after it is sigma'd as a commit would be.
    for (const kf of this.kfs) { kf.sigmaDeg = kf.id <= last ? this.sigmaFor(kf, true, ringSteps, true) : this.sigmaFor(kf, false, undefined, true); this.refreshCYaw(kf.id); }
    this.scheduleRerender();
  }

  /** The yaw of C at keyframe `id`: the heading of its pose minus that of its prediction, unwrapped along the ids. */
  private refreshCYaw(id: number): void {
    const kf = this.kfs[id], prev = id > 0 ? this.cYaw[id - 1] : 0;
    const raw = wrap180(headingDeg(kf.pose) - headingDeg(kf.pred));
    this.cYaw[id] = prev + wrap180(raw - prev);
  }

  /** Normalise the chained gains so that the median keyframe gain is 1 per channel (4.10, at Finish). */
  private normaliseGains(): void {
    const n = this.kfs.length;
    for (let ch = 0; ch < 3; ch++) {
      const g = this.kfs.map(kf => kf.gainRGB[ch]).sort((x, y) => x - y);
      const med = n % 2 ? g[(n - 1) / 2] : (g[n / 2 - 1] + g[n / 2]) / 2;
      if (!(med > 0)) continue;
      for (const kf of this.kfs) kf.gainRGB[ch] /= med;
    }
  }

  /** Keyframe 0 is the gauge and, in v0, the only anchor. As an anchor it adds nothing, because it defines the scan
   *  frame (4.7's sensor-only example, 3.6, has no anchor term); its own sigma is the formula at dPsi = dt = 0, which
   *  is the 0.5 floor unless sigma_tau omega is large. dPsi is the net unwrapped turn, which is what a scale error
   *  multiplies. */
  private sigmaFor(kf: Keyframe, bothSides = false, ringSteps?: number, closed = this.sigmaClosed()): number {
    const gauge = this.kfs[0];
    if (this.sensorOnly) {
      return placementSigmaDeg({
        aligned: kf.cls === 'aligned', stepsToGauge: kf.id,
        dPsiToAnchorDeg: Math.abs(this.unwrappedAt[kf.id] - this.unwrappedAt[0]), dtToAnchorS: Math.abs(kf.t - gauge.t) / 1000,
        omegaDegS: kf.rate, sigmaTauMs: this.latency.sigmaMs, anchorSigmaDeg: 0, closed: false,
      });
    }
    // Stage 2 (4.7): an aligned keyframe is 0.05 sqrt(s) for s chain steps to the gauge; any other runs from the nearest
    // aligned keyframe in chain order, on either side when the later ones exist (after a lock or closure), and keyframe 0
    // counts as an anchor with sigma 0, because it is the gauge. dPsi is the net unwrapped turn.
    const id = kf.id, n = this.kfs.length;
    let anchor = id, best = Infinity;
    for (let j = 0; j < (bothSides ? n : id); j++) {
      if (j !== 0 && this.kfs[j].cls !== 'aligned') continue;
      const dPsi = Math.abs(this.unwrappedAt[j] - this.unwrappedAt[id]);
      if (dPsi < best) { best = dPsi; anchor = j; }
    }
    const anchorSigma = anchor === 0 || anchor === id ? 0
      : placementSigmaDeg({ aligned: true, stepsToGauge: this.links[anchor].steps, dPsiToAnchorDeg: 0, dtToAnchorS: 0,
        omegaDegS: 0, sigmaTauMs: 0, anchorSigmaDeg: 0, closed: false });
    // After an image closure (4.9) sg is 0.00139 and an aligned keyframe is as far from the gauge as the nearer end of the ring.
    const steps = this.links[id].steps;
    return placementSigmaDeg({
      aligned: kf.cls === 'aligned', stepsToGauge: ringSteps === undefined ? steps : Math.min(steps, ringSteps - steps),
      dPsiToAnchorDeg: Math.abs(this.unwrappedAt[anchor] - this.unwrappedAt[id]), dtToAnchorS: Math.abs(kf.t - this.kfs[anchor].t) / 1000,
      omegaDegS: kf.rate, sigmaTauMs: this.latency.sigmaMs, anchorSigmaDeg: anchorSigma, closed,
    });
  }

  private paintKeyframe(kf: Keyframe): void {
    const fill = this.trailing[kf.id];
    const s: SliceSource = {
      id: kf.id, strip: kf.strip, stripX0: kf.stripX0, stripW: kf.stripW, stripH: kf.stripH,
      pose: this.renderYawDeg === 0 ? kf.pose : qmul(worldYaw(this.renderYawDeg), kf.pose),
      k0: intrinsicsAt(0, this.frameW, this.frameH, this.focal.fBest),
      gainRGB: kf.gainRGB, cls: kf.cls, sigmaDeg: kf.sigmaDeg, halfWidthDeg: 3,
      trailingDeg: fill.deg, trailingSide: fill.side, topFrac: 0.9,
    };
    const t0 = performance.now();
    this.pano.paint(s, this.lastT);
    this.noteSliceMs(performance.now() - t0);
  }

  private noteSliceMs(ms: number): void {
    if (this.sliceMs.length < SLICE_MS_WINDOW) this.sliceMs.push(ms);
    else this.sliceMs[this.sliceNext] = ms;
    this.sliceNext = (this.sliceNext + 1) % SLICE_MS_WINDOW;
    const sorted = [...this.sliceMs].sort((a, b) => a - b);
    this.sliceP50 = sorted[Math.ceil(sorted.length / 2) - 1];   // nearest rank
  }

  private note(at: number, frameId: number, outcome: FrameOutcome): void {
    this.records.push({ at, frameId, outcome });
  }
}

/** The tilt of C pulled toward zero (4.5, Level): C = P . G^-1 is split into T . Y, T the shortest rotation taking world up
 *  to C's up and Y a rotation about up, and T is scaled by `kappa` (1 keeps it, 0 removes it). Returns the pose C' . G. */
function pullTilt(pose: Quat, pred: Quat, kappa: number): Quat {
  const c = qmul(pose, qinv(pred)), cz = qrotate(c, UP);
  const ax: V3 = [UP[1] * cz[2] - UP[2] * cz[1], UP[2] * cz[0] - UP[0] * cz[2], UP[0] * cz[1] - UP[1] * cz[0]];
  const s = Math.hypot(ax[0], ax[1], ax[2]);
  if (!(s > 1e-12)) return pose;
  const angle = Math.atan2(s, cz[2]);
  const rot = (k: number) => expSO3([ax[0] / s * angle * k, ax[1] / s * angle * k, ax[2] / s * angle * k]);
  return qmul(qmul(rot(kappa), qmul(qinv(rot(1)), c)), pred);
}

/** The gain of a keyframe chained from its reference's (4.10): g_b = g_a . meanA / meanB per channel over the edge's
 *  overlap, each step clamped to 0.67..1.5. A channel with no overlap statistic keeps the reference's gain. */
function chainGain(ref: readonly [number, number, number], e: Edge): [number, number, number] {
  const out: [number, number, number] = [ref[0], ref[1], ref[2]];
  if (!(e.n > 0)) return out;
  for (let ch = 0; ch < 3; ch++) {
    if (e.meanA[ch] > 0 && e.meanB[ch] > 0) out[ch] = ref[ch] * Math.min(GAIN_STEP_MAX, Math.max(GAIN_STEP_MIN, e.meanA[ch] / e.meanB[ch]));
  }
  return out;
}

/** Median luma (Rec. 601, as pixelLuminance) of the top 10 % of rows, nearest rank over values rounded to integers. */
function skyLumaOf(rgba: Uint8ClampedArray, w: number, h: number): number {
  const n = Math.max(1, Math.round(h * 0.1)) * w;
  const hist = new Uint32Array(256);
  for (let i = 0, p = 0; i < n; i++, p += 4) hist[Math.round(pixelLuminance(rgba[p], rgba[p + 1], rgba[p + 2]))]++;
  const rank = Math.ceil(n / 2);
  let seen = 0;
  for (let v = 0; v < 256; v++) { seen += hist[v]; if (seen >= rank) return v; }
  return 255;
}
