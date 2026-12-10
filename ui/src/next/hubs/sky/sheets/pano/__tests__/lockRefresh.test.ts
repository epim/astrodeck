// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// #1201 stage 2b, #1341 (ruled YES) and #1344: the focal lock is refreshed while the ring turns (tracker.ts `maybeStartRefresh` to `refreshAdopt`,
// focal.ts `refocus`).
//
// A lock more than about 4.5 % off makes the chain turn too far: keyframing stops while the camera is still 25 to 35 degrees short of keyframe 0, the
// two views overlap by 0.42 against the aligner's 0.5, and no true closure match exists (WP 16.2 design, section 3). The ring closure cannot repair that
// from inside, so the lock is refreshed at 90, 180 and 270 degrees turned to the gyro-degree focus of the chain so far: every edge re-measured at a trial
// focal until the image yaw of the image-led steps equals the gyro's over the same steps.
//
// The rig is the T28 ring (synth/closureRig.ts: 2 deg/min drift, a 2 % gyro scale error, sensor noise, the real lock) with the focal prior swept 0.90 to
// 1.10. Measured, before / now (closed focal error against the truth, worst keyframe yaw error, how the ring closed):
//   prior 0.90   never closes, 18.46 degrees                          / -0.33 %, 0.14 degrees, image
//   prior 0.95   a false match at zncc 0.835: -4.16 %, 8.75 degrees   / -0.33 %, 0.14 degrees, image
//   prior 1.00   -0.37 %, 0.14 degrees (after stage 2a)               / -0.33 %, 0.14 degrees, image
//   prior 1.05   -0.37 %, 0.14                                        / -0.33 %, 0.14
//   prior 1.10   -0.25 %, 0.13                                        / -0.33 %, 0.14
// and the lock the closure starts from is -3.4 to -3.6 % of the truth at every prior (the gyro-degree focus: the rig's early gyro reads +3.2 % against
// +2.2 over the ring), where the lock the prior produced was -6.8 to -0.5 %.
//
// Mutants this file must catch, each applied to a byte backup and found red (the report has the assertion):
//   * `maybeStartRefresh` never starts a refresh: 'every prior closes by image';
//   * `refocus` leaves `lockedAt` alone: 'every prior closes by image' (the closed focal is taken from the stale lock) and 'refocus ... closeLoop works from it';
//   * the pass limit adopts what it has (the convergence check removed): 'a refresh that does not converge writes nothing';
//   * the re-measure replaced by today's re-solve in the refresh (`refreshDecide` leaves `s.ids` empty): 'the refreshed lock does not follow the prior';
//   * every threshold already past is refreshed, not the latest one: 'a lock that comes late is refreshed once'.
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { FocalEstimator, PRIOR_SD_PCT, REFOCUS_MAX_FACTOR } from '../focal';
import { REFRESH_CALLS_PER_TICK, SOLVE_CALLS_PER_TICK, Tracker } from '../tracker';
import type { AlignResult, Keyframe } from '../types';
import { SpyFocal, noRefresh, run, worstYawError } from './synth/closureRig';
import type { Run } from './synth/closureRig';

