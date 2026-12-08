// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// autofocusSweepActivity.test.ts: sweepActivity: the words of the activity chip
// on the Focus view. The validation frame at the end of a sweep is its own
// activity, never "point 10 of ~9" (#1394).
// Run with:  npx tsx src/lib/__tests__/autofocusSweepActivity.test.ts   (from ui/)

import { sweepActivity } from "../autofocus";

let passed = 0;
let failed = 0;
const failures: string[] = [];

function test(name: string, fn: () => void): void {
  try { fn(); passed++; } catch (e) {
    failed++; failures.push(`x ${name}: ${(e as Error).message}`);
  }
}
function assert(cond: boolean, msg: string): void {
  if (!cond) throw new Error(msg);
}

test("sweepActivity: a measuring point reads 'point 3 of ~9' and orbits", () => {
  const a = sweepActivity({ activity: "measuring", point_index: 2, points_planned: 9 });
  assert(a !== null, "a point has an activity");
  assert(a!.line === "point 3 of ~9", `line: ${a!.line}`);
  assert(a!.word === "measuring", `word: ${a!.word}`);
  assert(a!.mode === "orbit", `mode: ${a!.mode}`);
});

test("sweepActivity: an exposing point is capturing, on the fill clock", () => {
  const a = sweepActivity({ activity: "exposing", point_index: 0, points_planned: 5 });
  assert(a!.mode === "fill", `mode: ${a!.mode}`);
  assert(a!.word === "capturing", `word: ${a!.word}`);
  assert(a!.line === "point 1 of ~5", `line: ${a!.line}`);
});

test("sweepActivity: a probe frame reads 'checking the field'", () => {
  const a = sweepActivity({ activity: "exposing", point_index: null, points_planned: 9 });
  assert(a!.line === "checking the field", `line: ${a!.line}`);
  assert(a!.mode === "fill", `mode: ${a!.mode}`);
});

test("sweepActivity: a point event with no planned total falls back to ~9", () => {
  const a = sweepActivity({ activity: "measuring", point_index: 0 });
  assert(a!.line === "point 1 of ~9", `line: ${a!.line}`);
});

test("sweepActivity: a validation event reads the position it checks", () => {
  const a = sweepActivity({ activity: "validating", position: 11170 });
  assert(a!.line === "checking the result at 11170", `line: ${a!.line}`);
  assert(a!.word === "checking", `word: ${a!.word}`);
  assert(a!.mode === "orbit", `mode: ${a!.mode}`);
});

test("sweepActivity: a validation event ignores a stale point index", () => {
  const a = sweepActivity({
    activity: "validating", position: 11170, point_index: 9, points_planned: 9,
  });
  assert(a!.line === "checking the result at 11170", `line: ${a!.line}`);
  assert(!a!.line.includes("point"), `a validation line never says point: ${a!.line}`);
});

test("sweepActivity: a validation event with no position drops the 'at'", () => {
  const a = sweepActivity({ activity: "validating", position: null });
  assert(a!.line === "checking the result", `line: ${a!.line}`);
  assert(a!.word === "checking", `word: ${a!.word}`);
});

test("sweepActivity: no event and no activity are null", () => {
  assert(sweepActivity(null) === null, "null event");
  assert(sweepActivity(undefined) === null, "undefined event");
  assert(sweepActivity({ activity: null, point_index: 3, points_planned: 9 }) === null,
         "an event with no activity");
  assert(sweepActivity({}) === null, "an empty event");
});

console.log(`autofocusSweepActivity.test: ${passed} passed, ${failed} failed`);
if (failed > 0) {
  for (const f of failures) console.error(f);
  (globalThis as unknown as { process?: { exit(code: number): void } }).process?.exit(1);
}
