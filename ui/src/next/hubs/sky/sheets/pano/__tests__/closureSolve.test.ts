// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.2 (#1344): the closure solve and the closure match's zncc floor (tracker.ts `startSolve` to `adoptSolve`, align.ts ACCEPT).
// The races and the exact rollback are in closureSolveRaces.test.ts.
//
// The rig is the T28 ring (synth/closureRig.ts: 2 deg/min drift, a 2 % gyro scale error, sensor noise, the real lock) with the focal
// prior swept. Before the solve the closure read its match from a chain a few degrees out and took its focal from that match: with a
// lock 3 to 7 % short the match landed in a wrong basin of the same texture (zncc 0.83 to 0.87, 10 degrees off) and the ring "closed"
// 4 % wrong (prior 0.95: -4.16 %, worst keyframe 8.75 degrees); a true match reads 0.996 to 0.999. Bounds below are the measured value plus
// a stated margin.
//
// The rings that grade the closure's reach on a lock it is given pass `refreshLock: false` (#1201 stage 2b): the refresh moves a lock into that reach, and
// is graded in lockRefresh.test.ts.
//
// Mutants this file must catch, each applied to a byte backup of the file and found red (the report has the assertion):
//   * the re-measure replaced by today's re-solve in the closure (`solveDecide` leaves `s.ids` empty): 'closes by image ... within 0.6 %'
//     finds the closed focal -1.13 % at prior 1.00;
//   * the convergence check removed (the solve adopts what it has at the pass limit, or at the first pass): the non-convergence cases of
//     closureSolveRaces.test.ts find an image closure on a perturbed chain, and 'closes by image' finds the lock's focal published;
//   * the zncc floor removed (ACCEPT.closureZnccMin back to 0.8): 'prior 0.95 does not close by image' finds the false match accepted and
//     the solve burning edge re-measures, and its refused zncc not recorded;
//   * `preDeg` taken after the solve: 'closes by image' finds it 0.05 degrees against the chain's 5.95.
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { ACCEPT } from '../align';
import { PRIOR_SD_PCT } from '../focal';
import { SOLVE_CALLS_PER_TICK, Tracker } from '../tracker';
import type { AlignResult, Keyframe, Quat, TrackerOptions } from '../types';
import { SpyFocal, run, worstYawError, yawError } from './synth/closureRig';
import type { Run } from './synth/closureRig';

// A failing case is reported and the file carries on, so a mutant shows every case it turns red (the pattern of trackerClosure.test.ts).
let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** An exposure that drifts 0.2 to 0.4 % a keyframe, per channel, as an auto-exposure does (T27's). */
const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];

/** The focal estimator with its lock forced to `pct` percent off the true focal at the moment it fires (no prior leak into the lock). The
 *  ring is read at the prior, which the rig sets to the true focal. `lockedAt` is the focal the closure works from. */
class ForcedLock extends SpyFocal {
  constructor(o: { fNorm: number; source: 'default'; sdPct: number }, private readonly pct: number) { super(o); }
  override addRatio(imgYawDeg: number, gyroYawDeg: number): 'collecting' | 'locked-now' | 'locked' {
    const r = super.addRatio(imgYawDeg, gyroYawDeg);
    if (r === 'locked-now') {
      const f = (this as unknown as { f0: number }).f0 * (1 + this.pct / 100);
      Object.assign(this as unknown as object, { measure: f, best: f, lockedAt: f });
    }
    return r;
  }
}

/** A tracker that counts the aligner calls of the closure solve per pump tick (calls made outside a pump, the match found at the commit, are not the solve's). */
class CountingTracker extends Tracker {
  measured = 0;
  perTick: number[] = [];
  private inTick = false;
  private calls = 0;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    this.measured++; this.calls++;
    return super.measureEdge(ref, kf, f);
  }
  protected override readClosure(a: Keyframe, b: Keyframe, f: number, seed: Quat): AlignResult | null {
    if (this.inTick) this.calls++;
    return super.readClosure(a, b, f, seed);
  }
  override pump(maxSlices: number): number {
    this.calls = 0; this.inTick = true;
    const left = super.pump(maxSlices);
    this.inTick = false;
    this.perTick.push(this.calls);
    return left;
  }
}
/** A counting tracker with the lock refresh off: the closure's reach on a lock it is given (the refresh, which moves the lock into that reach, is lockRefresh.test.ts's). */
const countingNoRefresh = (o: TrackerOptions) => new CountingTracker({ ...o, refreshLock: false });