// A failing case is reported and the file carries on, so a mutant shows every case it turns red (the pattern of closureSolve.test.ts).
let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** An exposure that drifts 0.2 to 0.4 % a keyframe, per channel, as an auto-exposure does (T27's). */
const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];
const makeFocal = (p: number) => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT });
const ring = (prior: number, extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({ priorScale: prior, frameGain: EXPOSURE, makeFocal, ...extra });
const errPct = (r: Run) => (r.focal.fBest / r.fTrue - 1) * 100;
const lockPct = (r: Run) => ((r.tracker.closureFocal as NonNullable<Run['tracker']['closureFocal']>).fLock / r.fTrue - 1) * 100;
const poses = (r: Run) => r.tracker.keyframes.map(k => k.pose);

const PRIORS = [0.9, 0.95, 1.0, 1.05, 1.1];
const sweep = PRIORS.map(p => ring(p));

// ---- 1. Every prior closes ----------------------------------------------------------------------------------------------------

test('every prior closes by image: the closed focal within 0.6 % of the truth and the same at every prior, the worst keyframe within 0.3 degrees, the match above the floor', () => {
  for (const [i, r] of sweep.entries()) {
    const what = `prior ${PRIORS[i]}`, loop = r.tracker.loop;
    assert.equal(loop.closed, true, `${what}: closed`);
    assert.equal(loop.method, 'image', `${what}: by image`);
    assert.equal(loop.why, null, `${what}: nothing to explain`);
    assert.ok(Math.abs(errPct(r)) <= 0.6, `${what}: closed focal ${errPct(r).toFixed(3)} % of the truth`);
    assert.ok(worstYawError(r) < 0.3, `${what}: worst keyframe yaw error ${worstYawError(r)}`);
    assert.ok((loop.matchZncc as number) >= 0.95, `${what}: the match's zncc ${loop.matchZncc}`);
  }
  const errs = sweep.map(errPct);
  assert.ok(Math.max(...errs) - Math.min(...errs) < 0.1, `the closed focal does not follow the prior: ${errs.map(e => e.toFixed(3)).join(', ')} %`);
});

test('the refreshed lock does not follow the prior: -3.4 % of the truth at every prior (the gyro-degree focus), within 0.3 points of each other', () => {
  // Before the refresh the lock was -6.82, -4.99, -3.37, -1.90 and -0.54 % at these priors (WP 16.2 design, section 2).
  const locks = sweep.map(lockPct);
  for (const [i, l] of locks.entries()) assert.ok(l < -3.0 && l > -3.9, `prior ${PRIORS[i]}: the lock the closure started from is ${l.toFixed(2)} % of the truth`);
  assert.ok(Math.max(...locks) - Math.min(...locks) < 0.3, `locks ${locks.map(l => l.toFixed(2)).join(', ')} %`);
});

test('a ring refreshes its lock as it turns: at least two refreshes, each from a turn of 90, 180 or 270 degrees, the lock moved toward the gyro-degree focus', () => {
  for (const [i, r] of sweep.entries()) {
    const log = r.tracker.lockRefreshes, what = `prior ${PRIORS[i]}`;
    const adopted = log.filter(x => x.why === 'adopted');
    assert.ok(adopted.length >= 2, `${what}: ${adopted.length} refreshes adopted (${log.map(x => x.why).join(', ')})`);
    for (const x of log) assert.ok(x.turnedDeg >= 90 && x.turnedDeg < 340, `${what}: a refresh began at ${x.turnedDeg} degrees turned`);
    assert.deepEqual(log.map(x => x.why).filter(w => w !== 'adopted' && w !== 'unchanged'), [], `${what}: none was dropped`);
    for (const x of adopted) assert.ok(typeof x.toF === 'number' && x.passes >= 2 && x.calls >= 20, `${what}: ${x.passes} passes, ${x.calls} aligner calls`);
  }
  // Prior 0.9 starts 10 % short and the first refresh puts the lock where the gyro puts it, 3.5 % short.
  const first = sweep[0].tracker.lockRefreshes[0];
  assert.ok(first.toF !== null && first.toF > first.fromF * 1.02, `the first refresh at prior 0.9 moves the lock up: ${first.fromF} to ${first.toF}`);
});

test('refreshLock false is the old behaviour: no refresh is made, and a prior of 0.95 does not close by image', () => {
  const r = ring(0.95, { makeTracker: noRefresh });
  assert.equal(r.tracker.lockRefreshes.length, 0);
  assert.equal(r.tracker.loop.method, null);
  assert.equal(r.tracker.loop.closed, false);
});

// ---- 2. The refresh does not stall a frame -------------------------------------------------------------------------------------

/** Counts the aligner calls the refresh and the solve make in each pump. */
class CountingTracker extends Tracker {
  perTick: number[] = [];
  private calls = 0;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult { this.calls++; return super.measureEdge(ref, kf, f); }
  override pump(maxSlices: number): number {
    this.calls = 0;
    const left = super.pump(maxSlices);
    this.perTick.push(this.calls);
    return left;
  }
}

test('a refresh runs in the pump, at most REFRESH_CALLS_PER_TICK aligner calls a tick, over many ticks, and writes nothing until it settles', () => {
  const r = ring(1.0, { makeTracker: o => new CountingTracker(o) }), t = r.tracker as CountingTracker;
  const busy = t.perTick.filter(n => n > 0);
  assert.equal(Math.max(...t.perTick), REFRESH_CALLS_PER_TICK, 'the bound is the one in use');
  assert.ok(REFRESH_CALLS_PER_TICK > SOLVE_CALLS_PER_TICK, 'a refresh is hurried more than the closure solve (tracker.ts has the measurement)');
  assert.ok(busy.length >= 80, `${busy.length} ticks carried the refreshes and the solve`);
  const calls = t.lockRefreshes.reduce((n, x) => n + x.calls, 0);
  assert.ok(calls >= 100 && calls <= 300, `${calls} aligner calls over ${t.lockRefreshes.length} refreshes`);
  // In flight, the chain is what the commits made it: stop the ring at the first tick of the first refresh and compare with a ring that never refreshes.
  const mid = ring(1.0, { until: x => x.refreshing }), off = ring(1.0, { makeTracker: noRefresh, until: x => x.keyframes.length === mid.tracker.keyframes.length });
  assert.equal(mid.tracker.refreshing, true);
  assert.deepEqual(poses(mid), poses(off), 'a refresh in flight has moved no keyframe');
  assert.equal(mid.focal.fBest, off.focal.fBest, 'and not the focal');
});

// ---- 3. A refresh that cannot settle leaves everything as it was ----------------------------------------------------------------

/** A tracker whose re-measure ignores the focal it is asked for, so that the residual does not move with it and the passes walk away from the lock. */
class IgnoresFocal extends Tracker {
  private f0 = 0;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, _f: number): AlignResult {
    if (this.f0 === 0) this.f0 = _f;
    return super.measureEdge(ref, kf, this.f0);
  }
}

