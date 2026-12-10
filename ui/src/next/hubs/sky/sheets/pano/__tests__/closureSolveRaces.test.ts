// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.2 (#1344, ruling H14): what the ring is while the closure solve is in flight, the exact withdrawal of the provisional closure when the
// solve is dropped, and the two races (Finish pressed during the solve, a keyframe committed during it). Each ends in one of two states only:
// SETTLED (the refined closure replaces the provisional one, the ring closed by image, `why` null) or DROPPED (closed by gyro with a reason, and
// the tracker is the unclosed chain exactly: every part of the chain has the value it had before the closure was applied). The measured closure
// itself is in closureSolve.test.ts.
//
// At the closing commit the first pass's own result is applied to the chain as a PROVISIONAL closure, so that the live overlay is corrected at the
// closing frame as it was before the solve existed; the solve then refines on private copies. In flight the ring is open (`loop.closed` false,
// `closing` true), the chain, the overlay and the raster carry the provisional correction, and `focal.state` reads 'closed' at its focal.
//
// "Exactly what it was" is checked part by part against a snapshot taken by the tracker under test just before the closure was applied (the last
// closure read made before the solve began): every keyframe's pose, class, gains and sigma, every link's edge with its rotation, the focal it was
// read at and its weight, the edge list, the yaw of C, the estimator's focal, sd and state, the loop's residuals and match, the closure record, and
// (where no keyframe is committed meanwhile) the template cache. A solve that cannot settle is made with a tracker whose re-measured edges drift
// more at every pass.
//
// Mutants this file must catch, each applied to a byte backup of tracker.ts and found red (the report has the assertion): the drop not restoring
// one part of the snapshot, one mutant per part (poses, classes, gains, sigmas, yaws of C, edges, edge rotations, edge focals, weights, edge list,
// estimator, template cache, repaint); the drop keeping the provisional closure; the provisional closure not applied; the settled closure applied
// on top of the provisional chain without restoring first; a keyframe committed in flight lost or doubled by the drop; the convergence check
// removed (a perturbed chain published as an image closure).
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { DEG } from '../../photosphereGeometry';
import { PRIOR_SD_PCT } from '../focal';
import { expSO3, qmul } from '../rotation';
import { Tracker } from '../tracker';
import type { AlignResult, Edge, Keyframe, Quat } from '../types';
import { SG, SpyFocal, lockedAt, noRefresh, run, worstYawError, yawError } from './synth/closureRig';
import type { Run } from './synth/closureRig';

let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** Everything a closure writes to, as references and copies. */
function snapshotOf(t: Tracker) {
  const p = t as unknown as {
    kfs: Keyframe[]; links: { edge: Edge | null; fMeas: number; wYaw: number | null }[]; edgeList: Edge[]; cYaw: number[];
    tplCache: unknown; queue: number[]; closure: unknown; focal: { fMeasure: number; fBest: number; state: string; sdPct: number };
  };
  return {
    last: p.kfs.length - 1, kfCount: p.kfs.length,
    poses: p.kfs.map(k => k.pose), cls: p.kfs.map(k => k.cls), gains: p.kfs.map(k => [...k.gainRGB]), sigma: p.kfs.map(k => k.sigmaDeg),
    edges: p.links.map(l => l.edge), qBA: p.links.map(l => (l.edge ? l.edge.qBA : null)), fMeas: p.links.map(l => l.fMeas), wYaw: p.links.map(l => l.wYaw),
    edgeList: p.edgeList.slice(), cYaw: p.cYaw.slice(), tpl: p.tplCache, pending: p.queue.length, closure: p.closure,
    focal: [p.focal.fMeasure, p.focal.fBest, p.focal.state, p.focal.sdPct],
    loop: { preDeg: t.loop.preDeg, postDeg: t.loop.postDeg, match: t.loop.match },   // closed and method are what a dropped solve legitimately changes
  };
}
type Snap = ReturnType<typeof snapshotOf>;

