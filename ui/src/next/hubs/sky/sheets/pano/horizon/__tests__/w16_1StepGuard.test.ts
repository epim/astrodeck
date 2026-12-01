// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.1 (#1058, #1117), B1: the step finder acts only on a step it can tell from the noise. `settleOnStep` moves a
// boundary onto "one step of at most 3 rows that carries 60 per cent of the luma drop from the sky to the surface". Where
// the surface has the sky's luma and differs only in colour (the chart yard's tan wall against a light grey sky, luma 126
// against 127 to 135) that drop is about one level, the raster's noise is two, and some row in the next 15 satisfies the
// 60 per cent test by chance: the walk had found the edge at the right row and the finder moved it 12 rows (4 degrees) down.
//
// Mutants this file must catch:
//   - the guard removed (`settleOnStep` acting on any non-zero drop): 'a wall that differs from the sky in colour only'
//     fails, the boundary lands at least 3 degrees under the wall top;
//   - the guard applied to every drop (the finder never acts): 'a real luma step still settles on the step' and 'a drop of 12
//     noise sigmas, just over the bar' fail;
//   - STEP_DROP_SIGMAS lowered to 3 (or to 1): 'a drop of 9 noise sigmas, just under the bar' fails;
//   - STEP_DROP_SIGMAS raised to 15: 'a drop of 12 noise sigmas, just over the bar' fails.
import assert from 'node:assert/strict';
import { ColState } from '../../types';
import { SKY, col, extract, gauss, inSector, near, scene } from './traceScenes';

let passed = 0;
function test(name: string, fn: () => void) { fn(); passed++; console.log(`PASS ${name}`); }

const TOP = 25;

/** A wall in azimuth 100 to 120 up to `TOP` degrees, sky over it, ground under the horizon. The wall's luma is `wallLum`,
 *  its blueness `wallBlue`; every pixel carries luma noise of sigma 2 (the raster the simulator records). */
const wallOfLuma = (wallLum: number, wallBlue: number, skyBlue = 0) => scene((az, alt, x, y) => {
  if (alt > 60 || alt < -10) return null;
  const n = 2 * gauss(x, y, 17);
  if (alt < 0) return { lum: 66 + n, blue: -13 };
  if (inSector(az, 100, 120) && alt < TOP) return { lum: wallLum + n, blue: wallBlue };
  return { lum: SKY + n, blue: skyBlue };
});

test('a wall that differs from the sky in colour only keeps the boundary where the walk noticed it', () => {
  // Mutation: the guard of `settleOnStep` removed. The finder then reads the noise of the next rows as a step and the
  //   boundary lands about 4 degrees under the wall top.
  const c = extract(wallOfLuma(SKY - 1, 40));
  for (let x = col(104); x < col(116); x++) {
    assert.equal(c.state[x], ColState.Measured, `column ${x}`);
    near(c.alt[x], TOP, 1.0, `column ${x}: the wall top, not a row under it:`);
  }
});

test('a real luma step still settles on the step', () => {
  // Mutation: the finder switched off for every drop. A wall 60 levels darker than a sky with a soft gradient on top of
  //   it is the case `settleOnStep` was written for; the guard must leave it alone.
  const c = extract(scene((az, alt, x, y) => {
    if (alt > 60 || alt < -10) return null;
    const n = 2 * gauss(x, y, 19);
    if (alt < 0) return { lum: 66 + n, blue: -13 };
    if (inSector(az, 100, 120) && alt < TOP) return { lum: SKY - 60 + n };
    if (inSector(az, 100, 120) && alt < TOP + 4) return { lum: SKY - 12 + n };   // the sky's own dimming beside the edge
    return { lum: SKY + n };
  }));
  for (let x = col(104); x < col(116); x++) {
    assert.equal(c.state[x], ColState.Measured, `column ${x}`);
    near(c.alt[x], TOP, 1.5, `column ${x}: the step under the dimming:`);
  }
});

/** The raster's own measure of this scene's luma noise (sigma 2 per pixel): 1.98 levels in every seed the sweep tried. The guard's bar is
 *  STEP_DROP_SIGMAS = 10 of them, 19.8 levels. */
const SIGMA = 1.98;

/** A colour-only wall (blueness 40) of luma SKY - `sigmas` x SIGMA up to TOP degrees in azimuth 100 to 120, luma noise sigma 2 from the
 *  seed `salt`; with `dimmed`, a 4 degree dimming of the sky over it (luma a fifth of the drop, blueness 20, between the sky's and the
 *  wall's). The scenes of the step-bar sweep (WP 16.1, scratch-16.1/step-bar-sweep.md): 'plain' and 'dimmed'. */
const colourWall = (sigmas: number, salt: number, dimmed: boolean) => scene((az, alt, x, y) => {
  if (alt > 60 || alt < -10) return null;
  const n = 2 * gauss(x, y, salt), drop = sigmas * SIGMA;
  if (alt < 0) return { lum: 66 + n, blue: -13 };
  if (inSector(az, 100, 120) && alt < TOP) return { lum: SKY - drop + n, blue: 40 };
  if (dimmed && inSector(az, 100, 120) && alt < TOP + 4) return { lum: SKY - drop / 5 + n, blue: 20 };
  return { lum: SKY + n, blue: 0 };
});

test('a drop of 9 noise sigmas, just under the bar, leaves the boundary where the walk had it', () => {
  // The sweep: in this scene (no dimming) with the finder forced on, seed 6 (salt 143) has a column 2.6 degrees LOW at 9 sigmas and 8 of
  //   8 seeds have one at 6; the walk's own top is exact in every seed and every drop. Mutation: STEP_DROP_SIGMAS lowered to 3, where
  //   the finder acts on this drop and the column lands 2.6 degrees under the wall top.
  const c = extract(colourWall(9, 143, false));
  for (let x = col(104); x < col(116); x++) {
    assert.equal(c.state[x], ColState.Measured, `column ${x}`);
    near(c.alt[x], TOP, 1.0, `column ${x}: the wall top, not a row under it:`);
  }
});

test('a drop of 12 noise sigmas, just over the bar, settles on the step under a dimming of the sky', () => {
  // The sweep: in the dimmed scene the walk's own top is 4.1 to 4.5 degrees high in every column of every seed at any drop, and the
  //   the finder, forced on at 11 sigmas and above, brings it to within 1.1 degrees in all 8 seeds, with no column low. The bar is applied to each column's
  //   own measured drop, which scatters a little around the scene's: at 10 and 11 sigmas some columns settle and some keep the walk's top,
  //   at 12 all do (seeds 0 and 6, both scenes). Mutation: the bar raised to 15 sigmas, half as much again: the finder then does not act
  //   on this drop and the boundary stays at the top of the dimming (29.1).
  const c = extract(colourWall(12, 101, true));
  for (let x = col(104); x < col(116); x++) {
    assert.equal(c.state[x], ColState.Measured, `column ${x}`);
    near(c.alt[x], TOP, 1.5, `column ${x}: the wall top, under the dimming:`);
  }
});

console.log(`w16_1StepGuard.test: ${passed}/${passed} passed`);
export const result = { passed, failed: 0, total: passed };
