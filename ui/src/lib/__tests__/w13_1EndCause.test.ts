// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w13_1EndCause.test.ts - WP 13.1 (#1313, #1302): a run that ended carries its
// cause. The pure half: `diagnoseFailure` states the engine's words and drops
// the event-log advice only where the words are known; `endReasonMeta` names
// what closed a `dawn_cutoff` run's last window; `endCauseLine` and
// `withoutCause` decide what is said under a report label and in a log excerpt.
//
// MUTANT "diagnoseFailure ignores ctx.endCause": RED -
//   x an unsafe stop's card states the engine's words: ...
// MUTANT "endReasonMeta ignores windowEnd": RED -
//   x a stop-time report reads STOP TIME, not DAWN CUTOFF: ...

import { diagnoseFailure, withoutCause } from "../troubleshoot";
import { endCauseLine, endReasonMeta, WINDOW_END_WORDS } from "../reportChart";
import type { LogLine } from "../../types";

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function eq<T>(a: T, b: T, msg = ""): void {
  if (JSON.stringify(a) !== JSON.stringify(b)) {
    throw new Error(`${msg} expected ${JSON.stringify(b)}, got ${JSON.stringify(a)}`);
  }
}
function assert(c: boolean, msg: string): void { if (!c) throw new Error(msg); }

const UNSAFE = "unsafe for over 20 min (roof stays closed): clouds";

// ------------------------------------------------------------- diagnoseFailure
test("an unsafe stop's card states the engine's words", () => {
  const d = diagnoseFailure(UNSAFE, { state: "aborted", endCause: UNSAFE });
  eq(d.cause, "Unsafe for over 20 min (roof stays closed): clouds.");
  assert(!/event log/i.test(`${d.cause} ${d.fix}`), `the card still points at the log: ${d.fix}`);
  eq(d.fix, "");
  eq(d.topic, null);
  assert(!d.userInitiated, "a safety stop read as the operator's own");
});

test("the same state without end_cause is today's generic diagnosis, log advice included", () => {
  const d = diagnoseFailure(UNSAFE, { state: "aborted" });
  assert(/event log/i.test(d.fix), `the unknown case lost its advice: ${d.fix}`);
  assert(/Something interrupted/.test(d.cause), d.cause);
});

test("a cause that matches a rule keeps the rule's fix and Help link, not its guess", () => {
  const d = diagnoseFailure("Camera not responding", {
    state: "error", endCause: "Camera not responding after 3 tries" });
  eq(d.cause, "Camera not responding after 3 tries.");
  assert(/Re-seat the camera/.test(d.fix), d.fix);
  eq(d.topic, "camera-offline");
  assert(!/marginal cable/.test(d.cause), "the rule's guess sits beside the fact");
});

test("an error with an empty message states its class name and no log advice", () => {
  const d = diagnoseFailure("", { state: "error", endCause: "TimeoutError" });
  eq(d.cause, "TimeoutError.");
  eq(d.fix, "");
});

test("an operator's stop keeps its own card whatever the cause says", () => {
  const d = diagnoseFailure("sequence aborted", {
    state: "aborted", framesDone: 3, framesTotal: 9,
    endCause: "stopped on an operator's request" });
  eq(d.userInitiated, true);
  eq(d.title, "You stopped the run");
});

test("a blank end_cause is no cause", () => {
  const d = diagnoseFailure("disk full", { state: "error", endCause: "  " });
  assert(/event log/i.test(d.fix), "a blank cause removed the advice");
});

// -------------------------------------------------------------- endReasonMeta
test("a stop-time report reads STOP TIME, not DAWN CUTOFF", () => {
  eq(endReasonMeta("dawn_cutoff", "time"), { word: "STOP TIME", tone: "good" });
});
test("each boundary has its own word", () => {
  eq(endReasonMeta("dawn_cutoff", "dawn").word, "DAWN CUTOFF");
  eq(endReasonMeta("dawn_cutoff", "max_run").word, "RUN-LENGTH CAP");
  eq(endReasonMeta("dawn_cutoff", "set").word, "TARGETS SET");
  eq(endReasonMeta("dawn_cutoff", "none").word, "WINDOW CLOSED");
});
test("a report written before the field keeps the label of today", () => {
  eq(endReasonMeta("dawn_cutoff"), { word: "DAWN CUTOFF", tone: "good" });
  eq(endReasonMeta("dawn_cutoff", null).word, "DAWN CUTOFF");
});
test("a word this build does not know reads WINDOW CLOSED, never a property of Object", () => {
  eq(endReasonMeta("dawn_cutoff", "sunrise").word, "WINDOW CLOSED");
  eq(endReasonMeta("dawn_cutoff", "constructor").word, "WINDOW CLOSED");
});
test("every other reason ignores window_end", () => {
  eq(endReasonMeta("unsafe", "time"), { word: "UNSAFE \u2014 STOPPED", tone: "bad" });
  eq(endReasonMeta("complete", "time").word, "COMPLETE");
  eq(endReasonMeta(null, "time").word, "IN PROGRESS");
});
test("the label table names five boundaries, plain hyphens", () => {
  eq(Object.keys(WINDOW_END_WORDS).sort(), ["dawn", "max_run", "none", "set", "time"]);
  for (const w of Object.values(WINDOW_END_WORDS)) assert(!/[^\x20-\x7e]/.test(w), w);
});

// ---------------------------------------------------------------- endCauseLine
test("the report says the cause only where the label does not", () => {
  eq(endCauseLine("unsafe", UNSAFE), "Unsafe for over 20 min (roof stays closed): clouds.");
  eq(endCauseLine("error", "TimeoutError"), "TimeoutError.");
  eq(endCauseLine("dawn_cutoff", "stopped at dawn"), null);
  eq(endCauseLine("aborted", "stopped on an operator's request"), null);
  eq(endCauseLine("shutdown", "the server was shut down"), null);
  eq(endCauseLine("unsafe", null), null);
  eq(endCauseLine("unsafe", undefined), null);
});

// ---------------------------------------------------------------- withoutCause
function line(msg: string): LogLine {
  return { type: "log", ts: 1, data: { level: "error", message: msg } } as unknown as LogLine;
}
test("the log line that only repeats the cause is dropped, other lines stay", () => {
  const lines = [line(`sequence stopped (unsafe): ${UNSAFE}`), line("guiding lost on M31")];
  eq(withoutCause(lines, UNSAFE).map((l) => l.data.message), ["guiding lost on M31"]);
  eq(withoutCause(lines, null).length, 2);
});
test("a class-name prefix does not hide the repeat", () => {
  const lines = [line("sequence failed: 'gain'")];
  eq(withoutCause(lines, "KeyError: 'gain'").length, 0);
});

console.log(`w13_1EndCause.test: ${passed}/${passed + failed} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total: passed + failed };
export { passed, failed };