/** The tracker now is the snapshot, for keyframes 0..last, part by part. `cache` adds the template cache, which a commit refills. */
function assertRestored(before: Snap, after: Snap, cache: boolean, what: string) {
  for (let i = 0; i <= before.last; i++) {
    assert.ok(after.poses[i] === before.poses[i], `${what}: the pose of keyframe ${i}`);
    assert.equal(after.cls[i], before.cls[i], `${what}: the class of keyframe ${i}`);
    assert.deepEqual(after.gains[i], before.gains[i], `${what}: the gains of keyframe ${i}`);
    assert.equal(after.sigma[i], before.sigma[i], `${what}: the sigma of keyframe ${i}`);
    assert.ok(after.edges[i] === before.edges[i], `${what}: the edge into keyframe ${i}`);
    assert.ok(after.qBA[i] === before.qBA[i], `${what}: the rotation of the edge into keyframe ${i}`);
    assert.equal(after.fMeas[i], before.fMeas[i], `${what}: the focal the edge into keyframe ${i} was read at`);
    assert.equal(after.wYaw[i], before.wYaw[i], `${what}: the weight of keyframe ${i}`);
    assert.equal(after.cYaw[i], before.cYaw[i], `${what}: the yaw of C at keyframe ${i}`);
  }
  before.edgeList.forEach((e, i) => assert.ok(after.edgeList[i] === e, `${what}: edge ${i} of the edge list`));
  assert.deepEqual(after.focal, before.focal, `${what}: the estimator's focal, sd and state`);
  assert.equal(after.closure, before.closure, `${what}: the closure record`);
  assert.deepEqual(after.loop, before.loop, `${what}: the loop's residuals and match`);
  if (cache) assert.ok(after.tpl === before.tpl, `${what}: the template cache`);
}

/** A tracker that keeps the snapshot of the last closure read made before a solve began (the closure it is about to apply is on top of it). */
class Watching extends Tracker {
  pre: Snap | null = null;
  protected override readClosure(a: Keyframe, b: Keyframe, f: number, seed: Quat): AlignResult | null {
    if (!this.closing) this.pre = snapshotOf(this);
    return super.readClosure(a, b, f, seed);
  }
}
/** A tracker whose re-measured edges read 0.02 degrees of yaw too much on one pass and as much too little on the next: the ring residual swings
 *  by 1.5 degrees (four times the tolerance) from pass to pass and the solve cannot settle in its passes. A larger bias breaks the match instead
 *  (the solve is then dropped for 'no-match'), which is another way of ending in the same state. */
class Drifting extends Watching {
  private lastF = 0;
  private pass = 0;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    const r = super.measureEdge(ref, kf, f);
    if (!r.ok) return r;
    if (f !== this.lastF) { this.lastF = f; this.pass++; }
    return { ...r, qBA: qmul(r.qBA, expSO3([0, (this.pass % 2 ? 1 : -1) * 0.02 * DEG, 0])) as Quat };
  }
}
const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];
// Every ring here runs with the lock refresh off (`noRefresh`, #1201 stage 2b, as the closure siblings do): what these cases grade is the closure
// solve in flight, its drop and the two races, none of which involve the refresh (it starts no later than REFRESH_UNTIL_DEG, before the closing
// commit). With it on, each ring costs three more refresh solves of REFRESH_CALLS_PER_TICK aligner calls a tick, and this file ran past the 60 s
// per-file limit on the slower Linux runner. The sweep in lockRefresh.test.ts runs the refresh.
const real = (extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({
  priorScale: 1.0, frameGain: EXPOSURE, makeTracker: noRefresh, makeFocal: p => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }), ...extra,
});
const level = (extra: Partial<Parameters<typeof run>[0]> = {}): Run => run({
  priorScale: 1 / (1 + SG), pan: { pitchDeg: 0 }, makeTracker: noRefresh, makeFocal: p => lockedAt(new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT })), ...extra,
});
const watching = (o: ConstructorParameters<typeof Tracker>[0]) => new Watching({ ...o, refreshLock: false });
const drifting = (o: ConstructorParameters<typeof Tracker>[0]) => new Drifting({ ...o, refreshLock: false });
const inFlight = (t: Tracker) => t.closing;
/** Pump with no frames until the solve has ended (no keyframe is committed meanwhile). */
const runOut = (t: Tracker) => { for (let guard = 0; t.closing && guard < 2000; guard++) t.pump(30); };
const newest = (r: Run) => r.tracker.keyframes[r.tracker.keyframes.length - 1];

// ---- 1. In flight: the provisional closure is on the chain, and nothing moves between ticks -------------------------------------------

test('in flight the ring is open and the chain carries the provisional closure: the closing keyframe within 0.3 degrees of the truth where it was 9', () => {
  // Measured at the closing commit (prior 1.00): the closing keyframe's yaw error -0.043 degrees against 9.045 before the closure was applied, the worst
  // keyframe 0.498 (the pre-lock keyframes the closure cannot see; ring pitch bound 0.6), the estimator 'closed' at the provisional focal, 75 slices pending.
  const r = real({ makeTracker: watching, until: inFlight }), t = r.tracker as Watching, kf = newest(r);
  assert.equal(t.closing, true, 'the run stopped with the solve in flight');
  assert.equal(t.loop.closed, false);
  assert.equal(t.loop.method, null);
  assert.equal(t.closureFocal, null, 'the closure record is the settled one\'s');
  assert.equal(r.focal.state, 'closed', 'the estimator holds the provisional focal');
  assert.ok(Math.abs(yawError(r, kf.pose, kf)) < 0.3, `the closing keyframe is ${yawError(r, kf.pose, kf)} degrees off`);
  assert.ok(Math.abs(yawError(r, r.firstPose[kf.id], kf)) > 5, 'it was 9 degrees off before the closure was applied');
  assert.ok(worstYawError(r) < 0.6, `worst keyframe error ${worstYawError(r)}`);
  assert.equal(t.pendingSlices, kf.id + 1, 'the whole ring is queued for the repaint of the provisional closure');
});