test('a refresh that does not converge writes nothing: the lock, every pose and the raster are exactly what a ring that never refreshes has', () => {
  const r = ring(1.0, { makeTracker: o => new IgnoresFocal(o), until: t => t.lockRefreshes.length >= 1 });
  const log = r.tracker.lockRefreshes;
  assert.ok(log.length >= 1, 'the refresh ended');
  assert.ok(log[0].why === 'not-converged' || log[0].why === 'out-of-reach', `the refresh was dropped: ${log[0].why}`);
  assert.equal(log[0].toF, null);
  const off = ring(1.0, { makeTracker: noRefresh, until: t => t.keyframes.length === r.tracker.keyframes.length });
  assert.deepEqual(poses(r), poses(off), 'no pose moved');
  assert.equal(r.focal.fBest, off.focal.fBest, 'the lock is the lock');
  assert.equal(r.focal.fMeasure, off.focal.fMeasure);
  assert.equal(r.clears, off.clears, 'nothing was repainted');
});

test('Finish drops a refresh in flight: the ring closes by gyro, the lock and the chain are what the commits made them', () => {
  const r = ring(1.0, { until: t => t.refreshing });
  assert.equal(r.tracker.refreshing, true, 'the ring stopped with a refresh in flight');
  const before = poses(r), f = r.focal.fBest;
  r.tracker.closeAtFinish();
  assert.equal(r.tracker.refreshing, false);
  assert.deepEqual(poses(r), before);
  assert.equal(r.focal.fBest, f);
  assert.equal(r.focal.state, 'locked');
});

// ---- 4. A lock that comes late --------------------------------------------------------------------------------------------------

/** A focal that collects ratios only from its n-th `addRatio` call on, so that the lock comes late in the ring. */
class LateLock extends SpyFocal {
  private seen = 0;
  override addRatio(imgYawDeg: number, gyroYawDeg: number): 'collecting' | 'locked-now' | 'locked' {
    return ++this.seen < 40 ? 'collecting' : super.addRatio(imgYawDeg, gyroYawDeg);
  }
}

test('a lock that comes late is refreshed once for the turns it is already past, not once for each', () => {
  const r = ring(1.0, { makeFocal: p => new LateLock({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }) });
  const log = r.tracker.lockRefreshes, lockTurn = log.length ? log[0].turnedDeg : 0;
  assert.ok(r.lock !== null && lockTurn > 180, `the lock came at keyframe ${r.lock?.kf}, and the first refresh began at ${lockTurn} degrees`);
  assert.ok(log.length <= 2, `${log.length} refreshes (${log.map(x => x.turnedDeg.toFixed(0)).join(', ')}): the thresholds 90 and 180 were already past at the lock`);
  assert.equal(r.tracker.loop.method, 'image');
});

// ---- 5. The estimator's refocus ----------------------------------------------------------------------------------------------------

const locked = (): FocalEstimator => {
  const f = new FocalEstimator({ fNorm: 1.2, source: 'default', sdPct: PRIOR_SD_PCT });
  for (let i = 0; i < 5; i++) f.addRatio(10, 10);
  return f;
};

test('refocus replaces a locked focal and `closeLoop` works from it: the same ring gives the refocused value, not the old lock', () => {
  const f = locked(), sd = f.sdPct;
  f.refocus(1.15);
  assert.equal(f.fBest, 1.15);
  assert.equal(f.fMeasure, 1.15);
  assert.equal(f.state, 'locked');
  assert.equal(f.sdPct, sd, 'the lock\'s sd is kept');
  const closed = f.closeLoop(360, 0, 360);   // a ring that turned exactly as the focal says: the focal does not move
  assert.equal(closed.fNorm, 1.15, 'closeLoop starts from the refocused lock');
});

test('refocus refuses what is not a refresh: a focal not yet locked, a closed one, and a value that is not finite, positive or within the factor of the lock', () => {
  const prior = new FocalEstimator({ fNorm: 1.2, source: 'default', sdPct: PRIOR_SD_PCT });
  assert.throws(() => prior.refocus(1.2), RangeError, 'before the lock');
  const f = locked();
  for (const bad of [NaN, Infinity, 0, -1, 1.2 / REFOCUS_MAX_FACTOR * 0.99, 1.2 * REFOCUS_MAX_FACTOR * 1.01]) assert.throws(() => f.refocus(bad), RangeError, String(bad));
  assert.equal(f.fBest, 1.2, 'a refused refocus changes nothing');
  f.refocus(1.2 * REFOCUS_MAX_FACTOR * 0.99);
  f.closeLoop(360, 0, 360);
  assert.throws(() => f.refocus(1.2), RangeError, 'after the closure');
});

console.log(`lockRefresh.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
