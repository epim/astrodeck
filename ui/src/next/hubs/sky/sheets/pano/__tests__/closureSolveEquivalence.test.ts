// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.2 (#1344, H14, round 3): three things the other closure tests cannot see.
//   1. The provisional closure does not change what settles. The same ring is run with the real estimator (the provisional closure is applied at the
//      closing commit) and with one that offers no `snapshot`/`restore` (it cannot be withdrawn, so none is applied: the behaviour of the build before
//      H14). With no keyframe committed while the solve runs, everything the ring ends with is equal to the bit. It sees two defects that no result
//      assertion elsewhere does: the passes reading the live links, which the provisional closure re-solves and may gate in place, and the passes fusing
//      with the estimator's sd, which the provisional `closeLoop` sets to the closed ring's 0.139.
//   2. A keyframe committed while a provisional closure stands is sigma'd as a closed ring's.
//   3. `adoptSolve` when `closeLoop` refuses after the provisional closure was withdrawn: the keyframes committed since are re-attached and the raster
//      repainted, not left on the provisional paint.
//
// Mutants this file must catch, each applied to a byte backup of tracker.ts and found red (the report has the assertion): the passes reading the live
// links again (`s.stored[id]` back to `this.links[id]` in `solveStep`, `solveFuse` and the ids loop); the passes fusing with `this.focal.sdPct`; `sigmaClosed`
// without the provisional clause; the RangeError branch of `adoptSolve` without its repaint.
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { PRIOR_SD_PCT } from '../focal';
import { Tracker } from '../tracker';
import type { AlignResult, Keyframe, Quat } from '../types';
import { SG, SpyFocal, lockedAt, run, yawError } from './synth/closureRig';
import type { Run } from './synth/closureRig';

let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];
const inFlight = (t: Tracker) => t.closing;
const runOut = (t: Tracker) => { for (let guard = 0; t.closing && guard < 2000; guard++) t.pump(30); };

/** An estimator that cannot be withdrawn: no `snapshot`, no `restore`, so the tracker applies no provisional closure for it. */
function unwithdrawable(f: SpyFocal): SpyFocal {
  Object.defineProperty(f, 'snapshot', { value: undefined });
  Object.defineProperty(f, 'restore', { value: undefined });
  return f;
}
/** An estimator whose second `closeLoop` is refused, as the first (the provisional closure) was not. */
class RefusesTheSecond extends SpyFocal {
  override closeLoop(thetaImgDeg: number, thetaGyroDeg: number, trueDeg: number): { fNorm: number; gyroScale: number } {
    if (this.calls.length >= 1) {
      this.calls.push({ state: this.state, args: [thetaImgDeg, thetaGyroDeg, trueDeg], threw: 'RangeError' });
      throw new RangeError('refused');
    }
    return super.closeLoop(thetaImgDeg, thetaGyroDeg, trueDeg);
  }
}
/** A tracker whose aligner refuses the re-measure of the edges into keyframes 30 to 33: the solve keeps the stored edge there. */
class RefusesSome extends Tracker {
  refused = 0;
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    const r = super.measureEdge(ref, kf, f);
    if (kf.id >= 30 && kf.id <= 33) { this.refused++; return { ...r, ok: false }; }
    return r;
  }
}
/** A tracker that keeps the number of keyframes there were at the last closure read made before a solve began. */
class Watching extends Tracker {
  before = -1;
  protected override readClosure(a: Keyframe, b: Keyframe, f: number, seed: Quat): AlignResult | null {
    if (!this.closing) this.before = this.keyframes.length;
    return super.readClosure(a, b, f, seed);
  }
}
type Priv = {
  kfs: Keyframe[]; links: { edge: { qBA: Quat; kind: string } | null; fMeas: number }[]; edgeList: unknown[]; cYaw: number[]; queue: number[];
  sigmaFor(kf: Keyframe, bothSides?: boolean, ringSteps?: number, closed?: boolean): number;
};

