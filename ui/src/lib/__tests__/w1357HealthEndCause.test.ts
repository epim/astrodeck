// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w1357HealthEndCause.test.ts - #1357 item 3: the health strip's aborted and
// failed text takes the run's stored `end_cause` when there is one and falls
// back to the `end_reason` enum word.
//
// MUTANT "the enum preferred" (`const detail = endReason || (endCause ?? "").trim();`):
// RED - x an unsafe stop's strip carries the stored words

import { deriveHealthIssues } from "../health";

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

const CAUSE = "unsafe for over 20 min: clouds";

function texts(input: Record<string, unknown>): string[] {
  return deriveHealthIssues({ safety: null, wsConnected: true, ...input } as never)
    .map((i) => i.text);
}

test("an unsafe stop's strip carries the stored words", () => {
  eq(texts({ seqState: "aborted", endReason: "unsafe", endCause: CAUSE }),
    [`Sequence aborted - ${CAUSE}`]);
});
test("control: with no stored cause the strip reads the enum word", () => {
  eq(texts({ seqState: "aborted", endReason: "unsafe" }), ["Sequence aborted - unsafe"]);
});
test("a failed run's strip carries the stored words", () => {
  eq(texts({ seqState: "error", endReason: "error", endCause: "camera stopped" }),
    ["Sequence failed - camera stopped"]);
});
test("a whitespace-only cause falls back to the enum word", () => {
  eq(texts({ seqState: "aborted", endReason: "unsafe", endCause: "   " }),
    ["Sequence aborted - unsafe"]);
});
test("a null cause falls back to the enum word", () => {
  eq(texts({ seqState: "aborted", endReason: "unsafe", endCause: null }),
    ["Sequence aborted - unsafe"]);
});
test("neither word gives the bare sentence", () => {
  eq(texts({ seqState: "aborted" }), ["Sequence aborted"]);
});

const total = passed + failed;
console.log(`w1357HealthEndCause: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
if (failed > 0) process.exitCode = 1;
export default { passed, failed, total };
export { passed, failed, total };
