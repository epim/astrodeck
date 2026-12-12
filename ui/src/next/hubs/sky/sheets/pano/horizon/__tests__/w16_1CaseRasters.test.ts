// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.1 (#1058, #1117): the tracer on three frozen simulator panoramas, with the truth a perfect scan would publish. The
// panoramas are finished rasters of cases the repository does not rebuild in CI (fixtures/README.md); the tracer and
// `binProfile` run on them in about a third of a second each, so the counts of the scored cases are a gate that needs no
// browser. The raster has no placement sigma (the PNG does not carry it), so a flat 0.10 degree stands in for it; the
// false-open counts through this path equal the full replay's.
//
// What is pinned, per fixture, exactly: WHICH bins are false-open Measured (Measured and published more than 2 degrees under
// the truth maximum of the bin) and how many, and the counts of Measured, Low and Unknown bins. Both directions are pinned. A rule
// that reaches zero false-open by closing sky moves Measured down; a rule that lets a wall through moves false-open up; a rule that
// closes one false-open bin and opens another keeps the count and changes the list, which the message names; a vouched sliver that
// becomes Unknown instead of Low moves the pair of them. The bins that stay false-open are the ones fixtures/README.md accounts for.
//
// Mutants this file must catch:
//   - B1 removed (the step finder acting on any non-zero drop): bin 175 appears on the chart yard, 14 false-open bins to 15;
//   - B2 removed: the chart yard's false-open count moves from 14 to 17 (B1 alone) and the noeis fixture's from 1 to 4;
//   - B2's neighbour condition removed (every dark run of 2 degrees or more vetoes) and B2's reach widened to the whole
//     panorama: the chart yard's Measured count moves down, 375 to 371;
//   - WP 11.3's step test removed: the chart yard's false-open count moves up, 14 to 35.
// disk-reads: ui/src/next/hubs/sky/sheets/pano/horizon/__tests__/fixtures/chartyard-pan1-41.panorama.png
// disk-reads: ui/src/next/hubs/sky/sheets/pano/horizon/__tests__/fixtures/chartyard-pan1-41.truth720.json
// disk-reads: ui/src/next/hubs/sky/sheets/pano/horizon/__tests__/fixtures/treeline-pan1-41.panorama.png
// disk-reads: ui/src/next/hubs/sky/sheets/pano/horizon/__tests__/fixtures/treeline-pan1-41.truth720.json
// disk-reads: ui/src/next/hubs/sky/sheets/pano/horizon/__tests__/fixtures/chartyard-pan1-41-noeis.panorama.png
// disk-reads: ui/src/next/hubs/sky/sheets/pano/horizon/__tests__/fixtures/chartyard-pan1-41-noeis.truth720.json
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { decodePng } from '../../../__sim__/png';
import { BinState, PANO_H, PANO_W, type BandPanoramaLike } from '../../types';
import { tracer } from '../horizonTrace';
import { HEDGE_STRIP_DEG, binProfile, hedgeProfile } from '../profile';

let passed = 0;
function test(name: string, fn: () => void) { fn(); passed++; console.log(`PASS ${name}`); }

interface Counts { falseOpen: number; measured: number; low: number; unknown: number }
interface Result extends Counts { falseOpenBins: number[] }

/** Pinned on origin/main e430d497 plus WP 16.1 (B1 and B2). The first number of each comment is what main published before. */
const PINNED: Record<string, Counts & { bins: number[] }> = {
  // before: false-open 18 (the 14 below and 51, 175, 218, 219), Measured 380, Low 20, Unknown 30
  'chartyard-pan1-41': { bins: [48, 49, 50, 213, 214, 215, 216, 217, 583, 584, 585, 620, 621, 622], falseOpen: 14, measured: 375, low: 19, unknown: 36 },
  // before: false-open 2, Measured 692, Low 15, Unknown 10 (two Low bins, 592 and 667, are Unknown now: a vouched sliver
  //   offers no traced suggestion, which under a crown edge would have been false-open if accepted)
  'treeline-pan1-41': { bins: [591, 707], falseOpen: 2, measured: 692, low: 13, unknown: 12 },
  // before: false-open 4 (506 and 213, 214, 215), Measured 383, Low 29, Unknown 25
  'chartyard-pan1-41-noeis': { bins: [506], falseOpen: 1, measured: 379, low: 28, unknown: 30 },
};

const FIXTURES = new URL('./fixtures/', import.meta.url);

function countsOf(id: string, hedge = false): Result {
  const png = decodePng(readFileSync(new URL(`${id}.panorama.png`, FIXTURES)));
  const rgba = new Uint8ClampedArray(png.pixels);
  const rowAlt = (y: number) => 90 - y * 100 / (PANO_H - 1);
  const runs = Array.from({ length: PANO_W }, (_, x) => {
    const painted = (y: number) => rgba[(y * PANO_W + x) * 4 + 3] > 127;
    const y0 = Math.round(90 / (100 / (PANO_H - 1)));
    if (!painted(y0)) return null;
    let top = y0, bottom = y0;
    while (top > 0 && painted(top - 1)) top--;
    while (bottom < PANO_H - 1 && painted(bottom + 1)) bottom++;
    return { topAlt: rowAlt(top), bottomAlt: rowAlt(bottom) };
  });
  const pano = { rgba, sigma: new Uint8Array(PANO_W * PANO_H).fill(5), observedRun: (x: number) => runs[x] } as unknown as BandPanoramaLike;
  const traced = binProfile(tracer.extract(pano, { focalSdPct: 0.6, axisAltDeg: 23 }));
  const draft = hedge ? hedgeProfile(traced, HEDGE_STRIP_DEG) : traced;
  const truth = (JSON.parse(readFileSync(new URL(`${id}.truth720.json`, FIXTURES), 'utf8')) as { bins: number; alt: number[] }).alt;
  assert.equal(truth.length, 720);
  const out: Result = { falseOpen: 0, measured: 0, low: 0, unknown: 0, falseOpenBins: [] };
  for (let i = 0; i < 720; i++) {
    if (draft.state[i] === BinState.Measured) {
      out.measured++;
      if (truth[i] - draft.alt[i] > 2) { out.falseOpen++; out.falseOpenBins.push(i); }
    } else if (draft.state[i] === BinState.Low) out.low++;
    else if (draft.state[i] === BinState.Unknown) out.unknown++;
  }
  return out;
}

