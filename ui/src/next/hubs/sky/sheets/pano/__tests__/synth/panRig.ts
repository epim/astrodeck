// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// The synthetic ring the tracker tests share: a pan from synth.ts, the real PoseTrack, FocalEstimator, LatencyEstimator and
// BandPanorama behind a real Tracker, driven in the order of the scanner's frame callback (3.5). Moved out of
// trackerAlign.test.ts unchanged (apart from `export` and the `makeTracker` option) so that focalLockPrior.test.ts sweeps the
// very same ring.
import { DEG } from '../../../photosphereGeometry';
import { BandPanorama } from '../../bandPanorama';
import { FocalEstimator, PRIOR_SD_PCT } from '../../focal';
import { PoseTrack } from '../../poseTrack';
import { basisFromQuat, qinv, qmul, qrotate, worldYaw } from '../../rotation';
import { Tracker } from '../../tracker';
import type { AnalysisFrame, AxisMapping, FocalLike, Intrinsics, Keyframe, LatencyLike, Quat, TrackerOptions } from '../../types';
import { DEFAULT_PAN, synthPan, type SynthPan, type SynthPanOptions, type SynthScene, makeSynthScene } from './synth';

export const W = 180, H = 320;
/** synth DEFAULT_PAN's gyro scale error. */
export const SG = 0.02;
export const wrap180 = (d: number) => ((((d + 180) % 360) + 360) % 360) - 180;

/** mulberry32: a seeded generator, so every random case below is the same case every run. */
export function rng(seed: number) {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6D2B79F5) >>> 0;
    let t = s;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export const gauss = (r: () => number) => Math.sqrt(-2 * Math.log(1 - r())) * Math.cos(2 * Math.PI * r());
/** Four uniforms summed: sd 1 (Irwin-Hall), about a tenth of the cost of `gauss` and enough for a noise floor. */
export const noise1 = (r: () => number) => (r() + r() + r() + r() - 2) * Math.sqrt(3);

// ---- A faster renderView ---------------------------------------------------------------------------------------------

/** A scene baked on a 0.2-degree grid (azimuth 0 to 360, altitude -30 to 90), with one bilinear sample per pixel: a frame costs
 *  2.4 ms against 44 for synth.ts's `renderView` (2 x 2 supersampled, direct), and differs from it by 0.1 grey level on
 *  average (90 at a skyline edge, which the baked scene softens by 0.2 degree). The ring and its variants read some 340 frames, which the
 *  exact renderer would spend 15 s on. The replay proof below still uses the exact one. */
const BAKE_STEP = 0.2, BAKE_AZ = 1800, BAKE_ALT0 = -30, BAKE_ALT = 601;
const baked = new Map<SynthScene, Float32Array>();
function bakeOf(scene: SynthScene): Float32Array {
  let data = baked.get(scene);
  if (!data) {
    data = new Float32Array(BAKE_AZ * BAKE_ALT * 3);
    for (let j = 0; j < BAKE_ALT; j++) for (let i = 0; i < BAKE_AZ; i++) {
      const c = scene.sample(i * BAKE_STEP, BAKE_ALT0 + j * BAKE_STEP), o = (j * BAKE_AZ + i) * 3;
      data[o] = c[0]; data[o + 1] = c[1]; data[o + 2] = c[2];
    }
    baked.set(scene, data);
  }
  return data;
}
export function viewOf(scene: SynthScene, q: Quat, k: Intrinsics): Uint8ClampedArray {
  const data = bakeOf(scene), { right, up, forward } = basisFromQuat(q), out = new Uint8ClampedArray(k.w * k.h * 4);
  const inv = 1 / BAKE_STEP / DEG;
  for (let y = 0; y < k.h; y++) {
    const vy = -(y + 0.5 - k.cy) / k.f;
    for (let x = 0; x < k.w; x++) {
      const vx = (x + 0.5 - k.cx) / k.f;
      const dx = forward[0] + vx * right[0] + vy * up[0], dy = forward[1] + vx * right[1] + vy * up[1], dz = forward[2] + vx * right[2] + vy * up[2];
      let fa = Math.atan2(dx, dy) * inv;
      if (fa < 0) fa += BAKE_AZ;
      let fb = Math.atan2(dz, Math.hypot(dx, dy)) * inv - BAKE_ALT0 / BAKE_STEP;
      fb = fb < 0 ? 0 : fb > BAKE_ALT - 1.001 ? BAKE_ALT - 1.001 : fb;
      const i0 = fa | 0, j0 = fb | 0, ua = fa - i0, ub = fb - j0, i1 = i0 + 1 === BAKE_AZ ? 0 : i0 + 1;
      const a = (j0 * BAKE_AZ + i0) * 3, b = (j0 * BAKE_AZ + i1) * 3, c = ((j0 + 1) * BAKE_AZ + i0) * 3, d = ((j0 + 1) * BAKE_AZ + i1) * 3;
      const o = (y * k.w + x) * 4, w00 = (1 - ua) * (1 - ub), w10 = ua * (1 - ub), w01 = (1 - ua) * ub, w11 = ua * ub;
      out[o] = data[a] * w00 + data[b] * w10 + data[c] * w01 + data[d] * w11;
      out[o + 1] = data[a + 1] * w00 + data[b + 1] * w10 + data[c + 1] * w01 + data[d + 1] * w11;
      out[o + 2] = data[a + 2] * w00 + data[b + 2] * w10 + data[c + 2] * w01 + data[d + 2] * w11;
      out[o + 3] = 255;
    }
  }
  return out;
}

