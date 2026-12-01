// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.1 (#1058, #1117), B2: a dark floating sliver is vouched by the structure it belongs to. WP 11.3 refuses Measured
// to a column with a dark floating run of 6 degrees or more above its boundary and keeps the 6 degree floor, under which
// chart discs and wires live. The chart yard's roof ends in a slab 3.7 degrees tall that grows to 6.3 within one degree of
// azimuth: the columns of the sliver were published open under a roof. A run of 2 degrees or more is now refused too when
// a column within 4 degrees has a dark floating run of 6 degrees or more whose top is within 6 degrees of it: the two are
// one structure, which a disc in the sky has no neighbour of.
//
// Mutants this file must catch:
//   - B2 removed (the veto of `stepObserved` back to the 6 degree floor alone): 'the sliver of a roof is not Measured' fails;
//   - the neighbour condition removed (every dark run of 2 degrees or more vetoes): 'a lone disc stays a marking' fails;
//   - the reach widened to the whole panorama: 'a structure beyond the reach vouches for nothing' fails;
//   - SLIVER_MIN_ROWS at 1 or at 3 degrees: 'the 2 degree floor' fails;
//   - the neighbour not required to be dark and floating: the bright-run and grounded-wall tests fail;
//   - the neighbour search clamping instead of wrapping: 'the panorama is a ring' fails.
import assert from 'node:assert/strict';
import { BinState, ColState } from '../../types';
import { binProfile } from '../profile';
import { GROUND, SKY, WALL, col, extract, inSector, near, scene } from './traceScenes';

let passed = 0;
function test(name: string, fn: () => void) { fn(); passed++; console.log(`PASS ${name}`); }

const SLAB = 60, BRIGHT = 200;

/** A run floating over open sky at 44 degrees: azimuth `from` to `to` (a ring: `to` may pass 360 by being under `from`
 *  is not needed, slabs here never straddle the seam), `h0` degrees tall at `from` and `h1` at `to`, of luma `lum`. */
interface Slab { from: number; to: number; h0: number; h1: number; lum?: number }
/** Walls given as [from azimuth, to azimuth, top altitude], standing on a ground at altitude 0, and the slabs above them. */
const slabScene = (walls: [number, number, number][], slabs: Slab[]) => scene((az, alt) => {
  if (alt > 60 || alt < -10) return null;
  if (alt < 0) return { lum: GROUND };
  if (walls.some(([from, to, top]) => inSector(az, from, to) && alt < top)) return { lum: WALL };
  for (const s of slabs) {
    if (!inSector(az, s.from, s.to)) continue;
    const h = s.h0 + (s.h1 - s.h0) * (az - s.from) / (s.to - s.from);
    if (alt >= 44 && alt < 44 + h) return { lum: s.lum ?? SLAB };
  }
  return { lum: SKY };
});

/** A wall to 25 degrees in azimuth 90 to 130 and the slabs above it, as [from, to, height at from, height at to] (SLAB luma). */
const wallWithSlabs = (slabs: [number, number, number, number][]) =>
  slabScene([[90, 130, 25]], slabs.map(([from, to, h0, h1]) => ({ from, to, h0, h1 })));

/** The columns of azimuth `a` to `b`, which must all read `state`; with `alt` given they must keep that traced boundary. */
const expectColumns = (c: ReturnType<typeof extract>, a: number, b: number, state: number, alt?: number) => {
  for (let x = col(a); x < col(b); x++) {
    assert.equal(c.state[x], state, `column ${x} (az ${((x + 0.5) / 3).toFixed(1)}): state ${c.state[x]}`);
    if (alt !== undefined) near(c.alt[x], alt, 1.0, `column ${x} keeps its traced boundary:`);
  }
};

test('the sliver of a roof is not Measured: it grows from 3.7 to 8 degrees within four degrees of azimuth', () => {
  // Mutation: B2 removed. The columns of azimuth 106 to 108, where the slab is 3.7 to 5.5 degrees tall, then publish the
  //   wall top (25) under a roof; the columns where it has reached 6 degrees were already refused by WP 11.3.
  const c = extract(wallWithSlabs([[106, 110, 3.7, 8], [110, 120, 8, 8]]));
  for (let x = col(106.3); x < col(108.5); x++) {
    assert.equal(c.state[x], ColState.UnknownContrast, `column ${x} (az ${((x + 0.5) / 3).toFixed(1)})`);
    near(c.alt[x], 25, 1.0, `column ${x} keeps its traced boundary:`);
  }
  // What a vouched column becomes is pinned too: Unknown for its bin, with contrast as the reason, published closed. The traced
  //   boundary stays in `suggested` but only a Low bin offers it (`acceptSuggested`): under a roof it would be false-open.
  const draft = binProfile(c);
  for (let i = 2 * 107; i < 2 * 108; i++) {
    assert.equal(draft.state[i], BinState.Unknown, `bin ${i}`);
    assert.equal(draft.reason[i], ColState.UnknownContrast, `bin ${i}`);
    assert.equal(draft.alt[i], 90, `bin ${i} publishes closed`);
  }
  assert.equal(c.state[col(100)], ColState.Measured, 'open sky a few degrees before the slab begins');
  near(c.alt[col(100)], 25, 1.0, 'the wall top:');
});

test('a lone disc stays a marking: a 3 degree dark run with open sky on both sides', () => {
  // Mutation: the neighbour condition removed (every dark run of 2 degrees or more vetoes Measured).
  const c = extract(wallWithSlabs([[100, 104, 3, 3]]));
  for (let x = col(101); x < col(103); x++) {
    assert.equal(c.state[x], ColState.Measured, `column ${x}`);
    near(c.alt[x], 25, 1.0, `column ${x}: the wall top:`);
  }
});

