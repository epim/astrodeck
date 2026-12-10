// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// dialMarkerClearsLabel.test.ts - the dial's centre marker does not touch the
// selected stop's label (#1451).
//
//   Run directly:  npx tsx src/next/__tests__/dialMarkerClearsLabel.test.ts
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// THE DEFECT: `.nx-dial-marker` was a 2px vertical line from 6px to 50px of the
// 56px track, and the selected stop's label is centred on the same x, so the
// bar was drawn through the text ("Guide R|MS above").
//
// WHY THIS IS A SOURCE-READING TEST: jsdom has no layout, so it cannot measure
// a box. What the layout IS can be computed from the declarations that make
// it: the stop is a flex column, centred in a track of known height, holding a
// tick, a gap and a label line of declared height; the marker is two pseudo
// element ticks anchored to the track's edges with declared heights. This file
// builds those boxes from next.css and asserts that they do not intersect. The
// horizontal axis needs no check: the label is centred on the marker's own x,
// so any label overlaps the marker horizontally and the separation has to be
// vertical, which is what is measured. The pixel-level check belongs in a
// browser probe; this holds the numbers it would measure.
//
// NAMED MUTANTS (applied to next.css from a byte backup and restored):
// "the marker is a full-height line again" (`.nx-dial-marker` regains
// `background`): red in "the marker element draws nothing itself".
// "the ticks grow into the label" (`.nx-dial-marker::before` height 10px made
// 16px): red in "the marker's ticks do not intersect the selected stop's box".
//
// disk-reads: ui/src/next/next.css

interface NodeFsLike {
  readFileSync(path: string, encoding: string): string;
}
const nodeImport = (s: string): Promise<unknown> =>
  (Function("m", "return import(m)") as (m: string) => Promise<unknown>)(s);
const fs = (await nodeImport("node:fs")) as NodeFsLike;

const NEXT_CSS_URL = new URL("../next.css", import.meta.url);
const NEXT_CSS_PATH = decodeURIComponent(NEXT_CSS_URL.pathname).replace(/^\/([A-Za-z]:)/, "$1");
const nextCss = fs.readFileSync(NEXT_CSS_PATH, "utf8").replace(/\r\n/g, "\n");

// ---------------------------------------------------------------- harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void {
  if (!cond) throw new Error(msg);
}

/** Every declaration of every top-level rule whose selector list holds
 *  `selector` exactly, later rules winning. Comments are stripped first so a
 *  note that names a class cannot pass for a rule. */
function declsFor(selector: string): Map<string, string> {
  const stripped = nextCss.replace(/\/\*[\s\S]*?\*\//g, "");
  const out = new Map<string, string>();
  const re = /([^{}]+)\{([^}]*)\}/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(stripped)) !== null) {
    const selectors = m[1].split(",").map((s) => s.trim());
    if (!selectors.includes(selector)) continue;
    for (const d of m[2].split(";")) {
      const i = d.indexOf(":");
      if (i < 0) continue;
      out.set(d.slice(0, i).trim(), d.slice(i + 1).trim());
    }
  }
  return out;
}

function px(selector: string, prop: string): number {
  const v = declsFor(selector).get(prop);
  assert(v !== undefined, `${selector} declares no \`${prop}\``);
  const m = /^(-?\d+(?:\.\d+)?)(?:px)?$/.exec(v as string);
  assert(m !== null, `${selector} \`${prop}\` is not a plain px length: ${v}`);
  return Number((m as RegExpExecArray)[1]);
}

interface Box { top: number; bottom: number }
const intersect = (a: Box, b: Box): boolean => a.top < b.bottom && b.top < a.bottom;

// ----------------------------------------------------- the boxes, from the CSS
const TRACK_H = px(".nx-dial-track", "height");

/** The selected stop's content: a column of tick, gap and label line, centred
 *  in the stop, which fills the track top to bottom. */
