// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// #1492: a WIDE obstruction that reaches the top of the photo leans out of view beside its Tall run. The simulator's chart yard roof is hidden above the
// coverage top for 6 to 21.5 degrees past the last Tall column, and a Measured bin there reads the wall under it as the horizon: 64 degrees below the truth
// in `chartyard-arcpan1-075-41`. `hedgeProfile` therefore closes (Low, 90, the traced altitude as the suggestion) every Measured bin within TALL_LEAN_DEG of
// a Tall run at least TALL_WIDE_RUN_DEG wide, whatever its 2.5 degree strip holds. A narrower run (a trunk, a pole) keeps the 2.5 degree strip only.
//
// Mutants this file must catch, each made from a byte backup of profile.ts and restored from it (the report has the assertions):
//   * the lean mask never consulted (`blocked` starts false):                 'a Measured bin within the lean of a wide Tall run is Low ...';
//   * the width test `>` in place of `>=` (a run exactly 10 degrees wide):    'a run exactly TALL_WIDE_RUN_DEG wide leans, one bin narrower does not';
//   * the width threshold dropped to zero (every Tall run leans):             'a narrow Tall run keeps the strip and no more';
//   * the lean one bin short:                                                 'the lean is exactly TALL_LEAN_DEG on each side';
//   * no wrap at the seam:                                                    'the lean wraps at the seam';
//   * a whole-ring Tall draft not guarded (the search for a non-Tall bin):    'a ring that is Tall throughout has no flank and does not loop forever'.
import assert from 'node:assert/strict';
import { BinState, ColState, PROFILE_BINS, type HorizonDraft } from '../../types';
import { HEDGE_STRIP_DEG, TALL_LEAN_DEG, TALL_WIDE_RUN_DEG, hedgeProfile } from '../profile';

let passed = 0, failed = 0;
// A failing case is named on a `FAIL` line and the file carries on, so a mutant shows every case it turns red (the pattern of hedgeProfile.test.ts).
function test(name: string, fn: () => void) {
  try { fn(); passed++; console.log(`PASS ${name}`); }
  catch (e) { failed++; console.log(`FAIL ${name}\n  ${(e as Error).message.split(/\r?\n/)[0]}`); }
}

const BINS_PER_DEG = 2;
const wideBins = TALL_WIDE_RUN_DEG * BINS_PER_DEG;   // 20
const leanBins = TALL_LEAN_DEG * BINS_PER_DEG;       // 50

/** 720 Measured bins at the wall's altitude; the bins in [from, to) are Tall (published 90). */
function withTall(from: number, to: number, wall = 25): HorizonDraft {
  const d: HorizonDraft = {
    alt: new Float32Array(PROFILE_BINS).fill(wall), suggested: new Float32Array(PROFILE_BINS).fill(wall),
    state: new Uint8Array(PROFILE_BINS).fill(BinState.Measured), reason: new Uint8Array(PROFILE_BINS).fill(ColState.Measured),
    top: new Float32Array(PROFILE_BINS).fill(43), lowLight: false,
  };
  for (let i = from; i < to; i++) {
    const j = ((i % PROFILE_BINS) + PROFILE_BINS) % PROFILE_BINS;
    d.state[j] = BinState.Tall; d.reason[j] = ColState.Tall; d.alt[j] = 90; d.suggested[j] = wall - 2;
  }
  return d;
}
const closedBins = (d: HorizonDraft) => Array.from({ length: PROFILE_BINS }, (_, i) => i).filter(i => d.state[i] === BinState.Low);

test('the constants are the ones the simulator measured', () => {
  assert.equal(TALL_WIDE_RUN_DEG, 10);
  assert.equal(TALL_LEAN_DEG, 25);
  assert.ok(TALL_LEAN_DEG > 21.5, 'longer than the longest hidden stretch measured on chartyard-arcpan1-075-41');
  assert.ok(TALL_LEAN_DEG > HEDGE_STRIP_DEG);
});

