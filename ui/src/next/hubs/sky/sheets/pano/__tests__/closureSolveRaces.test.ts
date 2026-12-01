// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.2 (#1344): what the ring is while the closure solve is in flight, the exact rollback, and the two races (Finish pressed during
// the solve, a keyframe committed during it). Each ends in one of two states only: the solve adopted (the ring closed by image, `why`
// null) or dropped (closed by gyro with a reason, and every part of the chain exactly what it was when the solve began). The measured
// closure itself is in closureSolve.test.ts.
//
// The solve works on private copies and writes the chain only when it settles, so "exactly what it was" is checked part by part against
// a snapshot: every keyframe's pose, class, gains and sigma, every link's edge, its focal and weight, the edge list, the yaw of C, the
// estimator's focal and state, the loop record, the closure record, and (where no keyframe is committed meanwhile) the template cache
// and the repaint queue. A solve that cannot settle is made with a tracker whose re-measured edges drift more at every call.
//
// Mutants this file must catch, each applied to a byte backup of tracker.ts and found red (the report has the assertion): the solve leaking
// one part into the chain in flight, one mutant per part of the snapshot: an edge and its focal (`L.edge`, `L.fMeas`) written as measured; an
// edge appended to the edge list; a pose, a class, a sigma or a repaint scheduled after the pass's fuse; the estimator's focal moved (closeLoop
// called at the decision); the template cache filled (the edges measured through `templateFor`); the closure record set; and the convergence
// check removed (a perturbed chain published as an image closure).
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { DEG } from '../../photosphereGeometry';
import { PRIOR_SD_PCT } from '../focal';
import { expSO3, qmul } from '../rotation';
import { Tracker } from '../tracker';
import type { AlignResult, Keyframe, Quat } from '../types';
import { SG, SpyFocal, lockedAt, run, worstYawError, yawError } from './synth/closureRig';
import type { Run } from './synth/closureRig';

let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** Everything the solve could write to, as references and copies. */
function snapshotOf(t: Tracker) {
  const p = t as unknown as {
    kfs: Keyframe[]; links: { edge: unknown; fMeas: number; wYaw: number | null }[]; edgeList: unknown[]; cYaw: number[];
    tplCache: unknown; queue: number[]; closure: unknown; focal: { fMeasure: number; fBest: number; state: string; sdPct: number };
  };
  return {
    last: p.kfs.length - 1, kfCount: p.kfs.length,
    poses: p.kfs.map(k => k.pose), cls: p.kfs.map(k => k.cls), gains: p.kfs.map(k => [...k.gainRGB]), sigma: p.kfs.map(k => k.sigmaDeg),
    edges: p.links.map(l => l.edge), fMeas: p.links.map(l => l.fMeas), wYaw: p.links.map(l => l.wYaw),
    edgeList: p.edgeList.slice(), cYaw: p.cYaw.slice(), tpl: p.tplCache, pending: p.queue.length, closure: p.closure,
    focal: [p.focal.fMeasure, p.focal.fBest, p.focal.state, p.focal.sdPct],
    loop: { preDeg: t.loop.preDeg, postDeg: t.loop.postDeg, match: t.loop.match },   // closed and method are what a dropped solve legitimately changes
  };
}
type Snap = ReturnType<typeof snapshotOf>;