/** The ring stopped at the closing commit (no keyframe is committed while the solve runs), then pumped until the solve ended. */
function stoppedRing(makeFocal: (p: number) => SpyFocal, between?: (t: Tracker) => void, makeTracker?: (o: ConstructorParameters<typeof Tracker>[0]) => Tracker): Run {
  const r = run({ priorScale: 1.0, frameGain: EXPOSURE, makeFocal, until: inFlight, makeTracker });
  if (between) between(r.tracker);
  runOut(r.tracker);
  for (let guard = 0; r.tracker.pendingSlices > 0 && guard < 100; guard++) r.tracker.pump(30);
  return r;
}
/** Everything the ring ends with, to compare exactly. */
function endState(r: Run) {
  const t = r.tracker, p = t as unknown as Priv;
  return {
    keyframes: t.keyframes.length, poses: t.keyframes.map(k => [...k.pose]), gains: t.keyframes.map(k => [...k.gainRGB]), sigmas: t.keyframes.map(k => k.sigmaDeg),
    classes: t.keyframes.map(k => k.cls), yawsOfC: [...p.cYaw], edgeRotations: p.links.map(l => (l.edge ? [...l.edge.qBA] : null)), edgeFocals: p.links.map(l => l.fMeas),
    edgeKinds: t.edges.map(e => e.kind), fBest: r.focal.fBest, fMeasure: r.focal.fMeasure, state: r.focal.state, sdPct: r.focal.sdPct,
    loop: { ...t.loop, preDeg: t.loop.preDeg && [...t.loop.preDeg] }, closure: t.closureFocal && { ...t.closureFocal },
  };
}

// ---- 1. The provisional closure does not change what settles --------------------------------------------------------------------------

test('a ring settles to the same chain, focal and records with the provisional closure as without it, to the bit', () => {
  const withIt = stoppedRing(p => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }));
  const without = stoppedRing(p => unwithdrawable(new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT })));
  assert.deepEqual((withIt.focal as SpyFocal).calls.map(c => c.state), ['locked', 'locked'], 'the provisional closure was applied: closeLoop twice');
  assert.deepEqual((without.focal as SpyFocal).calls.map(c => c.state), ['locked'], 'none was applied: closeLoop once');
  const a = endState(withIt), b = endState(without);
  assert.equal(a.loop.method, 'image');
  assert.equal(a.keyframes, b.keyframes, 'no keyframe was committed while the solve ran');
  assert.equal(a.fBest, b.fBest, 'the closed focal');
  assert.equal(a.fMeasure, b.fMeasure, 'the focal later keyframes are read at');
  assert.deepEqual(a.loop, b.loop, 'the loop record');
  assert.deepEqual(a.closure, b.closure, 'the closure record');
  assert.deepEqual(a.edgeRotations, b.edgeRotations, 'the edge rotations');
  assert.deepEqual(a.poses, b.poses, 'the poses');
  assert.deepEqual(a.gains, b.gains, 'the gains');
  assert.deepEqual(a.sigmas, b.sigmas, 'the sigmas');
  assert.deepEqual(a.classes, b.classes, 'the classes');
  assert.deepEqual(a.yawsOfC, b.yawsOfC, 'the yaws of C');
  assert.deepEqual(a, b, 'and everything else the ring ends with');
});

test('the passes read the edges as the closing commit left them, not the links the provisional closure re-solved: edges the aligner refuses are the stored ones', () => {
  // A pass uses the stored edge of every link it cannot re-measure. The provisional closure re-solves those in place and relabels them with its focal; a pass
  // that read the links would fuse the re-solved rotation where it must re-solve the stored one from its correspondences. Here the aligner refuses four
  // edges, with and without the provisional closure, and what settles must be equal to the bit.
  const refusing = (o: ConstructorParameters<typeof Tracker>[0]) => new RefusesSome(o);
  const withIt = stoppedRing(p => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }), undefined, refusing);
  const without = stoppedRing(p => unwithdrawable(new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT })), undefined, refusing);
  assert.equal((withIt.tracker as RefusesSome).refused, (without.tracker as RefusesSome).refused);
  assert.ok((withIt.tracker as RefusesSome).refused >= 4, `${(withIt.tracker as RefusesSome).refused} re-measures refused`);
  assert.equal(withIt.tracker.loop.method, 'image');
  const a = endState(withIt), b = endState(without);
  assert.equal(a.fBest, b.fBest, 'the closed focal');
  assert.deepEqual(a.edgeRotations, b.edgeRotations, 'the edge rotations');
  assert.deepEqual(a.poses, b.poses, 'the poses');
  assert.deepEqual(a, b, 'and everything else the ring ends with');
});

