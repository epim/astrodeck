// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 12.1 (#1201): the focal prior no longer pulls f_lock.
//
// Before: the lock was `f0 x median(r)` with every ratio r read from an LK step taken at the unlocked prior f0. A step read at a
// wrong focal is not 1/f of the true step (pinhole geometry, align.ts "Step scale"), so the prior reached the lock through the
// ratios: the same ring locked 4.95 % under to 1.45 % over its gyro-degree focal for priors 10 % under to 10 % over, and at
// 10 % under the loop never closed. Now the tracker re-aligns the lock's own spans at the focal the lock produced and steps
// the focal until the re-read yaw equals the gyro's (`Tracker.refineLock`), so the lock is the focal at which THOSE spans read
// their own gyro yaw, whatever the prior was.
//
// What the lock is NOT: f_true / (1 + s_g). The five spans it is formed from sit in the first seconds of the pan (speed ramp,
// latency not yet estimated, a relative stream quantised to 0.1 degree), so their gyro yaw reads +3.2 % of the truth on this ring
// (median) against the ring's +2.2 %, and the lock follows its own spans. At the true focal the aligner reads the truth to
// -0.3 % (0.04 degree on a 14 degree span): the shortfall of the old claim is in the gyro side of the ratio, not in
// alignPair. A correctness claim therefore reads the reference off the rig's own truth: f_true x median(truth yaw / gyro yaw)
// over the lock's spans, to the LK floor plus the pinhole offset at the focal LK was last read at (slope 0.3 in this rig,
// 0.1 in the simulator frames: the rig's texture runs to the frame's edge).
//
// Mutants this file must catch (tracker.ts, one at a time, from a byte backup):
//   * `refineLock` skipped in `tryRatio` (the lock is f0 x median(r) again: the prior's weight restored): 'the lock does not
//     depend on the prior' and 'the lock sits where its own spans put it' go red, and the ring at prior 0.9 does not close;
//   * the fewer-than-LOCK_REFINE_MIN_SPANS fallback removed (a refused re-align still changes the lock): 'a lock whose spans
//     cannot be re-aligned is kept' goes red.
import assert from 'node:assert/strict';
import { headingDeg } from '../rotation';
import { FocalEstimator, PRIOR_SD_PCT } from '../focal';
import { Tracker } from '../tracker';
import type { Keyframe } from '../types';
import { SG, run, wrap180, type Run } from './synth/panRig';

let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** The exposure drift of the 7.2 row, as trackerAlign.test.ts runs its ring. */
const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];
const PRIORS = [0.9, 0.95, 1, 1.05, 1.1];
/** A gyro that reads the truth: no scale error, no drift, no capture lag. Its first spans still read the ramp and the 0.1 degree
 *  quantisation (-2.4 to +2.1 % of the truth), which is why the lock is not f_true even here. */
const CLEAN_GYRO = { gyroScaleErr: 0, driftDegMin: 0, captureLagMs: 0 };

interface Span { a: number; k: number; gyroDeg: number }
type Internals = { lockSpans: Span[]; lockRatioAt(spans: Span[], f: number): number | null };
const internals = (r: Run) => r.tracker as unknown as Internals;

const rings = new Map<string, Run>();
function ring(prior: number, clean = false): Run {
  const key = `${prior}/${clean}`;
  let r = rings.get(key);
  if (!r) { r = run({ priorScale: prior, frameGain: EXPOSURE, pan: clean ? CLEAN_GYRO : {} }); rings.set(key, r); }
  return r;
}
const spread = (xs: number[]) => Math.max(...xs) - Math.min(...xs);
const median = (xs: number[]) => { const s = [...xs].sort((a, b) => a - b), n = s.length; return n % 2 ? s[n >> 1] : (s[n / 2 - 1] + s[n / 2]) / 2; };

test('the lock does not depend on the prior: the same ring at five priors, 10 % under to 10 % over', () => {
  for (const clean of [false, true]) {
    const locks = PRIORS.map(p => ring(p, clean).focal.fMeasure / ring(p, clean).fTrue - 1);
    // Measured after the change: 0.024 points (rig gyro) and 0.015 (clean gyro); before it 6.3 and 6.7. The bound is 0.3 points:
    // more than ten times what is measured, and a twentieth of the old spread.
    assert.ok(spread(locks) < 0.003, `clean ${clean}: the lock moves ${(spread(locks) * 100).toFixed(2)} points across the priors`);
  }
});

test('the ring closes by image at every prior, 10 % under included (before: no closure, 356.6 degrees turned)', () => {
  for (const p of PRIORS) {
    const r = ring(p);
    assert.equal(r.tracker.loop.closed, true, `prior ${p}: the loop closed`);
    assert.equal(r.tracker.loop.method, 'image', `prior ${p}: closed by image`);
    assert.notEqual(r.tracker.closureFocal, null, `prior ${p}: the closure reports its focal`);
  }
});

test('the closure has less to correct: the yaw it applies no longer follows the prior', () => {
  const pre = PRIORS.map(p => {
    const turned = ring(p).tracker.loop.preDeg;
    assert.notEqual(turned, null, `prior ${p}: the closure measured a residual`);
    return Math.abs((turned as number[])[2]);
  });
  // Measured after the change: 3.97 to 4.03 degrees (spread 0.06). Before: 1.5 to 9.6 degrees (spread 8.1; the prior-0.9 ring
  // had no closure at all). The bound is 1 degree.
  assert.ok(spread(pre) < 1, `the closure yaw spans ${spread(pre).toFixed(2)} degrees across the priors`);
});