const MEANING: Record<keyof Counts, [string, string]> = {
  falseOpen: ['fewer bins are published open under a structure: a rule closed one (check Measured did not fall with it)',
    'more bins are published open under a structure, the unsafe direction: a rule let a wall, a roof or a crown through'],
  measured: ['sky was closed: a rule buys its zeros by turning Measured bins into Low or Unknown',
    'more bins are Measured: a veto was lost, or a boundary now settles somewhere it did not'],
  low: ['fewer Low bins: they became Unknown (no traced suggestion offered) or Measured', 'more Low bins: Measured or Unknown bins now carry a suggestion'],
  unknown: ['fewer Unknown bins: they became Low (a traced suggestion is offered) or Measured', 'more Unknown bins: Low or Measured bins now offer nothing'],
};

for (const id of Object.keys(PINNED)) {
  test(`${id}: false-open, Measured, Low and Unknown bins are exactly the pinned numbers`, () => {
    // Mutation: see the header; each of B1, B2, B2's neighbour condition and WP 11.3's step test moves at least one number.
    const got = countsOf(id);
    const appeared = got.falseOpenBins.filter(b => !PINNED[id].bins.includes(b));
    const gone = PINNED[id].bins.filter(b => !got.falseOpenBins.includes(b));
    assert.ok(appeared.length === 0 && gone.length === 0,
      `${id} false-open bins changed: appeared [${appeared.join(' ')}], gone [${gone.join(' ')}]. An appeared bin is published open under a `
      + 'structure, the unsafe direction: a rule let a wall, a roof or a crown through (or swapped it for one it closed). A bin that is gone '
      + 'is safer, but check Measured did not fall with it: a rule must not buy its zeros by closing sky.');
    for (const key of ['falseOpen', 'measured', 'low', 'unknown'] as (keyof Counts)[]) {
      const want: number = PINNED[id][key];
      const way = got[key] < want ? 'down' : 'up';
      assert.equal(got[key], want, `${id} ${key} is ${got[key]}, pinned ${want}: it moved ${way}, ${MEANING[key][got[key] < want ? 0 : 1]}`);
    }
  });
}

// #1058: the same three panoramas with the profile hedged by the strip the scanner publishes with (2.5 degrees): no false-open Measured bin is left on
// any of them, the 10 registration bins of the stabilised chart yard (48 to 50, 583 to 585, 620 to 622 and the roof's 213 to 217, which the strip also
// covers) and bin 506 of the stabiliser-free one (#1408) included. The price is in Measured: each bin beside a Tall, Unknown or Low bin is Low, with the
// traced altitude offered. Pinned both ways, as above: a hedge that reaches zero by closing less sky moves Measured up, one that lets a bin through moves
// false-open up. Measured by `scratchpad hedge.ts` on this tree (strip 0 is the pinned set above, 0.5 / 1 / 2 / 2.5 degrees:
// chart yard false-open 10 / 6 / 1 / 0, Measured 353 / 333 / 296 / 278; treeline 0 / 0 / 0 / 0, 664 / 637 / 587 / 563).
const HEDGED: Record<string, Counts> = {
  // #1492: 278 / 116 / 36 before the wide-Tall lean (profile.ts TALL_LEAN_DEG): the 78 bins within 25 degrees of the roof's Tall run close, and none was false-open.
  'chartyard-pan1-41': { falseOpen: 0, measured: 200, low: 194, unknown: 36 },
  'treeline-pan1-41': { falseOpen: 0, measured: 563, low: 142, unknown: 12 },
  // #1492: 272 / 135 / 30 before the lean.
  'chartyard-pan1-41-noeis': { falseOpen: 0, measured: 210, low: 197, unknown: 30 },
};
for (const id of Object.keys(HEDGED)) {
  test(`${id}, hedged by the strip: no false-open Measured bin, and the Measured, Low and Unknown counts are the pinned numbers`, () => {
    const got = countsOf(id, true);
    assert.deepEqual(got.falseOpenBins, [], `${id} hedged: bins ${got.falseOpenBins.join(' ')} are published open under a structure`);
    for (const key of ['falseOpen', 'measured', 'low', 'unknown'] as (keyof Counts)[]) {
      assert.equal(got[key], HEDGED[id][key], `${id} hedged ${key} is ${got[key]}, pinned ${HEDGED[id][key]}`);
    }
    // The hedge only closes or raises: no bin of the tracer's own profile is published lower or more open than the tracer left it.
    assert.ok(got.measured <= countsOf(id).measured, 'the hedge never opens a bin');
  });
}

console.log(`w16_1CaseRasters.test: ${passed}/${passed} passed`);
export const result = { passed, failed: 0, total: passed };