const ring = (prior: number, extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({
  priorScale: prior, frameGain: EXPOSURE, makeFocal: p => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }), ...extra,
});
const forced = (pct: number, extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({
  priorScale: 1, frameGain: EXPOSURE, makeFocal: p => new ForcedLock({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }, pct), ...extra,
});
const errPct = (r: Run) => (r.focal.fBest / r.fTrue - 1) * 100;
const poses = (r: Run) => r.tracker.keyframes.map(k => k.pose);

// ---- 1. The solve closes a ring whose lock is within reach, better than the match alone -------------------------------------------

test('closes by image at priors 1.00, 1.05 and 1.10: the closed focal within 0.6 %, the worst keyframe within 0.3 degrees, preDeg the chain\'s own error', () => {
  // Measured (closureRig, priors 1.00 / 1.05 / 1.10): closed focal -0.371 / -0.368 / -0.253 % of the truth (before: -0.93 / -0.53 / -0.14, 1.00 and
  // 1.05 worse than now), worst keyframe error 0.142 / 0.138 / 0.126 degrees (before 0.50 / 0.34 / 0.43), match zncc 0.998 to 0.999. The focal bound is the
  // worst measured 0.371 plus the aligner's own -0.23 % floor (WP 11.1, alignStepScale): 0.6; the yaw bound is the worst measured 0.142 plus 0.158: 0.3.
  for (const prior of [1.0, 1.05, 1.1]) {
    const r = ring(prior), loop = r.tracker.loop;
    assert.equal(loop.closed, true, `prior ${prior}: closed`);
    assert.equal(loop.method, 'image', `prior ${prior}: by image`);
    assert.equal(loop.why, null, `prior ${prior}: nothing to explain`);
    assert.equal(r.focal.state, 'closed');
    assert.ok(Math.abs(errPct(r)) <= 0.6, `prior ${prior}: closed focal ${errPct(r).toFixed(3)} % of the truth`);
    assert.ok(worstYawError(r) < 0.3, `prior ${prior}: worst keyframe yaw error ${worstYawError(r)}`);
    assert.ok((loop.matchZncc as number) >= ACCEPT.closureZnccMin, `prior ${prior}: the match's zncc ${loop.matchZncc}`);
    assert.equal(r.focal.fMeasure, r.focal.fBest, 'later keyframes are read at the closed focal');
    // preDeg is the chain's error at the closing keyframe as the user saw it, against the settled match (taken before the solve changes the chain).
    const kf = r.tracker.keyframes[(r.closedAt as NonNullable<Run['closedAt']>).kf];
    const pre = (loop.preDeg as number[])[2], chain = yawError(r, r.firstPose[kf.id], kf);
    assert.ok(Math.abs(pre - chain) < 0.3, `prior ${prior}: preDeg ${pre} against the chain's error ${chain}`);
  }
});

// ---- 2. Beyond its reach the ring is refused, with a reason, and nothing is published -----------------------------------------------

test('prior 0.95 does not close by image: why is set, the refused match\'s zncc is recorded, no edge was re-measured, no focal is published, the chain is untouched', () => {
  // Measured: the lock is 4.99 % short, the chain ends 13.4 degrees out and the match the aligner finds is a wrong basin at zncc 0.835, 10 degrees off the truth
  // (before the floor it was accepted and closed -4.16 % with the worst keyframe 8.75 degrees out). It is refused at the floor, the later reads for lack of
  // overlap (the truth is 25 degrees from the first keyframe, overlap 0.42 against the aligner's 0.5): last reason 'no-match', best refused zncc 0.835.
  const r = ring(0.95, { makeTracker: countingNoRefresh }), t = r.tracker as CountingTracker, loop = t.loop;
  assert.equal(loop.closed, false, 'the rig does not call Finish, so no closure is recorded');
  assert.equal(loop.method, null);
  assert.equal(loop.why, 'no-match');
  assert.ok((loop.matchZncc as number) > 0.8 && (loop.matchZncc as number) < ACCEPT.closureZnccMin, `the refused match read ${loop.matchZncc}`);
  assert.equal(t.measured, 0, 'a match under the floor starts no solve: no edge was re-measured');
  assert.equal(t.closing, false);
  assert.equal(r.focal.state, 'locked');
  assert.equal(r.focal.fBest, r.focal.fMeasure, 'the lock\'s focal is still the one in use');
  assert.equal(t.closureFocal, null);
  const before = poses(r), worst = worstYawError(r);
  assert.ok(worst > 5, `the chain is the unclosed one, ${worst} degrees out at worst`);
  t.closeAtFinish();
  assert.equal(loop.closed, true);
  assert.equal(loop.method, 'gyro', 'at Finish it closes by gyro');
  assert.equal(loop.why, 'no-match', 'and says why');
  assert.deepEqual(poses(r), before, 'a gyro closure corrects nothing: the chain equals what it was');
  assert.equal(r.focal.state, 'locked');
});

test('prior 0.90 records no closure in the rig, as before: the three attempts are refused, why and the best refused zncc are recorded, at Finish it closes by gyro', () => {
  // Measured: 74 keyframes, 356.6 degrees turned, the chain 18.2 to 18.5 degrees out at each attempt (past the aligner's 12 degree reach), the best refused read at zncc 0.80.
  const r = ring(0.9, { makeTracker: countingNoRefresh }), t = r.tracker as CountingTracker, loop = t.loop;
  assert.equal(loop.closed, false);
  assert.equal(loop.method, null);
  assert.equal(loop.why, 'no-match');
  assert.ok(loop.matchZncc !== null && (loop.matchZncc as number) < ACCEPT.closureZnccMin, `best refused zncc ${loop.matchZncc}`);
  assert.equal(t.measured, 0);
  assert.equal(r.focal.fBest, r.focal.fMeasure);
  assert.ok(Math.abs(loop.unwrappedDeg) >= 350 && Math.abs(loop.unwrappedDeg) < 381.5, `${loop.unwrappedDeg} degrees turned: due, and not yet past the retry limit`);
  t.closeAtFinish();
  assert.equal(loop.method, 'gyro');
  assert.equal(loop.why, 'no-match');
});

test('a lock forced 2 % short closes by image; one forced 7 % short is refused with a reason and the lock stays the focal', () => {
  // Measured: -2 %: closed -0.346 %, worst 0.137 degrees, zncc 0.999. -7 %: the match reads 0.869 (a wrong basin 21 degrees off), refused at the floor ('low-zncc'),
  // no closure, the focal still the lock's (-7 %), the chain 19.0 degrees out at worst (before the floor: closed -7.53 % on that false match).
  const ok = forced(-2, { makeTracker: countingNoRefresh }), loop = ok.tracker.loop;
  assert.equal(loop.method, 'image');
  assert.ok(Math.abs(errPct(ok)) <= 0.6, `closed focal ${errPct(ok).toFixed(3)} %`);
  assert.ok(worstYawError(ok) < 0.3, `worst ${worstYawError(ok)}`);
  const no = forced(-7, { makeTracker: countingNoRefresh }), nl = no.tracker.loop;
  assert.equal(nl.closed, false);
  assert.equal(nl.why, 'low-zncc');
  assert.ok((nl.matchZncc as number) < ACCEPT.closureZnccMin && (nl.matchZncc as number) > 0.8, `refused zncc ${nl.matchZncc}`);
  assert.equal((no.tracker as CountingTracker).measured, 0);
  assert.equal(no.focal.state, 'locked');
  assert.equal(no.focal.fBest, no.fTrue * (1 + -7 / 100), 'the forced lock is still the focal');
});

// ---- 3. The solve does not stall a frame ---------------------------------------------------------------------------------------------

test('the solve makes at most SOLVE_CALLS_PER_TICK aligner calls in a pump, and takes many ticks', () => {
  // Measured at prior 1.00: the solve runs over tens of pump ticks with the bound reached. The bound is justified in tracker.ts from align.bench.ts (2.78 ms an edge, 0.62 reference units).
  const r = ring(1.0, { makeTracker: countingNoRefresh }), t = r.tracker as CountingTracker;
  assert.equal(t.loop.method, 'image');
  const busy = t.perTick.filter(n => n > 0);
  assert.ok(Math.max(...t.perTick) <= SOLVE_CALLS_PER_TICK, `a tick made ${Math.max(...t.perTick)} calls`);
  assert.equal(Math.max(...busy), SOLVE_CALLS_PER_TICK, 'the bound is the one in use');
  assert.ok(busy.length >= 50, `${busy.length} ticks carried the solve`);
  assert.ok(t.measured >= 100, `${t.measured} edges re-measured`);
});

console.log(`closureSolve.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
