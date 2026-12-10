// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// #1058 (ruled with the strip at its recommended width): `hedgeProfile` publishes a profile as far as the scan can place it. A panorama carries a
// constant lateral offset (the simulated stabiliser's 1.8 degrees), so beside every tall edge there is a strip where the picture shows sky and the truth
// is an obstruction. Within the scan's stated azimuth uncertainty (2.5 degrees, 5 bins) of a taller Measured edge a bin publishes the taller altitude;
// within it of a Tall, Unknown or Low bin it is Low, closed at 90 with the traced altitude as the suggestion.
//
// Mutants this file must catch, each applied to a byte backup of profile.ts and found red (the report has the assertion):
//   * the strip one bin short (`ceil(stripDeg x 2) - 1`): 'a step is hedged over exactly the strip: five bins below it';
//   * the rise test `>=` in place of `>`: 'an edge is hedged only where the strip holds a boundary more than 2 degrees higher';
//   * no wrap at the seam: 'the strip wraps at the seam';
//   * a Measured bin beside a Tall bin left Measured: 'a Measured bin within the strip of a Tall, Unknown or Low bin is Low, closed at 90, with the strip's highest traced altitude as the suggestion';
//   * a bin that became Low makes its neighbours Low in turn (decided from the output): 'a bin this makes Low does not close the bins beyond its own strip';
//   * the hedge writes its input: 'hedging writes nothing to the draft it is given'.
import assert from 'node:assert/strict';
import { BinState, ColState, PROFILE_BINS, type HorizonDraft } from '../../types';
import { HEDGE_RISE_DEG, HEDGE_STRIP_DEG, hedgeProfile, hedgeStripDeg } from '../profile';

let passed = 0, failed = 0;
// A failing case is named on a `FAIL` line and the file carries on, so a mutant shows every case it turns red (the pattern of closureSolve.test.ts).
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

/** A draft of 720 Measured bins at altitude `alt`; `edit` changes bins. */
function draftOf(alt: number, edit: (d: HorizonDraft) => void = () => {}): HorizonDraft {
  const d: HorizonDraft = {
    alt: new Float32Array(PROFILE_BINS).fill(alt), suggested: new Float32Array(PROFILE_BINS).fill(alt),
    state: new Uint8Array(PROFILE_BINS).fill(BinState.Measured), reason: new Uint8Array(PROFILE_BINS).fill(ColState.Measured),
    top: new Float32Array(PROFILE_BINS).fill(40), lowLight: false,
  };
  edit(d);
  return d;
}
const raise = (d: HorizonDraft, from: number, to: number, alt: number) => { for (let i = from; i < to; i++) { d.alt[i] = alt; d.suggested[i] = alt; } };
const binsWhere = (_d: HorizonDraft, pred: (i: number) => boolean) => Array.from({ length: PROFILE_BINS }, (_, i) => i).filter(pred);

test('the strip is the scan\'s stated uncertainty, 2.5 degrees at the least', () => {
  assert.equal(HEDGE_STRIP_DEG, 2.5);
  assert.equal(HEDGE_RISE_DEG, 2);
  assert.equal(hedgeStripDeg(2.0), 2.5, 'the simulator\'s north sigma of 2.0 hedges by 2.5');
  assert.equal(hedgeStripDeg(0.3), 2.5);
  assert.equal(hedgeStripDeg(null), 2.5);
  assert.equal(hedgeStripDeg(undefined), 2.5);
  assert.equal(hedgeStripDeg(NaN), 2.5);
  assert.equal(hedgeStripDeg(4), 4, 'a scan that states a wider uncertainty is hedged by it');
});

test('a step is hedged over exactly the strip: five bins on each side of a wall are raised, the sixth is not, and they stay Measured', () => {
  const d = draftOf(10, x => raise(x, 200, 300, 30));
  const h = hedgeProfile(d, 2.5);
  assert.deepEqual(binsWhere(h, i => h.alt[i] !== d.alt[i]), [195, 196, 197, 198, 199, 300, 301, 302, 303, 304]);
  for (const i of [195, 199, 300, 304]) { assert.equal(h.alt[i], 30); assert.equal(h.state[i], BinState.Measured); }
  assert.equal(h.alt[194], 10);
  assert.equal(h.alt[305], 10);
  assert.equal(h.alt[200], 30, 'the wall itself is untouched');
  assert.equal(h.alt[100], 10);
});