// ---- The scanner's frame path over a pan -----------------------------------------------------------------------------

/** The default scene of synth.ts. */
export const SCENE = makeSynthScene({ seed: 3 });
/** Frame noise, sd per channel: the simulator's `noise_sigma` (S37). */
export const FRAME_NOISE = 2;
/** Rate limit at 30 fps (rateMaxFromInterval of a 33 ms median interval). */
export const RATE_MAX = 40;
/** The mapping a phone's pose track has confirmed a few seconds into a pan: the W3C identity, in deg/s, as synth.ts and
 *  modulatedPan report their gyro. */
export const CONFIRMED_AXIS: AxisMapping = { perm: [0, 1, 2], sign: [1, 1, 1], unit: 'deg', fit: 1, confirmed: true, samples: 100 };

export interface RunOptions {
  pan?: Partial<SynthPanOptions>;
  /** A prepared pan, instead of synthPan's (see modulatedPan). */
  panOverride?: (scene: SynthScene) => SynthPan;
  scene?: SynthScene;
  /** The focal prior as a multiple of the true fNorm: 1.1 is the "10 % focal prior error" of the 7.2 row. */
  priorScale?: number;
  /** A replacement for the FocalEstimator (e.g. one that never locks). */
  makeFocal?: (prior: number) => FocalLike;
  makeLatency?: (real: LatencyLike) => LatencyLike;
  /** rateMax at a frame (index into the pan). */
  rateMaxAt?: (frameIndex: number) => number;
  /** Extra yaw the image shows beyond the truth, degrees, for the n-th readback (0-based); the sensors do not know. */
  imageYaw?: (readNo: number) => number;
  /** A per-channel exposure on the n-th readback, applied before the sensor noise. */
  frameGain?: (readNo: number) => readonly [number, number, number];
  /** The rate onFrame is given: the mapped gyro's as PoseTrack gives it, or none (the tracker then has only its own chord;
   *  hold() still gets the rate, which only classes the keyframe). */
  rate?: 'gyro' | 'none';
  /** 'confirmed' (the default) starts the pose track with its axis mapping confirmed, so `rateAt` is the gyro's magnitude;
   *  'unconfirmed' leaves it as a fresh track has it, and `rateAt` is the orientation chord for the whole pan (S41). */
  axis?: 'confirmed' | 'unconfirmed';
  /** A factor on the rate handed in: pi / 180 is a gyro in rad/s read as deg/s (S33), which reads quiet while turning. */
  rateScale?: number;
  sensorOnly?: boolean;
  /** A replacement for the Tracker (e.g. one whose re-alignment is refused after the lock). */
  makeTracker?: (o: TrackerOptions) => Tracker;
}
export interface Snap { id: number; frameIndex: number; pose: Quat; cls: string; mismatchRun: number; ratiosBefore: number }
export interface Run {
  pan: SynthPan; tracker: Tracker; focal: FocalLike; latency: LatencyLike; track: PoseTrack; pano: BandPanorama; fTrue: number;
  snaps: Snap[]; reads: number; lock: { kf: number; ratios: number } | null; clears: number; pendingAtLock: number;
  truth(kf: Keyframe): Quat;
}

