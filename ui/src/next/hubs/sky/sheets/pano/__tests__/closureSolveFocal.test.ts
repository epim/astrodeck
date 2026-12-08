// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// #1420: one pass of the closure solve reads an edge at one focal. An edge the aligner refuses to re-measure keeps the stored one; the fuse (`solveFuse`)
// used to re-solve it at the pass focal for the chain while the ring sum (`solveEvaluate`) took the yaw from the stored edge's own rotation, read at
// the focal it was first read at. The ring sum decides the next focal and whether the solve has settled.
//
// Measured on the closure rig (synth/closureRig.ts, the T28 ring, 78 keyframes), the edges into keyframes 10 to 10 + n - 1 refused, closed focal
// error in percent of the truth and the worst keyframe yaw error in degrees, today / with `edgeAt`:
//   prior 1.00, n = 0:   -0.371 / -0.371 (nothing refused: equal to the bit), 0.142 / 0.142
//   prior 1.00, n = 4:   -0.224 / -0.429, worst 0.221 / 0.219
//   prior 1.00, n = 20:  +0.566 / -0.633, worst 0.384 / 0.382
//   prior 1.00, n = 40:  +2.982 / -0.826, worst 0.406 / 0.384
//   prior 1.10, n = 40:  -0.172 / -0.280, worst 0.154 / 0.150
// The stale edges moved the closed focal 3.4 points at n = 40; with the edges read at the pass focal the error stays within the aligner's own floor
// (-0.23 %, WP 11.1) plus 0.6. BOUND is the fixed value 0.826 plus a margin of 0.37 (today's 2.982 is 3.6 times the fixed one). The worst yaw error does
// not separate the two (0.406 against 0.384): YAW_BOUND is a sanity bound at the ring's own 0.3 of closureSolve.test.ts plus 0.2.
//
// Mutants this file must catch, each applied to a byte backup of tracker.ts and found red (the report has the assertion): `solveFuse` handing the
// evaluator the stored edge while it fuses the re-solved one; `edgeAt` re-solving at `fMeas`; `edgeAt` without the correspondence-count guard;
// `solveFuse` reading the live link in place of the stored copy (the equivalence test cannot see it: `resolveAt` ignores the edge's own rotation).
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { PRIOR_SD_PCT } from '../focal';
import { Tracker } from '../tracker';
import type { AlignResult, Edge, Keyframe, Quat } from '../types';
import { SpyFocal, run, worstYawError } from './synth/closureRig';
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
const errPct = (r: Run) => (r.focal.fBest / r.fTrue - 1) * 100;

/** The closure solve in flight, as the private state the tests drive by hand. */
type Solve = {
  f: number; fLock: number; last: number; measured: Map<number, Edge>;
  stored: { edge: Edge | null; fMeas: number }[]; edges: (Edge | null)[];
};
type Priv = { solve: Solve | null; links: { edge: Edge | null }[]; solveFuse(s: Solve): void; resolveAt(e: Edge, fNorm: number): Quat };

/** The ring stopped at the closing commit: the solve is created and has made no aligner call. */
function stoppedRing(): { r: Run; p: Priv; s: Solve } {
  const r = run({ priorScale: 1.0, frameGain: EXPOSURE, makeFocal, until: t => t.closing });
  const p = r.tracker as unknown as Priv;
  assert.ok(p.solve, 'the ring stopped with the solve in flight');
  return { r, p, s: p.solve };
}

/** A tracker whose aligner refuses the re-measure of the edges into keyframes `lo` to `lo + count - 1`: the solve keeps the stored edge there. */
class RefusesMany extends Tracker {
  refused = 0;
  constructor(o: ConstructorParameters<typeof Tracker>[0], private readonly lo: number, private readonly count: number) { super(o); }
  protected override measureEdge(ref: Keyframe, kf: Keyframe, f: number): AlignResult {
    const r = super.measureEdge(ref, kf, f);
    if (kf.id >= this.lo && kf.id < this.lo + this.count) { this.refused++; return { ...r, ok: false }; }
    return r;
  }
}