// ---- 2. Sigmas while a provisional closure stands -------------------------------------------------------------------------------------

test('while a provisional closure stands a keyframe\'s sigma is the closed ring\'s, which is what it is once the ring is closed', () => {
  // The sigma of a non-aligned keyframe differs with the ring's state (sg = 0.02 open, 0.00139 closed). A keyframe committed while the solve runs is
  // painted with it, and the live tracer reads that paint; main has it closed from the closing commit. The settled closure recomputes every sigma, so
  // nothing after the solve depends on it: it is the in-flight raster that does.
  const level = run({
    priorScale: 1 / (1 + SG), pan: { pitchDeg: 0 }, makeFocal: p => lockedAt(new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT })),
    makeTracker: o => new Watching(o), until: (t: Tracker) => t.closing && t.keyframes.length > (t as Watching).before,
  });
  const t = level.tracker as Watching, p = t as unknown as Priv, kf = p.kfs[p.kfs.length - 1];
  assert.equal(t.closing, true);
  assert.ok(t.keyframes.length > t.before, 'a keyframe was committed while the solve ran');
  kf.cls = 'sensor';
  const closed = p.sigmaFor(kf, false, undefined, true), open = p.sigmaFor(kf, false, undefined, false);
  assert.ok(closed < open, `a sensor keyframe is ${closed} degrees in a closed ring and ${open} in an open one`);
  assert.equal(p.sigmaFor(kf), closed, 'the default is the closed ring\'s while the provisional closure stands');
});

// ---- 3. closeLoop refused after the provisional closure was withdrawn -------------------------------------------------------------------

test('a settled closure refused by the estimator after the provisional one was withdrawn leaves the unclosed chain, repainted: closed by gyro, not-a-ring', () => {
  // Not reached with FocalEstimator (solveEvaluate has refused such numbers); a double that refuses its second closeLoop reaches it.
  const r = run({
    priorScale: 1.0, frameGain: EXPOSURE, makeFocal: p => new RefusesTheSecond({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }),
    makeTracker: o => new Watching(o), until: inFlight,
  });
  const t = r.tracker as Watching, p = t as unknown as Priv, kfCount = t.keyframes.length;
  assert.equal(t.closing, true);
  assert.equal(r.focal.state, 'closed', 'the provisional closure is on the chain');
  const provisional = p.kfs.map(k => k.pose);
  runOut(t);
  assert.equal(t.closing, false);
  assert.equal(t.loop.closed, true);
  assert.equal(t.loop.method, 'gyro');
  assert.equal(t.loop.why, 'not-a-ring');
  assert.equal(r.focal.state, 'locked', 'the focal is the lock\'s');
  assert.equal(t.edges.filter(e => e.kind === 'closure').length, 0, 'no closure edge');
  assert.ok(p.kfs.some((k, i) => k.pose !== provisional[i]), 'the poses are not the provisional ones');
  assert.equal(t.pendingSlices, kfCount, 'the raster was cleared and every keyframe queued to repaint from the restored chain');
});

test('the same refusal with keyframes committed while the solve ran: they are fused again on the restored chain, not left on the provisional one', () => {
  const r = run({
    priorScale: 1 / (1 + SG), pan: { pitchDeg: 0 }, makeFocal: p => lockedAt(new RefusesTheSecond({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT })),
    makeTracker: o => new Watching(o),
  });
  const t = r.tracker as Watching, closing = t.before - 1;
  assert.equal(t.loop.why, 'not-a-ring');
  assert.ok(t.keyframes.length > t.before, `${t.keyframes.length - t.before} keyframe(s) committed during the solve`);
  const base = yawError(r, t.keyframes[closing].pose, t.keyframes[closing]);
  assert.ok(Math.abs(base) > 3, `the closing keyframe is back on the unclosed chain, ${base} degrees off`);
  for (let id = t.before; id < t.keyframes.length; id++) {
    const e = yawError(r, t.keyframes[id].pose, t.keyframes[id]);
    assert.ok(Math.abs(e - base) < 1.5, `keyframe ${id}, committed during the solve: ${e} degrees off against the closing keyframe's ${base}`);
  }
});

console.log(`closureSolveEquivalence.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