export function run(o: RunOptions = {}): Run {
  const scene = o.scene ?? SCENE;
  const pan = o.panOverride ? o.panOverride(scene) : synthPan({ ...DEFAULT_PAN, scene, fps: 30, ...o.pan });
  const fTrue = pan.k0.f / Math.min(pan.k0.w, pan.k0.h);   // fNorm = f / shortEdgePx (3.2)
  const prior = fTrue * (o.priorScale ?? 1);
  const focal: FocalLike = o.makeFocal ? o.makeFocal(prior) : new FocalEstimator({ fNorm: prior, source: 'default', sdPct: PRIOR_SD_PCT });
  const track = new PoseTrack();
  if (o.axis !== 'unconfirmed') (track as unknown as { axisMap: AxisMapping | null }).axisMap = CONFIRMED_AXIS;
  const latency = o.makeLatency ? o.makeLatency(track.latency) : track.latency;
  const pano = new BandPanorama();
  pano.begin(0);
  let clears = 0, pendingAtLock = -1;
  const clear = pano.clear.bind(pano);
  pano.clear = () => { clears++; clear(); };
  const trackerOptions: TrackerOptions = { pano, focal, latency, frameW: W, frameH: H, sensorOnly: o.sensorOnly };
  const tracker = o.makeTracker ? o.makeTracker(trackerOptions) : new Tracker(trackerOptions);

  type Item = { t: number; frame?: number; obs?: Record<string, unknown> };
  const items: Item[] = [];
  for (const obs of pan.observations) items.push({ t: obs.t_receive_ms as number, obs });
  pan.frames.forEach((f, frame) => items.push({ t: f.tPresentMs, frame }));
  items.sort((a, b) => a.t - b.t || (a.obs ? -1 : 1));   // a reading before a frame at the same millisecond (replay.ts)

  let begun = false, reads = 0, lock: Run['lock'] = null;
  const snaps: Snap[] = [];
  for (const item of items) {
    if (item.obs) {
      const ob = item.obs;
      if (ob.kind === 'orientation') {
        track.onOrientation({
          t: ob.t_event_ms as number, type: ob.event as 'deviceorientation' | 'deviceorientationabsolute', alpha: ob.alpha as number,
          beta: ob.beta as number, gamma: ob.gamma as number, absolute: ob.absolute as boolean, compassHeading: null,
        });
      } else track.onMotion({ t: ob.t_event_ms as number, rate: ob.rate as { alpha: number; beta: number; gamma: number } });
      continue;
    }
    const index = item.frame as number, fr = pan.frames[index];
    const t = fr.tCaptureMs ?? fr.tPresentMs;
    if (!begun && track.canPredict) { track.latch(t); begun = true; }
    tracker.setRateMax(o.rateMaxAt ? o.rateMaxAt(index) : RATE_MAX);
    const pred = track.predictAt(t - latency.tauMs);
    const at = track.rateAt(t), measured = at === null ? null : at * (o.rateScale ?? 1);
    const rate = o.rate === 'none' ? null : measured;
    tracker.setActive(begun);
    const step = tracker.onFrame(t, pred, rate);
    if (step.read && pred) {
      const extra = o.imageYaw ? o.imageYaw(reads) : 0;
      const rgba = viewOf(scene, extra === 0 ? fr.truth : qmul(worldYaw(extra), fr.truth), pan.k0);
      const gain = o.frameGain ? o.frameGain(reads) : [1, 1, 1];
      const noise = rng(1000 + index);
      for (let i = 0; i < rgba.length; i += 4) for (let c = 0; c < 3; c++) rgba[i + c] = rgba[i + c] * gain[c] + FRAME_NOISE * noise1(noise);
      reads++;
      const f: AnalysisFrame = { frameId: index + 1, t, w: W, h: H, rgba, readbackMs: 1 };
      tracker.hold(f, pred, measured ?? Infinity, qrotate(qinv(pred.q), [0, 0, 1]));
    }
    if (step.commit) {
      const before = focal.state, ratiosBefore = focal.ratios;
      const kf = tracker.commit();
      snaps.push({ id: kf.id, frameIndex: kf.frameId - 1, pose: kf.pose, cls: kf.cls, mismatchRun: tracker.mismatchRun, ratiosBefore });
      if (before === 'prior' && focal.state !== 'prior' && lock === null) { lock = { kf: kf.id, ratios: focal.ratios }; pendingAtLock = tracker.pendingSlices; }
    }
    tracker.pump(30);
  }
  return { pan, tracker, focal, latency, track, pano, fTrue, snaps, reads, lock, clears, pendingAtLock, truth: kf => pan.frames[kf.frameId - 1].truth };
}