test('in flight the provisional chain does not move between ticks: not the chain, the focal, the cache or the loop record', () => {
  const r = real({ until: inFlight }), t = r.tracker;
  assert.equal(t.closing, true);
  for (let i = 0; i < 3; i++) t.pump(30);   // drain the repaint of the provisional closure
  assert.equal(t.pendingSlices, 0);
  const before = snapshotOf(t);
  for (let i = 0; i < 4; i++) t.pump(30);   // eight aligner calls, edges re-measured at a candidate focal
  assert.equal(t.closing, true, 'still in flight: a solve is some 150 calls');
  const after = snapshotOf(t);
  assertRestored(before, after, true, 'after four ticks');
  assert.equal(after.edgeList.length, before.edgeList.length, 'the edge list');
  assert.equal(t.pendingSlices, 0);
});

// ---- 2. Finish during the solve ----------------------------------------------------------------------------------------------------------

test('Finish during a solve completes it on the spot: settled, the same closed focal as the unhurried ring, one closure edge, the closing keyframe the one the solve began at', () => {
  const r = real({ until: inFlight }), t = r.tracker, began = t.keyframes.length - 1;
  assert.equal(t.closing, true);
  t.closeAtFinish();
  assert.equal(t.closing, false, 'no solve left in flight');
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'image');
  assert.equal(t.loop.why, null);
  assert.equal(t.loop.match?.late, began, 'the closing keyframe is the one the match was read at');
  assert.equal(t.edges.filter(e => e.kind === 'closure').length, 1, 'the provisional closure\'s edge is not left beside the settled one');
  const unhurried = real();
  assert.equal(unhurried.tracker.loop.method, 'image');
  assert.equal(r.focal.fBest, unhurried.focal.fBest, 'the focal a Finish-completed solve adopts is the one the pumped solve adopts');
  assert.equal(r.focal.fMeasure, r.focal.fBest);
});

test('Finish during a solve that cannot settle withdraws the provisional closure: closed by gyro with the reason, every part of the chain exactly what it was', () => {
  const r = real({ makeTracker: drifting, until: inFlight }), t = r.tracker as Drifting;
  assert.equal(t.closing, true);
  const pre = t.pre as Snap, provisional = snapshotOf(t);
  assert.ok(provisional.poses[pre.last] !== pre.poses[pre.last], 'the provisional closure had moved the chain');
  t.closeAtFinish();
  assert.equal(t.closing, false);
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'gyro');
  assert.equal(t.loop.why, 'not-converged');
  assert.equal(r.focal.state, 'locked', 'the focal published is the lock\'s');
  assertRestored(pre, snapshotOf(t), true, 'after Finish dropped the solve');
  assert.equal(t.edges.filter(e => e.kind === 'closure').length, 0, 'no closure edge');
  assert.equal(t.pendingSlices, pre.kfCount, 'the ring is queued to repaint from the restored poses');
});

// ---- 3. A drop, with no keyframe committed meanwhile --------------------------------------------------------------------------------------

test('a solve that cannot settle is dropped: the provisional closure is withdrawn, the chain, edges, focal and cache are exactly what they were, the ring repaints from them', () => {
  const r = real({ makeTracker: drifting, until: inFlight }), t = r.tracker as Drifting;
  const pre = t.pre as Snap;
  runOut(t);
  assert.equal(t.closing, false);
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'gyro');
  assert.equal(t.loop.why, 'not-converged');
  assert.equal(t.keyframes.length, pre.kfCount, 'no keyframe was committed');
  assert.equal(r.focal.state, 'locked');
  assertRestored(pre, snapshotOf(t), true, 'after the drop');
  assert.equal(t.edges.filter(e => e.kind === 'closure').length, 0, 'no closure edge');
  assert.equal(t.closureFocal, null);
  assert.equal(t.pendingSlices, pre.kfCount, 'the raster was cleared and every keyframe queued to repaint from the restored poses');
  const kf = newest(r);
  assert.ok(Math.abs(yawError(r, kf.pose, kf)) > 5, 'the newest keyframe is back on the unclosed chain, 9 degrees off');
});

