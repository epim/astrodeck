// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w1357UserAbortCause.test.ts - #1357 item 4 (and the issue's comment): an
// aborted run whose stored cause names its own action (a disconnect, a forced
// connect, a forced profile apply or activate) reads "The run was stopped"
// with those words, not "You aborted the run". It is still a stop the operator
// made, so `userInitiated` stays true on every path and `isUserAbort` and the
// health strip's suppression do not move.
//
// MUTANT "the default words whatever the cause says" (`if (named !== ""
// && named !== OPERATOR_STOP_CAUSE) {` -> `if (false) {`): RED - case 1.
// MUTANT "stopCard drops userInitiated" (`userInitiated: true` -> false):
// RED - cases 1 and 2.

import { diagnoseFailure, isUserAbort, OPERATOR_STOP_CAUSE } from "../troubleshoot";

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

const DETAIL = "sequence aborted";
const NOTHING_FAILED = "Nothing failed - the frames already captured are saved.";

test("1: a stop that names its own cause is worded from it and stays user-initiated", () => {
  const d = diagnoseFailure(DETAIL, {
    state: "aborted", framesDone: 15, framesTotal: 18, endCause: "a profile was applied",
  });
  eq(d.title, "The run was stopped");
  eq(d.cause, `A profile was applied. The run ended at 15/18 frames. ${NOTHING_FAILED}`);
  assert(!/aborted the run/i.test(d.cause), `the card still says the operator aborted: ${d.cause}`);
  eq(d.userInitiated, true);
  eq(d.fix, "");
  eq(d.topic, null);
});

test("2: isUserAbort and the callers that pass no cause are unchanged", () => {
  eq(isUserAbort(DETAIL, { state: "aborted", endCause: "a profile was applied" }), true);
  eq(diagnoseFailure(DETAIL, { state: "aborted" }).userInitiated, true);
});

test("3: the default cause, a blank one and none give today's card", () => {
  for (const endCause of [OPERATOR_STOP_CAUSE, "  ", undefined]) {
    const d = diagnoseFailure(DETAIL, {
      state: "aborted", framesDone: 15, framesTotal: 18, ...(endCause === undefined ? {} : { endCause }),
    });
    eq(d.title, "You stopped the run", `endCause ${JSON.stringify(endCause)}`);
    eq(d.cause, `You aborted the run at 15/18 frames. ${NOTHING_FAILED}`, `endCause ${JSON.stringify(endCause)}`);
    eq(d.userInitiated, true);
  }
});

test("4: the default cause is the engine's words", () => {
  eq(OPERATOR_STOP_CAUSE, "stopped on an operator's request");
});

test("5: an error is never a user abort, whatever the cause", () => {
  const d = diagnoseFailure(DETAIL, { state: "error", endCause: "a profile was applied" });
  assert(!d.userInitiated, "an error state read as a user abort");
});

const total = passed + failed;
console.log(`w1357UserAbortCause: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
if (failed > 0) process.exitCode = 1;
export default { passed, failed, total };
export { passed, failed, total };
