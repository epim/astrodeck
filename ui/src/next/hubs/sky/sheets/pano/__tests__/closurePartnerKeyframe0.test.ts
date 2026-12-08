// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// #1415: keyframe 0 is not a closure partner (tracker.ts `atRingRate`). The rule had no test: a keyframe taken at a standstill, or
// while the turn is still building, was removed from the closure's candidates by a rate test that nothing pinned, so removing the test
// left every closure file green. This file pins it on the T28 ring (synth/closureRig.ts) at a focal prior 10 % long, the `real` ring of
// trackerClosure.test.ts.
//
// Mutants this file must catch, each applied to a byte backup of tracker.ts and found red (the report has the assertion):
//   * `atRingRate` true for every keyframe (the rate test removed): 'atRingRate(0) is false';
//   * `atRingRate` true for keyframe 0 only (the rate test removed for keyframe 0 only, the mutant the issue names): the same case.
//
// disk-reads: ui/src/next/hubs/sky/sheets/__sim__/, ui/src/next/hubs/sky/sheets/pano/
// disk-reads: ui/src/next/hubs/sky/sheets/photosphereGeometry.ts
import assert from 'node:assert/strict';
import { PRIOR_SD_PCT } from '../focal';
import type { Tracker } from '../tracker';
import { SpyFocal, run } from './synth/closureRig';

// A failing case is reported and the file carries on, so a mutant shows every case it turns red (the pattern of closureSolve.test.ts).
let passed = 0, failed = 0;
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** An exposure that drifts 0.2 to 0.4 % a keyframe, per channel, as an auto-exposure does (T27's). */
const EXPOSURE = (n: number): [number, number, number] => [1 + 0.004 * n, 1 + 0.003 * n, 1 + 0.002 * n];

/** The tracker's private state this file reads: the links (each keyframe's heading rate, `omega`) and the admission rule itself. */
type Priv = { links: { omega: number | null }[]; atRingRate(id: number): boolean };

test('keyframe 0, taken at a standstill, is not among a ring\'s closure partners', () => {
  // Measured (the rig, prior 1.10, 20 deg/s): keyframe 0 has omega 0.00 deg/s against a ring median of about 20.4, the closure's partner is keyframe 1 or later.
  // The rate test is the only thing that keeps keyframe 0 out: on a ring at its own rate, keyframe 0 is the nearest candidate (#1415 measured what it would give).
  const r = run({ priorScale: 1.1, frameGain: EXPOSURE, makeFocal: p => new SpyFocal({ fNorm: p, source: 'default', sdPct: PRIOR_SD_PCT }) });
  const t = r.tracker as Tracker, p = t as unknown as Priv, loop = t.loop;
  assert.equal(loop.method, 'image', 'the ring closed by image, so there is a partner to name');
  const m = loop.match as NonNullable<typeof loop.match>;
  const own = p.links[0].omega;
  assert.ok(own === null || Math.abs(own) < 1, `keyframe 0 was taken at rest: omega ${own}`);
  assert.equal(p.atRingRate(0), false, 'atRingRate(0) is false');
  assert.equal(p.atRingRate(m.early), true, `the partner, keyframe ${m.early}, was taken at the ring's rate`);
  assert.notEqual(m.early, 0, 'keyframe 0 is not the partner');
});

console.log(`closurePartnerKeyframe0.test: ${passed}/${passed + failed} passed`);
if (failed > 0) process.exit(1);