test('a structure beyond the reach vouches for nothing: a 3 degree disc and a 7 degree slab 17 degrees apart', () => {
  // Mutation: the reach widened to the whole panorama. The slab at azimuth 120 to 128 is 7 degrees tall, its top 4 degrees above
  //   the disc's: close enough in altitude to vouch for it were it within 4 degrees of azimuth, 17 degrees away it is a structure
  //   with nothing to say about the disc.
  const c = extract(wallWithSlabs([[100, 104, 3, 3], [120, 128, 7, 7]]));
  for (let x = col(101); x < col(103); x++) {
    assert.equal(c.state[x], ColState.Measured, `column ${x}`);
  }
  assert.equal(c.state[col(124)], ColState.UnknownContrast, 'the slab itself is refused, as WP 11.3 left it');
});

test('a sliver whose neighbour stands at another altitude is not vouched: the tops must be within 6 degrees', () => {
  // Mutation: the top condition removed. A 3 degree disc at 44 degrees beside a 10 degree run that begins 12 degrees higher
  //   is two things.
  const c = extract(scene((az, alt) => {
    if (alt > 75 || alt < -10) return null;
    if (alt < 0) return { lum: GROUND };
    if (inSector(az, 90, 130) && alt < 25) return { lum: WALL };
    if (inSector(az, 100, 104) && alt >= 44 && alt < 47) return { lum: SLAB };
    if (inSector(az, 105, 110) && alt >= 60 && alt < 70) return { lum: SLAB };
    return { lum: SKY };
  }));
  for (let x = col(101); x < col(103); x++) assert.equal(c.state[x], ColState.Measured, `column ${x}`);
});

test('the 2 degree floor: a 1.2 degree dark run beside a full-height slab stays a marking, a 2.4 degree one is vouched', () => {
  // Mutation: SLIVER_MIN_ROWS lowered to 1 degree (the 1.2 degree run is then vouched) or raised to 3 degrees (the 2.4 degree
  //   run is not). Both runs stand 1 degree of azimuth from a 7 degree slab whose top is 5 degrees above theirs.
  // The interior columns only: a run's own edge columns read a row or two taller (the texture channel bleeds across the edge).
  expectColumns(extract(wallWithSlabs([[100, 103, 1.2, 1.2], [104, 112, 7, 7]])), 100.7, 102.5, ColState.Measured, 25);
  expectColumns(extract(wallWithSlabs([[100, 103, 2.4, 2.4], [104, 112, 7, 7]])), 100.7, 102.5, ColState.UnknownContrast, 25);
});

test('the neighbour must itself be a dark floating run: a bright run of 6 degrees or more vouches for nothing', () => {
  // Mutation: the `darkFloating` clause of `vouchedSliver` removed. `a.wide` holds every run the wide pass met, so a bright
  //   floating one (a chart stripe, a cloud edge: what `floatingBright` is for) is in it, with its top 4 degrees above the
  //   sliver's, and would vouch. The same sliver beside a DARK slab of the same size is vouched, so the scene is the rule's.
  const sliver: Slab = { from: 100, to: 104, h0: 3, h1: 3 };
  const beside = (lum: number) => slabScene([[90, 130, 25]], [sliver, { from: 104, to: 112, h0: 7, h1: 7, lum }]);
  expectColumns(extract(beside(BRIGHT)), 100.7, 103.3, ColState.Measured, 25);
  expectColumns(extract(beside(SLAB)), 100.7, 103.3, ColState.UnknownContrast, 25);
});

test('a grounded structure does not vouch either: a sliver beside a taller wall stays a marking', () => {
  // Mutation: the `darkFloating` clause of `vouchedSliver` removed. A wall that stands on the ground to 50 degrees at azimuth
  //   104 to 112 is a run that qualifies (the walk's own boundary of those columns), `a.wide` holds it, and its top is within
  //   6 degrees of the sliver's. As the rule is written a boundary is not a floating run: the sliver column stays Measured at
  //   its own wall top. (It is the rule as written, not a claim that a sliver beside a wall is open sky: the wall's own columns
  //   are Measured at their top and the planner reads them.)
  const sliver: Slab = { from: 100, to: 104, h0: 3, h1: 3 };
  const c = extract(slabScene([[90, 104, 25], [104, 112, 50]], [sliver]));
  expectColumns(c, 100.7, 103.3, ColState.Measured, 25);
  expectColumns(c, 107, 111, ColState.Measured, 50);
});

test('the panorama is a ring: a sliver in the first columns is vouched by a slab in the last ones, and the reverse', () => {
  // Mutation: the neighbour search clamps at the ends of the raster instead of wrapping. The sliver at azimuth 0.5 to 3 stands
  //   1 degree from a 7 degree slab that ends at 360 (and, in the second scene, the other way round).
  expectColumns(extract(slabScene([], [{ from: 0.5, to: 3, h0: 3, h1: 3 }, { from: 356, to: 360, h0: 7, h1: 7 }])), 1, 3, ColState.UnknownContrast);
  expectColumns(extract(slabScene([], [{ from: 357, to: 359.5, h0: 3, h1: 3 }, { from: 0, to: 4, h0: 7, h1: 7 }])), 357.5, 359.2, ColState.UnknownContrast);
});

console.log(`w16_1SliverVouched.test: ${passed}/${passed} passed`);
export const result = { passed, failed: 0, total: passed };
