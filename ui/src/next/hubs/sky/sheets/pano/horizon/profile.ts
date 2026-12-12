// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// The 720-bin profile (SPEC-v2 5.3) and the partial-scan merge (5.5, owner ruling O1).
//
// The tracer gives one altitude and one state per raster column (1080 columns, 3 per degree). The profile that
// Save works from has 720 bins of 0.5 degree, so a bin covers 1.5 columns: every bin intersects two columns, and
// every column feeds one or two bins. A bin takes the MAXIMUM altitude of the columns it intersects and the WORST
// state, so a pole narrower than a bin still fills its bin, and a bin is never more certain than its worst column.
import { horizonAltAt } from '../../../../../lib/horizonModel';
import { BinState, ColState, PROFILE_BINS } from '../types';
import type { ColumnHorizon, HorizonDraft, HorizonPoint } from '../types';

/** ColState, worst first. A bin's `reason` is the first of these found among its columns. */
export const WORST_ORDER: readonly number[] = [
  ColState.UnknownUnseen, ColState.UnknownDark, ColState.UnknownContrast, ColState.Tall, ColState.Low, ColState.Measured,
];

/** Rank of every byte value in `WORST_ORDER`; a value that is not a ColState ranks as the worst, never as Measured. */
const RANK = new Uint8Array(256);
for (let s = 0; s < 256; s++) {
  const at = WORST_ORDER.indexOf(s);
  RANK[s] = at < 0 ? 0 : at;
}

const BINS_PER_DEG = PROFILE_BINS / 360;
/** What a bin publishes when it is not Measured: blocked to the zenith. */
const BLOCKED_ALT = 90;

function binStateOf(worst: number): BinState {
  switch (worst) {
    case ColState.Measured: return BinState.Measured;
    case ColState.Low: return BinState.Low;
    case ColState.Tall: return BinState.Tall;
    default: return BinState.Unknown;      // unseen, dark and contrast; `reason` tells them apart
  }
}

/** The bin that contains `azDeg`: floor(wrap(az) * 2), 0..719. */
export function binOfAz(azDeg: number): number {
  const wrapped = ((azDeg % 360) + 360) % 360;
  return Math.min(PROFILE_BINS - 1, Math.floor(wrapped * BINS_PER_DEG));
}

/**
 * Column horizon to draft (5.3). Bin i covers [i / 2, (i + 1) / 2) degrees and so the columns from
 * floor(1.5 i) to ceil(1.5 (i + 1)) - 1. Per bin:
 *   alt        the maximum A for a Measured bin, 90 for every other state;
 *   suggested  the maximum A of the bin's columns that have one, NaN when none has;
 *   state/reason  the worst column by `WORST_ORDER`, mapped to a BinState; `reason` keeps the ColState;
 *   top        the lowest coverage top of the columns that have one, NaN when none does (nothing photographed).
 * A Measured column with no altitude cannot be measured, so it counts as unseen.
 */
export function binProfile(c: ColumnHorizon): HorizonDraft {
  const cols = c.alt.length;
  if (cols === 0 || c.state.length !== cols || c.top.length !== cols) {
    throw new RangeError(`binProfile: ${cols} altitudes, ${c.state.length} states and ${c.top.length} tops are not one column set`);
  }
  const alt = new Float32Array(PROFILE_BINS), suggested = new Float32Array(PROFILE_BINS), top = new Float32Array(PROFILE_BINS);
  const state = new Uint8Array(PROFILE_BINS), reason = new Uint8Array(PROFILE_BINS);
  for (let i = 0; i < PROFILE_BINS; i++) {
    const first = Math.floor(i * cols / PROFILE_BINS);
    const last = Math.ceil((i + 1) * cols / PROFILE_BINS) - 1;
    let amax = -Infinity, tmin = Infinity;
    let worst: number = ColState.Measured;
    for (let x = first; x <= last; x++) {
      const a = c.alt[x], t = c.top[x];
      const finite = Number.isFinite(a);
      if (finite && a > amax) amax = a;
      if (t < tmin) tmin = t;              // NaN never compares less
      let s = WORST_ORDER[RANK[c.state[x]]];
      if (s === ColState.Measured && !finite) s = ColState.UnknownUnseen;
      if (RANK[s] < RANK[worst]) worst = s;
    }
    reason[i] = worst;
    state[i] = binStateOf(worst);
    suggested[i] = amax !== -Infinity ? amax : NaN;
    alt[i] = worst === ColState.Measured ? amax : BLOCKED_ALT;
    top[i] = tmin !== Infinity ? tmin : NaN;
  }
  return { alt, suggested, state, reason, top, lowLight: c.lowLight };
}