/** The tracker now is the snapshot, for keyframes 0..last. `strict` adds the template cache and the repaint queue, which a commit changes. */
function assertUnchanged(before: Snap, after: Snap, strict: boolean, what: string) {
  for (let i = 0; i <= before.last; i++) {
    assert.ok(after.poses[i] === before.poses[i], `${what}: the pose of keyframe ${i}`);
    assert.equal(after.cls[i], before.cls[i], `${what}: the class of keyframe ${i}`);
    assert.deepEqual(after.gains[i], before.gains[i], `${what}: the gains of keyframe ${i}`);
    assert.equal(after.sigma[i], before.sigma[i], `${what}: the sigma of keyframe ${i}`);
    assert.ok(after.edges[i] === before.edges[i], `${what}: the edge into keyframe ${i}`);
    assert.equal(after.fMeas[i], before.fMeas[i], `${what}: the focal the edge into keyframe ${i} was read at`);
    assert.equal(after.wYaw[i], before.wYaw[i], `${what}: the weight of keyframe ${i}`);
    assert.equal(after.cYaw[i], before.cYaw[i], `${what}: the yaw of C at keyframe ${i}`);
  }
  // A commit adds at most one edge; the solve adds none (its closure edge is appended only when it is adopted).
  assert.ok(after.edgeList.length >= before.edgeList.length && after.edgeList.length - before.edgeList.length <= after.kfCount - before.kfCount, `${what}: the edge list grew by ${after.edgeList.length - before.edgeList.length}`);
  before.edgeList.forEach((e, i) => assert.ok(after.edgeList[i] === e, `${what}: edge ${i} of the edge list`));
  assert.deepEqual(after.focal, before.focal, `${what}: the estimator's focal, sd and state`);
  assert.equal(after.closure, before.closure, `${what}: the closure record`);
  assert.deepEqual(after.loop, before.loop, `${what}: the loop's residuals and match`);
  if (strict) {
    assert.ok(after.tpl === before.tpl, `${what}: the template cache`);
    assert.equal(after.pending, before.pending, `${what}: the repaint queue`);
  }
}

/** A tracker whose re-measured edges read 0.02 degrees of yaw too much on one pass and as much too little on the next: the ring residual swings
 *  by 1.5 degrees (four times the tolerance) from pass to pass and the solve cannot settle in its passes. A larger bias breaks the match instead
 *  (the solve is then dropped for 'no-match'), which is another way of ending in the same state. */
class Drifting extends Tracker {
  snap: Snap | null = null;
  private lastF = 0;
  private pass = 0;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    if (this.snap === null) this.snap = snapshotOf(this);
    const r = super.measureEdge(ref, kf, f);
    if (!r.ok) return r;
    if (f !== this.lastF) { this.lastF = f; this.pass++; }
    return { ...r, qBA: qmul(r.qBA, expSO3([0, (this.pass % 2 ? 1 : -1) * 0.02 * DEG, 0])) as Quat };
  }
}
/** A tracker that notes how many keyframes there were when the solve first measured an edge. */
class Probe extends Tracker {
  startedWith = -1;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    if (this.startedWith < 0) this.startedWith = this.keyframes.length;
    return super.measureEdge(ref, kf, f);
  }
}

const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];
const real = (extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({
  priorScale: 1.0, frameGain: EXPOSURE, makeFocal: p => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }), ...extra,
});
const level = (extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({
  priorScale: 1 / (1 + SG), pan: { pitchDeg: 0 }, makeFocal: p => lockedAt(new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT })), ...extra,
});
const drifting = (o: ConstructorParameters<typeof Tracker>[0]) => new Drifting(o);
const probe = (o: ConstructorParameters<typeof Tracker>[0]) => new Probe(o);
const inFlight = (t: Tracker) => t.closing;

// ---- 1. While it is in flight the ring is open and the tracker is what the last commit left ---------------------------------------------

test('in flight the ring is open and nothing in the tracker moves: not the chain, the focal, the cache, the queue or the loop record', () => {
  const r = real({ until: inFlight }), t = r.tracker;
  assert.equal(t.closing, true, 'the run stopped with the solve in flight');
  assert.equal(t.loop.closed, false);
  assert.equal(t.loop.method, null);
  assert.equal(r.focal.state, 'locked');
  assert.equal(t.closureFocal, null);
  const before = snapshotOf(t);
  for (let i = 0; i < 4; i++) t.pump(30);   // eight aligner calls, edges re-measured at a candidate focal
  assert.equal(t.closing, true, 'still in flight: a solve is some 150 calls');
  assertUnchanged(before, snapshotOf(t), true, 'after four ticks');
});