function stopBox(): { stack: Box; label: Box } {
  const tick = px(".nx-dial-tick", "height");
  const gap = px(".nx-dial-stop", "gap");
  const line = px(".nx-dial-stop-label", "line-height");
  const total = tick + gap + line;
  const top = (TRACK_H - total) / 2;
  const labelTop = top + tick + gap;
  return { stack: { top, bottom: top + total }, label: { top: labelTop, bottom: labelTop + line } };
}

/** The two ticks the marker draws, as vertical extents in the track. */
function markerTicks(): Box[] {
  const top = px(".nx-dial-marker", "top");
  const bottom = px(".nx-dial-marker", "bottom");
  const before = declsFor(".nx-dial-marker::before");
  const after = declsFor(".nx-dial-marker::after");
  assert(before.size > 0 && after.size > 0,
    "the marker must draw its two ticks with ::before and ::after");
  const h = (d: Map<string, string>, which: string): number => {
    const m = /^(\d+(?:\.\d+)?)px$/.exec(d.get("height") ?? "");
    assert(m !== null, `the marker's ${which} tick needs a px height, got ${d.get("height")}`);
    return Number((m as RegExpExecArray)[1]);
  };
  const edge = (d: Map<string, string>, prop: string, which: string): number => {
    const m = /^(\d+(?:\.\d+)?)(?:px)?$/.exec(d.get(prop) ?? "");
    assert(m !== null, `the marker's ${which} tick must be anchored with \`${prop}\`, got ${d.get(prop)}`);
    return Number((m as RegExpExecArray)[1]);
  };
  const hb = h(before, "top");
  const ha = h(after, "bottom");
  const tb = top + edge(before, "top", "top");
  const ba = TRACK_H - bottom - edge(after, "bottom", "bottom");
  return [{ top: tb, bottom: tb + hb }, { top: ba - ha, bottom: ba }];
}

// ---------------------------------------------------------------- the tests
test("the marker element draws nothing itself, only its two ticks do", () => {
  const body = declsFor(".nx-dial-marker");
  assert(body.size > 0, "no .nx-dial-marker rule in next.css");
  const painted = ["background", "background-color", "border", "border-left", "border-right", "box-shadow"]
    .filter((p) => body.has(p));
  assert(painted.length === 0,
    `.nx-dial-marker is a full-height box, so anything it paints is a line through the label: ${painted.join(", ")}`);
});

test("the marker's ticks do not intersect the selected stop's box", () => {
  const { stack, label } = stopBox();
  const ticks = markerTicks();
  assert(ticks.length === 2 && ticks.every((t) => t.bottom > t.top), `two non-empty ticks, got ${JSON.stringify(ticks)}`);
  for (const t of ticks) {
    assert(!intersect(t, label),
      `a marker tick ${JSON.stringify(t)} crosses the selected label's box ${JSON.stringify(label)}`);
    assert(!intersect(t, stack),
      `a marker tick ${JSON.stringify(t)} crosses the selected stop's content ${JSON.stringify(stack)}`);
  }
});

test("the ticks sit on the track's edges and the label box is inside the track", () => {
  const { label } = stopBox();
  const [top, bottom] = markerTicks();
  assert(top.top === 0 && bottom.bottom === TRACK_H,
    `the ticks must be on the top and bottom edges (0 and ${TRACK_H}), got ${top.top} and ${bottom.bottom}`);
  assert(label.top >= top.bottom && label.bottom <= bottom.top,
    `the label ${JSON.stringify(label)} must lie between the ticks (${top.bottom} to ${bottom.top})`);
});

test("the selected label's font fits the line the geometry assumes", () => {
  const size = px(".nx-dial-stop[data-selected=\"true\"] .nx-dial-stop-label", "font-size");
  const line = px(".nx-dial-stop-label", "line-height");
  assert(size <= line, `a ${size}px selected label does not fit its ${line}px line, so the label box is wrong`);
});

// ---------------------------------------------------------------- report
const total = passed + failed;
console.log(`dialMarkerClearsLabel.test: ${passed}/${total} passed`);
if (failures.length) console.error(failures.join("\n"));

export const result = { passed, failed, total };