/** The strip a Measured edge is hedged by, degrees (#1058): the scan's own stated azimuth uncertainty, `north.sigmaDeg`, which the simulator's cases
 *  put at 2.0, rounded up to 2.5 for the half-degree bins and as a floor. A scan that states a larger uncertainty hedges by that. */
export const HEDGE_STRIP_DEG = 2.5;
/** An edge is hedged only where the strip holds a boundary this much higher than the bin's own: a smaller step is inside the tolerance every
 *  measured bin is graded to anyway (the simulator's 2 degree false-open limit), and hedging it would raise the whole profile by a hair. */
export const HEDGE_RISE_DEG = 2;

/** #1492: a WIDE obstruction that reaches the top of the photo can lean out of view. Where a run of Tall bins is at least this wide (degrees), the
 *  obstruction is large enough to be a roof, a wall or a canopy and not a pole, and its edge continues above the coverage top beside the run for a
 *  stretch the picture cannot show: the simulator's chart yard roof is hidden for 6 to 21.5 degrees past the last Tall column, and a Measured bin
 *  there reads the wall beneath it as the horizon, up to 64 degrees low. A narrower run (a trunk, a pole, a single crown) is steep and stays
 *  under the 2.5 degree strip above. */
export const TALL_WIDE_RUN_DEG = 10;
/** How far, either side of a wide Tall run, a Measured bin is not trusted (degrees of azimuth): the longest hidden stretch the simulator measured
 *  (21.5 degrees from the last Measured bin to the first Tall one, `chartyard-arcpan1-075-41`) and a margin of 3.5. A bin inside it publishes Low (closed at 90) with the traced altitude as the suggestion. */
export const TALL_LEAN_DEG = 25;

/** Which bins lie within `leanDeg` of a Tall run at least `wideDeg` wide, the run itself excluded (it is not Measured). Circular. A ring that is
 *  Tall throughout has no flank. */
function tallLeanMask(d: HorizonDraft, wideDeg: number, leanDeg: number): Uint8Array | null {
  const wideBins = Math.ceil(wideDeg * BINS_PER_DEG - 1e-9), leanBins = Math.ceil(leanDeg * BINS_PER_DEG - 1e-9);
  const tall = (i: number) => d.state[(i + PROFILE_BINS) % PROFILE_BINS] === BinState.Tall;
  let start = -1;
  for (let i = 0; i < PROFILE_BINS; i++) if (!tall(i)) { start = i; break; }
  if (start < 0) return null;
  let mask: Uint8Array | null = null;
  let i = start + 1;
  const end = start + PROFILE_BINS;
  while (i < end) {
    if (!tall(i)) { i++; continue; }
    let j = i;
    while (j < end && tall(j)) j++;
    if (j - i >= wideBins) {
      mask ??= new Uint8Array(PROFILE_BINS);
      for (let k = 1; k <= leanBins; k++) {
        mask[(i - k + 2 * PROFILE_BINS) % PROFILE_BINS] = 1;
        mask[(j - 1 + k) % PROFILE_BINS] = 1;
      }
    }
    i = j;
  }
  return mask;
}

/** The strip to hedge by for a scan whose north estimate states `sigmaDeg` (null when it states none). */
export function hedgeStripDeg(sigmaDeg: number | null | undefined): number {
  return typeof sigmaDeg === 'number' && Number.isFinite(sigmaDeg) && sigmaDeg > HEDGE_STRIP_DEG ? sigmaDeg : HEDGE_STRIP_DEG;
}

/**
 * Hedge the published profile by the scan's azimuth uncertainty (#1058, ruled with the strip at its recommended width). A panorama carries the
 * stabiliser's offset, a constant lateral shift of up to 1.8 degrees in the simulator, and the tracer is right about the picture it is given:
 * beside every tall edge there is a strip where the picture shows sky and the truth is an obstruction. The scan already states its azimuth to
 * `stripDeg` (north.sigmaDeg), where the rule that decides Measured tests a sigma of a sixth of a degree with no azimuth term. So a bin is
 * published as far as the scan can place it, within `stripDeg` of azimuth either side (the nearest ceil(stripDeg x 2) bins):
 *   * a Measured bin with a Tall, Unknown or Low bin in its strip is no longer Measured: it becomes Low, blocked at 90 with the highest altitude
 *     traced in its strip as the suggestion, for the person to accept (the review list). Its `reason` is Low. The edge of a wall whose top the camera
 *     could not place is the one place a hedge cannot be a number.
 *   * #1492: a Measured bin within TALL_LEAN_DEG of a Tall run at least TALL_WIDE_RUN_DEG wide is Low in the same way, whatever its strip holds: a wide
 *     obstruction leans out of view beside the run, where the picture shows the wall beneath it as the horizon.
 *   * otherwise a Measured bin publishes the highest altitude any Measured bin in its strip publishes, when that is more than HEDGE_RISE_DEG above
 *     its own. It stays Measured: the altitude is one the camera measured, within the stated uncertainty of this azimuth, and higher is the safe direction.
 * Every decision is read from the draft as it came in, so a bin that this makes Low does not make its neighbours Low in turn. The draft is not written;
 * a draft with nothing to hedge is returned as it is. The simulator grades a hedged scan against the truth's maximum over the same strip (`hedge_deg`
 * in horizon.json).
 */
