// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// planFile.test.ts — pure tests for lib/planFile.ts (plan-library import
// parsing). Inline-assert harness via `npx tsx`.
import {
  NINA_FILE_POINTER, isNinaSequence, parsePlanFile, planExportFilename,
} from "../planFile";

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }

test("parses a valid export envelope", () => {
  const raw = parsePlanFile('{"schema_version": 1, "name": "P", "plan": {"name": "P"}}');
  assert(raw.name === "P", "envelope fields readable");
});

test("rejects non-JSON with a friendly message", () => {
  let msg = "";
  try { parsePlanFile("not json {"); } catch (e) { msg = (e as Error).message; }
  assert(msg === "not a JSON file", `message: ${msg}`);
});

test("rejects arrays and primitives", () => {
  for (const bad of ["[1,2]", "42", '"str"', "null"]) {
    let threw = false;
    try { parsePlanFile(bad); } catch { threw = true; }
    assert(threw, `rejected: ${bad}`);
  }
});

// -------------------------------------------------------- planExportFilename
test("planExportFilename mirrors the server's sanitize + suffix", () => {
  assert(planExportFilename("M31 Night 1") === "M31 Night 1.astroplan.json", "spaces kept");
  assert(planExportFilename("Weekend/Plan:2") === "Weekend_Plan_2.astroplan.json", "punctuation -> _");
});

test("planExportFilename falls back to 'plan' for a blank name", () => {
  assert(planExportFilename("") === "plan.astroplan.json", "empty string");
  assert(planExportFilename("   ") === "plan.astroplan.json", "whitespace-only (trims to empty)");
});

test("planExportFilename trims and keeps dash/underscore", () => {
  assert(planExportFilename("  My-Plan_v2  ") === "My-Plan_v2.astroplan.json", "trim + dash/underscore kept");
});

// ------------------------------------------------------------ isNinaSequence
test("a NINA sequence, saved target or template is recognised by its root $type", () => {
  for (const type of [
    "NINA.Sequencer.Container.SequenceRootContainer, NINA.Sequencer",
    "NINA.Sequencer.Container.DeepSkyObjectContainer, NINA",
    "NINA.Sequencer.Container.SequentialContainer, NINA.Sequencer",
  ]) {
    assert(isNinaSequence({ "$type": type }), `recognised: ${type}`);
  }
});

test("an AstroDeck plan, or a file that only mentions NINA, is not a NINA sequence", () => {
  assert(!isNinaSequence({ schema_version: 1, name: "P", plan: {} }), "plan envelope");
  assert(!isNinaSequence({ "$type": "NINA.Sequencer.SequenceItem.Camera.CoolCamera, NINA" }),
    "an instruction is not a container");
  assert(!isNinaSequence({ "$type": 7 }), "a $type that is not text");
  assert(!isNinaSequence({ name: "NINA.Sequencer.Container.X" }), "the name is not the type");
});

test("the plan door's pointer names the flow door's control", () => {
  assert(NINA_FILE_POINTER.includes("IMPORT NINA SEQUENCE"), NINA_FILE_POINTER);
  assert(NINA_FILE_POINTER.includes("Flows"), NINA_FILE_POINTER);
});

console.log(`planFile.test.ts: ${passed} passed, ${failed} failed`);
if (failed) {
  failures.forEach((f) => console.error(f));
  (globalThis as unknown as { process?: { exit(code: number): void } }).process?.exit(1);
}