test('the lock is a fixed point: re-reading its own spans at it gives their gyro yaw back to 0.2 %', () => {
  // Measured: the median ratio is 1.000000 to 1.000165 at the five priors; the bound is 0.2 %.
  for (const p of PRIORS) {
    const r = ring(p), t = internals(r);
    const ratio = t.lockRatioAt(t.lockSpans, r.focal.fMeasure) as number;
    assert.ok(Math.abs(ratio - 1) < 0.002, `prior ${p}: median image / gyro yaw over the lock's spans is ${ratio} at the lock`);
  }
});

test('the lock sits where its own spans put it: f_true x median(truth / gyro yaw), to the LK floor plus the pinhole offset', () => {
  for (const clean of [false, true]) for (const p of PRIORS) {
    const r = ring(p, clean), t = internals(r), kfs = r.tracker.keyframes;
    const truthYaw = (s: Span) => wrap180(headingDeg(r.truth(kfs[s.k])) - headingDeg(r.truth(kfs[s.a])));
    const reference = r.fTrue * median(t.lockSpans.map(s => truthYaw(s) / s.gyroDeg));
    const off = Math.abs(r.focal.fMeasure / reference - 1), awayFromTrue = Math.abs(r.focal.fMeasure / r.fTrue - 1);
    // Measured: 1.98 to 2.01 % off against 2.49 to 2.50 allowed (rig gyro), 0.94 to 0.95 against 1.13 to 1.14 (clean gyro);
    // before the change the prior-0.9 ring was 3.8 % off against 3.2 allowed. 0.5 % is the LK floor (0.3 % measured) and the median of ratios against the ratio of medians; 0.4 is the pinhole offset
    // slope of this rig (0.3 measured) at the focal LK was last read at, which is the lock's own distance from f_true.
    assert.ok(off <= 0.005 + 0.4 * awayFromTrue,
      `clean ${clean}, prior ${p}: lock ${(off * 100).toFixed(2)} % from its spans' reference, allowed ${((0.005 + 0.4 * awayFromTrue) * 100).toFixed(2)} %`);
  }
});

/** A focal estimator that remembers the lock it formed before the tracker refined it. */
class Remembers extends FocalEstimator {
  unrefined = 0;
  addRatio(imgYawDeg: number, gyroYawDeg: number) {
    const answer = super.addRatio(imgYawDeg, gyroYawDeg);
    if (answer === 'locked-now') this.unrefined = this.fBest;
    return answer;
  }
}

test('a lock whose spans cannot be re-aligned is kept: two usable spans of five leave f0 x median(r) alone', () => {
  const r = run({
    priorScale: 0.9, frameGain: EXPOSURE,
    makeFocal: prior => new Remembers({ fNorm: prior, source: 'default', sdPct: PRIOR_SD_PCT }),
    makeTracker: options => {
      const tracker = new Tracker(options);
      const real = (tracker as unknown as { alignAgainst(...a: unknown[]): unknown }).alignAgainst.bind(tracker);
      const refuse = { ok: false, qBA: [1, 0, 0, 0], covRad2: new Float64Array(9), corr: [], zncc: 0, psr: 0, n: 0, textured: false, reason: 'no-peak' };
      (tracker as unknown as { alignAgainst: unknown }).alignAgainst = (a: Keyframe, b: Keyframe, pyr: unknown, f?: number) => {
        // The re-alignment of the lock passes its trial focal; the live path does not.
        if (f === undefined) return real(a, b, pyr);
        const spans = (tracker as unknown as Internals).lockSpans;
        return b.id > spans[1].k ? refuse : real(a, b, pyr, f);
      };
      return tracker;
    },
  });
  const kept = r.focal as Remembers;
  assert.ok(kept.unrefined > 0, 'the focal locked');
  assert.equal(r.focal.fMeasure, kept.unrefined, 'the lock stayed what the ratios made it');
});

test('FocalEstimator.refineLock moves a locked focal, keeps its sd, and refuses what is not a refinement', () => {
  const locked = () => {
    const f = new FocalEstimator({ fNorm: 1.2, source: 'default', sdPct: PRIOR_SD_PCT });
    for (let i = 0; i < 5; i++) f.addRatio(10 * (1 + 0.001 * i), 10);
    assert.equal(f.state, 'locked');
    return f;
  };
  const f = locked(), sd = f.sdPct;
  f.refineLock(1.25);
  assert.equal(f.fMeasure, 1.25);
  assert.equal(f.fBest, 1.25);
  assert.equal(f.sdPct, sd);
  assert.equal(f.state, 'locked');
  for (const bad of [NaN, Infinity, 0, -1, 1.25 * 0.4, 1.25 * 2.5]) assert.throws(() => locked().refineLock(bad), RangeError, `${bad}`);
  assert.throws(() => new FocalEstimator({ fNorm: 1.2, source: 'default', sdPct: PRIOR_SD_PCT }).refineLock(1.2), RangeError, 'a prior is not a lock');
  const closed = locked();
  closed.closeLoop(300, 60, 360);
  assert.throws(() => closed.refineLock(1.2), RangeError, 'a closed focal is not refined');
});

test(`the rig still has its gyro scale error (${SG}): the cases above do not run on a perfect gyro by accident`, () => {
  const r = ring(1), links = (r.tracker as unknown as { links: { gUnwrapped: number }[] }).links, kfs = r.tracker.keyframes;
  let truth = 0;
  for (let i = 1; i < kfs.length; i++) truth += wrap180(headingDeg(r.truth(kfs[i])) - headingDeg(r.truth(kfs[i - 1])));
  const scale = (links[kfs.length - 1].gUnwrapped - links[0].gUnwrapped) / truth - 1;
  assert.ok(scale > 0.015 && scale < 0.03, `ring gyro scale ${scale}`);
});

console.log(`focalLockPrior.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exitCode = 1;
export const result = { passed, failed, total: passed + failed };