test('an edge is hedged only where the strip holds a boundary more than 2 degrees higher', () => {
  const exact = hedgeProfile(draftOf(10, x => raise(x, 200, 300, 12)), 2.5);
  assert.equal(exact.alt[199], 10, 'exactly 2 degrees higher is inside the tolerance every Measured bin is graded to');
  const over = hedgeProfile(draftOf(10, x => raise(x, 200, 300, 12.5)), 2.5);
  assert.equal(over.alt[199], 12.5);
  assert.equal(over.alt[194], 10);
});

test('the strip wraps at the seam', () => {
  const d = draftOf(10, x => raise(x, 0, 100, 30));
  const h = hedgeProfile(d, 2.5);
  assert.deepEqual(binsWhere(h, i => h.alt[i] !== d.alt[i]), [100, 101, 102, 103, 104, 715, 716, 717, 718, 719]);
  const e = draftOf(10, x => raise(x, 600, PROFILE_BINS, 30));
  const g = hedgeProfile(e, 2.5);
  assert.deepEqual(binsWhere(g, i => g.alt[i] !== e.alt[i]), [0, 1, 2, 3, 4, 595, 596, 597, 598, 599]);
});

test('a Measured bin within the strip of a Tall, Unknown or Low bin is Low, closed at 90, with the strip\'s highest traced altitude as the suggestion', () => {
  for (const blocker of [BinState.Tall, BinState.Unknown, BinState.Low]) {
    const d = draftOf(10, x => {
      x.state[300] = blocker; x.alt[300] = 90; x.suggested[300] = NaN; x.reason[300] = blocker === BinState.Tall ? ColState.Tall : ColState.UnknownDark;
      raise(x, 303, 304, 16);   // a Measured bin in the strip with a higher traced altitude
    });
    const h = hedgeProfile(d, 2.5);
    assert.deepEqual(binsWhere(h, i => h.state[i] !== d.state[i]), [295, 296, 297, 298, 299, 301, 302, 303, 304, 305], `blocker state ${blocker}`);
    for (const i of [295, 299, 301, 305]) {
      assert.equal(h.state[i], BinState.Low); assert.equal(h.alt[i], 90); assert.equal(h.reason[i], ColState.Low);
      assert.equal(h.suggested[i], i === 295 ? 10 : 16, 'the highest traced altitude within the strip of that bin (bin 303 is within five bins of 299 and of 305, not of 295)');
    }
    assert.equal(h.state[294], BinState.Measured);
    assert.equal(h.state[306], BinState.Measured);
    assert.equal(h.alt[294], 10);
  }
});

test('a bin this makes Low does not close the bins beyond its own strip', () => {
  const d = draftOf(10, x => { x.state[300] = BinState.Tall; x.alt[300] = 90; });
  const h = hedgeProfile(d, 2.5);
  assert.equal(h.state[294], BinState.Measured, 'six bins from the Tall one, beside bin 295 that became Low');
  assert.equal(h.state[306], BinState.Measured);
  assert.equal(binsWhere(h, i => h.state[i] === BinState.Low).length, 10);
});

test('a bin that is not Measured is left as it is, and a bin with a traced altitude none is a number', () => {
  const d = draftOf(10, x => { x.state[300] = BinState.Tall; x.alt[300] = 90; x.suggested[300] = NaN; x.state[299] = BinState.Unknown; x.alt[299] = 90; });
  d.suggested.fill(NaN, 296, 298);
  const h = hedgeProfile(d, 2.5);
  assert.equal(h.state[300], BinState.Tall);
  assert.equal(h.state[299], BinState.Unknown);
  assert.ok(Number.isFinite(h.suggested[297]), 'the suggestion falls back to a Measured bin\'s altitude in the strip');
  assert.equal(h.suggested[297], 10);
});

test('hedging writes nothing to the draft it is given, and a draft with nothing to hedge is returned as it is', () => {
  const d = draftOf(10, x => raise(x, 200, 300, 30));
  const before = JSON.stringify([Array.from(d.alt), Array.from(d.state), Array.from(d.reason), Array.from(d.suggested)]);
  const h = hedgeProfile(d, 2.5);
  assert.notEqual(h, d);
  assert.equal(JSON.stringify([Array.from(d.alt), Array.from(d.state), Array.from(d.reason), Array.from(d.suggested)]), before);
  const flat = draftOf(10);
  assert.equal(hedgeProfile(flat, 2.5), flat);
  assert.equal(hedgeProfile(d, 0), d, 'no strip, no hedge');
});

console.log(`hedgeProfile.test: ${passed}/${passed + failed} passed`);
export const result = { passed, failed, total: passed + failed };