// ---- 1. The ring sum reads the edge the fuse used ---------------------------------------------------------------------------------------

test('a pass reads every edge it has not re-measured at the pass focal: the edge the evaluator sums is the edge the fuse used', () => {
  const { p, s } = stoppedRing();
  s.f = s.fLock * 1.03;
  s.measured = new Map();
  p.solveFuse(s);
  let checked = 0;
  for (let id = 1; id <= s.last; id++) {
    const e = s.edges[id], stored = s.stored[id].edge;
    if (e === null || stored === null || stored.corr.length < 4) continue;
    const want = p.resolveAt(stored, s.f);
    for (let c = 0; c < 4; c++) {
      assert.ok(Math.abs(e.qBA[c] - want[c]) <= 1e-12, `edge ${id}: component ${c} of the summed rotation differs from the one re-solved at the pass focal by ${Math.abs(e.qBA[c] - want[c])}`);
    }
    checked++;
  }
  assert.ok(checked >= 40, `${checked} edges checked`);
});

// ---- 2. The guard: an edge with too few correspondences cannot be re-solved ----------------------------------------------------------

test('an edge with fewer than four correspondences is read as it was read', () => {
  const { p, s } = stoppedRing();
  const k = 20, edge = s.stored[k].edge as Edge;
  assert.ok(edge, `link ${k} holds an edge`);
  s.stored[k].edge = { ...edge, corr: edge.corr.slice(0, 2) };
  const before = [...(s.stored[k].edge as Edge).qBA];
  s.f = s.fLock * 1.03;
  s.measured = new Map();
  p.solveFuse(s);
  assert.ok(s.edges[k], `link ${k}'s edge was accepted by the gate`);
  assert.equal(s.edges[k], s.stored[k].edge, 'the very stored edge object, not a re-solved copy');
  assert.deepEqual([...(s.edges[k] as Edge).qBA], before, 'its rotation is as it was read');
});

// ---- 2b. The pass reads the stored edges, whatever the links hold now --------------------------------------------------------------------

test('a pass reads the edges as the closing commit left them, whatever the links hold now', () => {
  // A provisional closure re-solves the links' edges in place and may gate one away; the pass must still fuse the stored copy (closureSolveEquivalence.test.ts).
  const { p, s } = stoppedRing();
  const k = 20, stored = s.stored[k].edge as Edge;
  assert.ok(stored, `link ${k} holds an edge`);
  p.links[k].edge = null;
  s.f = s.fLock * 1.03;
  s.measured = new Map();
  p.solveFuse(s);
  const e = s.edges[k];
  assert.ok(e, `link ${k}'s stored edge was read although its link holds none`);
  const want = p.resolveAt(stored, s.f);
  for (let c = 0; c < 4; c++) assert.ok(Math.abs(e.qBA[c] - want[c]) <= 1e-12, `component ${c} differs from the stored edge re-solved at the pass focal`);
});

// ---- 3. The closed focal with many refused re-measures ----------------------------------------------------------------------------------

test('with 40 of the re-measures refused the closed focal is nearer the truth than the stale-edge read gave', () => {
  // Measured: +2.982 % today, -0.826 % with the edges read at the pass focal (header). The yaw bound does not separate the two.
  const BOUND = 1.2, YAW_BOUND = 0.5;
  const r = run({ priorScale: 1.0, frameGain: EXPOSURE, makeFocal, makeTracker: o => new RefusesMany(o, 10, 40) });
  const t = r.tracker as RefusesMany;
  assert.ok(t.refused >= 40, `${t.refused} re-measures refused`);
  assert.equal(t.loop.method, 'image', `closed by ${t.loop.method}, why ${t.loop.why}`);
  assert.ok(Math.abs(errPct(r)) <= BOUND, `closed focal ${errPct(r).toFixed(3)} % of the truth, bound ${BOUND}`);
  assert.ok(worstYawError(r) <= YAW_BOUND, `worst keyframe yaw error ${worstYawError(r)}, bound ${YAW_BOUND}`);
});

console.log(`closureSolveFocal.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