test('a Measured bin within the lean of a wide Tall run is Low, closed at 90, with the wall beneath it as the suggestion', () => {
  const d = withTall(300, 300 + 100);
  const h = hedgeProfile(d, HEDGE_STRIP_DEG);
  for (const i of [299, 290, 250]) {
    assert.equal(h.state[i], BinState.Low, `bin ${i}`);
    assert.equal(h.reason[i], ColState.Low);
    assert.equal(h.alt[i], 90, 'published closed');
    assert.equal(h.suggested[i], 25, 'the traced wall is offered for the person to accept');
  }
  for (const i of [400, 410, 449]) assert.equal(h.state[i], BinState.Low, `bin ${i}`);
  assert.equal(h.state[320], BinState.Tall, 'the run itself is untouched');
});

test('the lean is exactly TALL_LEAN_DEG on each side', () => {
  const h = hedgeProfile(withTall(300, 400), HEDGE_STRIP_DEG);
  const closed = closedBins(h);
  assert.equal(closed.length, 2 * leanBins);
  assert.equal(closed[0], 300 - leanBins);
  assert.equal(closed[closed.length - 1], 400 + leanBins - 1);
  assert.equal(h.state[300 - leanBins - 1], BinState.Measured, 'one bin beyond the lean stays Measured');
  assert.equal(h.state[400 + leanBins], BinState.Measured);
});

test('a run exactly TALL_WIDE_RUN_DEG wide leans, one bin narrower does not', () => {
  assert.equal(closedBins(hedgeProfile(withTall(300, 300 + wideBins), HEDGE_STRIP_DEG)).length, 2 * leanBins);
  const narrow = hedgeProfile(withTall(300, 300 + wideBins - 1), HEDGE_STRIP_DEG);
  assert.equal(closedBins(narrow).length, 2 * Math.ceil(HEDGE_STRIP_DEG * BINS_PER_DEG), 'only the 2.5 degree strip');
});

test('a narrow Tall run keeps the strip and no more', () => {
  const h = hedgeProfile(withTall(300, 302), HEDGE_STRIP_DEG);
  const strip = Math.ceil(HEDGE_STRIP_DEG * BINS_PER_DEG);
  assert.deepEqual(closedBins(h), [...Array.from({ length: strip }, (_, k) => 300 - strip + k), ...Array.from({ length: strip }, (_, k) => 302 + k)]);
  assert.equal(h.state[300 - strip - 1], BinState.Measured);
});

test('the lean wraps at the seam', () => {
  const h = hedgeProfile(withTall(-60, 40), HEDGE_STRIP_DEG);   // bins 660..719 and 0..39
  assert.equal(h.state[40 + leanBins - 1], BinState.Low);
  assert.equal(h.state[40 + leanBins], BinState.Measured);
  assert.equal(h.state[PROFILE_BINS - 60 - leanBins], BinState.Low);
  assert.equal(h.state[PROFILE_BINS - 60 - leanBins - 1], BinState.Measured);
});

test('a run that straddles the seam is one run, so its width is the whole run', () => {
  const h = hedgeProfile(withTall(-12, 12), HEDGE_STRIP_DEG);   // 24 bins across the seam: wide
  assert.equal(h.state[12 + leanBins - 1], BinState.Low);
  const split = hedgeProfile(withTall(-9, 9), HEDGE_STRIP_DEG);   // 18 bins across the seam: narrow
  assert.equal(split.state[9 + 10], BinState.Measured, 'an 18 bin run is narrow whichever side of the seam its bins are numbered');
});

test('a ring that is Tall throughout has no flank and does not loop forever', () => {
  const d = withTall(0, PROFILE_BINS);
  assert.equal(hedgeProfile(d, HEDGE_STRIP_DEG), d, 'nothing to hedge, returned as it is');
});

test('a bin that is not Measured is not touched by the lean, and the draft it is given is not written', () => {
  const d = withTall(300, 400);
  d.state[280] = BinState.Unknown; d.reason[280] = ColState.UnknownContrast; d.alt[280] = 90;
  const before = JSON.stringify([Array.from(d.alt), Array.from(d.state), Array.from(d.reason), Array.from(d.suggested)]);
  const h = hedgeProfile(d, HEDGE_STRIP_DEG);
  assert.equal(h.state[280], BinState.Unknown);
  assert.equal(h.reason[280], ColState.UnknownContrast);
  assert.equal(JSON.stringify([Array.from(d.alt), Array.from(d.state), Array.from(d.reason), Array.from(d.suggested)]), before);
});

console.log(`hedgeTallLean.test: ${passed}/${passed + failed} passed`);
export const result = { passed, failed, total: passed + failed };