// ---- 2. Finish during the solve ----------------------------------------------------------------------------------------------------------

test('Finish during a solve completes it on the spot: adopted, the same closed focal as the unhurried ring, the closing keyframe the one the solve began at', () => {
  const r = real({ until: inFlight }), t = r.tracker, began = t.keyframes.length - 1;
  assert.equal(t.closing, true);
  t.closeAtFinish();
  assert.equal(t.closing, false, 'no solve left in flight');
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'image');
  assert.equal(t.loop.why, null);
  assert.equal(t.loop.match?.late, began, 'the closing keyframe is the one the match was read at');
  const unhurried = real();
  assert.equal(unhurried.tracker.loop.method, 'image');
  assert.equal(r.focal.fBest, unhurried.focal.fBest, 'the focal a Finish-completed solve adopts is the one the pumped solve adopts');
  assert.equal(r.focal.fMeasure, r.focal.fBest);
});

test('Finish during a solve that cannot settle drops it: closed by gyro with the reason, and every part of the chain exactly what it was', () => {
  const r = real({ makeTracker: drifting, until: inFlight }), t = r.tracker;
  assert.equal(t.closing, true);
  const before = snapshotOf(t);
  t.closeAtFinish();
  assert.equal(t.closing, false);
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'gyro');
  assert.equal(t.loop.why, 'not-converged');
  assert.equal(r.focal.state, 'locked', 'no focal was published');
  assertUnchanged(before, snapshotOf(t), true, 'after Finish dropped the solve');
  assert.equal(t.closureFocal, null);
});

// ---- 3. A keyframe committed during the solve --------------------------------------------------------------------------------------------

test('a keyframe committed while the solve runs is chained after the closing keyframe and the ring ends adopted, within 0.1 degrees of the truth', () => {
  // Measured on the level ring: the closing keyframe is 83, the solve began with 84 keyframes and the ring ends with 85; worst keyframe error 0.023 degrees.
  const r = level({ makeTracker: probe }), t = r.tracker as Probe;
  assert.equal(t.closing, false);
  assert.equal(t.loop.method, 'image');
  assert.equal(t.loop.why, null);
  const late = t.loop.match?.late as number;
  assert.equal(t.startedWith, late + 1, 'the solve began at the closing keyframe');
  assert.ok(t.keyframes.length > t.startedWith, `${t.keyframes.length - t.startedWith} keyframe(s) committed during the solve`);
  assert.ok(worstYawError(r) < 0.1, `worst keyframe yaw error ${worstYawError(r)}`);
  for (let id = late + 1; id < t.keyframes.length; id++) {
    assert.ok(Math.abs(yawError(r, t.keyframes[id].pose, t.keyframes[id])) < 0.1, `keyframe ${id}, committed during the solve, sits on the truth`);
  }
  assert.equal(t.pendingSlices, 0, 'the repaint, which queued every keyframe at adoption, drained');
});

test('a keyframe committed while a solve that cannot settle runs is kept, and the keyframes before it are exactly what they were', () => {
  const r = level({ makeTracker: drifting }), t = r.tracker as Drifting;
  const before = t.snap as Snap;
  assert.ok(before !== null, 'the solve measured an edge');
  assert.equal(t.closing, false);
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'gyro');
  assert.equal(t.loop.why, 'not-converged');
  assert.ok(t.keyframes.length > before.last + 1, `${t.keyframes.length - before.last - 1} keyframe(s) committed during the solve`);
  assert.equal(r.focal.state, 'locked');
  assertUnchanged(before, snapshotOf(t), false, 'after the solve was dropped');
  for (let id = before.last + 1; id < t.keyframes.length; id++) {
    const link = (t as unknown as { links: { fMeas: number }[] }).links[id];
    assert.equal(link.fMeas, r.focal.fMeasure, `keyframe ${id} was read at the lock's focal and still is`);
  }
});

console.log(`closureSolveRaces.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