export function hedgeProfile(d: HorizonDraft, stripDeg: number): HorizonDraft {
  const w = Math.ceil(stripDeg * BINS_PER_DEG - 1e-9);
  if (!(w >= 1)) return d;
  const blocker = (i: number) => d.state[i] === BinState.Low || d.state[i] === BinState.Unknown || d.state[i] === BinState.Tall;
  let out: HorizonDraft | null = null;
  const lean = tallLeanMask(d, TALL_WIDE_RUN_DEG, TALL_LEAN_DEG);
  for (let i = 0; i < PROFILE_BINS; i++) {
    if (d.state[i] !== BinState.Measured) continue;
    let blocked = lean !== null && lean[i] === 1, rise = d.alt[i], traced = d.suggested[i];
    for (let k = -w; k <= w; k++) {
      const j = (i + k + PROFILE_BINS) % PROFILE_BINS;
      if (blocker(j)) blocked = true;
      else if (d.state[j] === BinState.Measured) {
        if (d.alt[j] > rise) rise = d.alt[j];
        if (d.suggested[j] > traced || !Number.isFinite(traced)) traced = d.suggested[j];
      }
    }
    if (blocked) {
      out ??= cloneDraft(d);
      out.state[i] = BinState.Low; out.reason[i] = ColState.Low; out.alt[i] = BLOCKED_ALT;
      out.suggested[i] = Number.isFinite(traced) ? Math.max(traced, rise) : rise;
    } else if (rise - d.alt[i] > HEDGE_RISE_DEG) {
      out ??= cloneDraft(d);
      out.alt[i] = rise;
    }
  }
  return out ?? d;
}

function cloneDraft(d: HorizonDraft): HorizonDraft {
  return { alt: d.alt.slice(), suggested: d.suggested.slice(), state: d.state.slice(), reason: d.reason.slice(), top: d.top.slice(), lowLight: d.lowLight };
}

/**
 * Owner ruling O1 (5.5): a bin that was never photographed takes the previous line instead of blocking, in state
 * Kept, with its `reason` still UnknownUnseen. The value is the highest the previous line reaches over the closed
 * bin: `horizonAltAt` at the bin's two edges, and any vertex of the previous line between them. (On a line whose
 * vertices sit on half degrees, as Save writes it, that is the larger of the two edges.)
 *
 * "Never photographed" is a bin whose worst column is unseen and none of whose columns has a coverage top. `reason`
 * is only the worst column, so it alone cannot tell a bin of unseen columns from a bin with one unseen column
 * beside a measured, dark or contrast column; `top` can, and those bins stay Unknown at 90 because part of them was
 * photographed. Dark and contrast bins always stay Unknown. With no previous line, or an empty one, `d` is returned
 * unchanged (the same object); otherwise a copy, and `d` is never written.
 */
export function mergeKept(d: HorizonDraft, previous: readonly HorizonPoint[] | null): HorizonDraft {
  if (!previous || previous.length === 0) return d;
  const line = [...previous];
  // The highest previous vertex on each closed bin: a vertex on an edge belongs to the bin on either side.
  const vertexMax = new Float64Array(PROFILE_BINS).fill(-Infinity);
  for (const p of line) {
    const x = (((p.az % 360) + 360) % 360) * BINS_PER_DEG;
    const bin = Math.floor(x);
    if (p.alt > vertexMax[bin]) vertexMax[bin] = p.alt;
    if (x === bin) {
      const left = (bin + PROFILE_BINS - 1) % PROFILE_BINS;
      if (p.alt > vertexMax[left]) vertexMax[left] = p.alt;
    }
  }
  let out: HorizonDraft | null = null;
  for (let i = 0; i < PROFILE_BINS; i++) {
    if (d.state[i] !== BinState.Unknown || d.reason[i] !== ColState.UnknownUnseen || !Number.isNaN(d.top[i])) continue;
    const v = Math.max(horizonAltAt(line, i / BINS_PER_DEG), horizonAltAt(line, (i + 1) / BINS_PER_DEG), vertexMax[i]);
    if (!Number.isFinite(v)) continue;
    out ??= cloneDraft(d);
    out.alt[i] = v;
    out.state[i] = BinState.Kept;
  }
  return out ?? d;
}