test('a drop writes the snapshot back over every part, whatever the provisional closure did to it: each part scribbled on in flight comes back', () => {
  // The provisional closure of this ring leaves some parts as they were (the classes, say); a drop that forgot one of those would pass the tests above.
  // So each part of one keyframe is overwritten while the solve is in flight, as a closure that changed it would, and the drop must put the old value back.
  const r = real({ makeTracker: drifting, until: inFlight }), t = r.tracker as Drifting;
  const pre = t.pre as Snap, p = t as unknown as {
    kfs: Keyframe[]; links: { edge: Edge | null; fMeas: number; wYaw: number | null }[]; edgeList: Edge[]; cYaw: number[]; tplCache: unknown;
  };
  const id = 5, kf = p.kfs[id], L = p.links[id];
  kf.cls = kf.cls === 'aligned' ? 'sensor' : 'aligned'; kf.gainRGB = [kf.gainRGB[0] * 1.1, kf.gainRGB[1], kf.gainRGB[2]]; kf.sigmaDeg += 0.1; p.cYaw[id] += 1;
  L.fMeas *= 1.01; L.wYaw = (L.wYaw ?? 0.5) + 0.1;
  if (L.edge) L.edge.qBA = [L.edge.qBA[0], L.edge.qBA[1], L.edge.qBA[2], L.edge.qBA[3]] as unknown as Quat;   // a new array, as `reintegrate` makes when it re-solves
  p.links[7].edge = null;                                  // an edge a re-fuse dropped through the gate
  p.links[9].edge = L.edge ? { ...L.edge } : null;         // another edge object in the link
  p.edgeList.length = 0;
  p.tplCache = { id: -1, f: 0, tpl: null };
  runOut(t);
  assert.equal(t.loop.why, 'not-converged');
  assertRestored(pre, snapshotOf(t), true, 'after the drop');
});

// ---- 4. A keyframe committed while the solve runs ----------------------------------------------------------------------------------------

test('a keyframe committed while the solve runs is chained after the closing keyframe and the ring ends settled, within 0.1 degrees of the truth', () => {
  // Measured on the level ring: the closing keyframe is 83, the solve began with 84 keyframes and the ring ends with 86; worst keyframe error below 0.1.
  const r = level({ makeTracker: watching }), t = r.tracker as Watching, startedWith = (t.pre as Snap).kfCount;
  assert.equal(t.closing, false);
  assert.equal(t.loop.method, 'image');
  assert.equal(t.loop.why, null);
  const late = t.loop.match?.late as number;
  assert.equal(startedWith, late + 1, 'the solve began at the closing keyframe');
  assert.ok(t.keyframes.length > startedWith, `${t.keyframes.length - startedWith} keyframe(s) committed during the solve`);
  assert.ok(worstYawError(r) < 0.1, `worst keyframe yaw error ${worstYawError(r)}`);
  for (let id = late + 1; id < t.keyframes.length; id++) {
    assert.ok(Math.abs(yawError(r, t.keyframes[id].pose, t.keyframes[id])) < 0.1, `keyframe ${id}, committed during the solve, sits on the truth`);
  }
  assert.equal(t.edges.filter(e => e.kind === 'closure').length, 1, 'one closure edge');
  assert.equal(t.pendingSlices, 0, 'the repaint, which queued every keyframe at adoption, drained');
});

test('a drop with keyframes committed meanwhile keeps each of them once and re-attached to the restored chain, and restores the keyframes before them exactly', () => {
  const r = level({ makeTracker: drifting }), t = r.tracker as Drifting;
  const pre = t.pre as Snap;
  assert.equal(t.closing, false);
  assert.equal(t.loop.method, 'gyro');
  assert.equal(t.loop.why, 'not-converged');
  const n = t.keyframes.length;
  assert.ok(n > pre.kfCount, `${n - pre.kfCount} keyframe(s) committed during the solve`);
  assert.equal(r.focal.state, 'locked');
  assertRestored(pre, snapshotOf(t), false, 'after the drop');
  assert.equal(t.edges.filter(e => e.kind === 'closure').length, 0);
  t.keyframes.forEach((k, i) => assert.equal(k.id, i, 'the keyframes are contiguous and unique'));
  const links = (t as unknown as { links: { edge: Edge | null }[] }).links, list = t.edges;
  for (let id = pre.kfCount; id < n; id++) {
    const e = links[id].edge;
    if (e) assert.equal(list.filter(x => x === e).length, 1, `the edge into keyframe ${id} is in the edge list once`);
    // Placed on the restored chain: as far from the truth as the closing keyframe is (the chain is the unclosed one), not on the provisional chain's.
    const kf = t.keyframes[id], base = t.keyframes[pre.last];
    assert.ok(Math.abs(yawError(r, kf.pose, kf) - yawError(r, base.pose, base)) < 1.5, `keyframe ${id}: ${yawError(r, kf.pose, kf)} against the closing keyframe's ${yawError(r, base.pose, base)}`);
  }
  assert.equal(t.pendingSlices, 0, 'the repaint the drop queued for every keyframe, those committed meanwhile included, drained');
});

console.log(`closureSolveRaces.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
