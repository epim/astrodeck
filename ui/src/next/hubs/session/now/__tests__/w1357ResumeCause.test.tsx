// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w1357ResumeCause.test.tsx - #1357 item 1: the three resume cards say what
// ended the run from the route's stored `end_cause`, through one helper
// (`namedCause` and `causeSentence` in `Interrupted.tsx`).
//
//   Run:  node --import tsx src/next/hubs/session/now/__tests__/w1357ResumeCause.test.tsx   (from ui/)
//
// THE RULING: PlanResume and RecoveryCards show a cause ONLY when it is
// neither the default operator cause nor a restart (their titles already say
// STOPPED or INTERRUPTED); with the default cause, a restart or no cause they
// print exactly what they printed before. The Interrupted card also words an
// operator STOP ("You stopped it") and a restart ("The server restarted"), as
// before.
//
// NAMED MUTANTS (run by the mutant tool, each from a byte backup):
//   6  causeSentence prefers STOPPED_BY_HAND for every aborted run
//   6b namedCause returns the default operator words
//   6c PlanResume imports causeSentence in place of namedCause

/* eslint-disable @typescript-eslint/no-explicit-any */

// `PlanResume.tsx` imports `sendControl` from `../now` (the SESSION/NOW
// barrel), which pulls in modules that import `now.css`; a load hook answers
// with an empty module, as `w7PlanResumeTitle.test.tsx` does.
{
  const { registerHooks } = await import("node:module");
  registerHooks({
    load(url: string, context: any, nextLoad: any) {
      if (url.endsWith(".css")) {
        return { format: "module", shortCircuit: true, source: "export default {};" };
      }
      return nextLoad(url, context);
    },
  } as any);
}

// ---------------------------------------------------------------- jsdom first
const { JSDOM } = await import("jsdom");
const dom = new JSDOM(
  `<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/", pretendToBeVisual: true },
);
const win = dom.window as any;
win.matchMedia = () => ({
  matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {},
});
win.WebSocket = class { close() {} addEventListener() {} send() {} };
win.scrollTo = () => {};

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event",
  "CustomEvent", "MouseEvent", "KeyboardEvent", "localStorage", "getComputedStyle",
  "matchMedia", "WebSocket", "requestAnimationFrame", "cancelAnimationFrame",
  "location", "history",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

// `GET /api/sequence/recoverable`, mutable so each case sets its own answer.
let RECOVERABLE: any = { recoverable: false };
g.fetch = async (_url: any) => ({
  ok: true, status: 200, statusText: "OK",
  headers: { get: () => "application/json" },
  json: async () => RECOVERABLE,
  text: async () => "",
});

// ------------------------------------------ imports, AFTER the globals are set
const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../../store");
const {
  Interrupted, causeSentence, namedCause, STOPPED_BY_HAND, SERVER_RESTARTED,
} = await import("../Interrupted");
const { PlanResume } = await import("../../plan/PlanResume");
const { useRecoverable: usePlanRecoverable } = await import("../../plan/planModel");
const { InterruptedRunCard } = await import("../../../monitor/live/RecoveryCards");
const { OPERATOR_STOP_CAUSE } = await import("../../../../../lib/troubleshoot");

const OPERATOR = {
  role: "operator", email: "op@rig",
  caps: ["view.status", "view.preview", "view.site_derived", "control.capture", "control.mount", "control.guide"],
};

// ------------------------------------------------------------------ harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
function eq(a: unknown, b: unknown, msg = ""): void {
  if (a !== b) throw new Error(`${msg} expected ${JSON.stringify(b)}, got ${JSON.stringify(a)}`);
}
async function test(name: string, fn: () => Promise<void> | void): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function settle(): Promise<void> { return new Promise((r) => setTimeout(r, 0)); }

const container = win.document.getElementById("root") as any;
const root = createRoot(container);

const WORDS = "stopped on an operator's request";
const DISCONNECT = "the rig was disconnected";

/** One recoverable answer, as the route sends it. `end_cause` undefined leaves
 *  the key off (a server older than #1357). */
function answer(endReason: string | null, endCause: string | null | undefined): any {
  const a: any = {
    recoverable: true, session_id: "s1", name: "M31", frames_done: 2,
    frames_total: 80, end_reason: endReason,
  };
  if (endCause !== undefined) a.end_cause = endCause;
  return a;
}

/** The text of the Interrupted card over one answer. */
async function interruptedText(a: any): Promise<string> {
  RECOVERABLE = a;
  await act(async () => { root.render(createElement("div")); });
  await act(async () => {
    useStore.setState({ principal: OPERATOR, sequence: { state: "idle" } } as never);
  });
  await act(async () => { root.render(createElement(Interrupted)); });
  await settle();
  await settle();
  const card = container.querySelector('[data-testid="now-interrupted"]') as any;
  assert(card != null, "the interrupted card never rendered - the fixture is wrong");
  return card.textContent ?? "";
}

/** The text of the plan editor's resume card over one answer. `rec` is the
 *  card's own shape (`planModel.ts`'s `Recoverable`), with no time so the
 *  sentence under the title is exact. */
async function planResumeText(a: any): Promise<string> {
  const rec = {
    sessionId: a.session_id, name: a.name, frames_done: a.frames_done,
    frames_total: a.frames_total, ts: null, end_reason: a.end_reason,
    end_cause: a.end_cause ?? null,
  };
  await act(async () => { root.render(createElement("div")); });
  await act(async () => {
    useStore.setState({ principal: OPERATOR } as never);
  });
  await act(async () => { root.render(createElement(PlanResume, { rec: rec as any, onDone: () => {} })); });
  const card = container.querySelector('[data-testid="plan-resume-card"]') as any;
  assert(card != null, "the plan-resume card never rendered - the fixture is wrong");
  return card.textContent ?? "";
}

/** The text of the Monitor's interrupted-run card over one answer. */
async function recoveryText(a: any): Promise<string> {
  RECOVERABLE = a;
  await act(async () => { root.render(createElement("div")); });
  await act(async () => {
    useStore.setState({ principal: OPERATOR, sequence: { state: "idle" } } as never);
  });
  await act(async () => { root.render(createElement(InterruptedRunCard)); });
  await settle();
  await settle();
  const card = container.querySelector('[data-testid="run-interrupted"]') as any;
  assert(card != null, "the interrupted-run card never rendered - the fixture is wrong");
  return card.textContent ?? "";
}

// ----------------------------------------------------------- the pure helpers
await test("causeSentence words the stored cause of an unsafe stop", () => {
  eq(causeSentence("unsafe", "unsafe for over 20 min: clouds"), "Unsafe for over 20 min: clouds");
});
await test("causeSentence keeps the operator's STOP words for the default cause", () => {
  eq(causeSentence("aborted", WORDS), STOPPED_BY_HAND);
});
await test("causeSentence words an abort that names its own cause", () => {
  eq(causeSentence("aborted", DISCONNECT), "The rig was disconnected");
});
await test("causeSentence says the restart sentence for a restart whatever the cause", () => {
  eq(causeSentence("restart", "x"), SERVER_RESTARTED);
});
await test("causeSentence has nothing to say with no cause for another ending", () => {
  eq(causeSentence("unsafe", null), null);
});
await test("causeSentence says STOPPED_BY_HAND for an abort from an older server", () => {
  eq(causeSentence("aborted", undefined), STOPPED_BY_HAND);
});
await test("namedCause names only a cause that is neither default nor a restart", () => {
  eq(namedCause("aborted", DISCONNECT), "The rig was disconnected");
  eq(namedCause("aborted", WORDS), null);
  eq(namedCause("aborted", undefined), null);
  eq(namedCause("restart", "x"), null);
  eq(namedCause("unsafe", "   "), null);
  eq(namedCause("error", "camera stopped."), "Camera stopped");
});
await test("the default cause is the one troubleshoot.ts defines", () => {
  eq(OPERATOR_STOP_CAUSE, WORDS);
});

// ------------------------------------------------------ a cause the cards word
const EXACT_PLAN_NO_CAUSE =
  "M31 stopped at frame 2 of 80. Resume picks up where it left off; "
  + "the frames already on disk are intact either way.";

await test("Interrupted words an error's stored cause", async () => {
  const t = await interruptedText(answer("error", "camera stopped"));
  assert(t.includes("Camera stopped; the frames on disk are intact."), `the card said: ${t}`);
});
await test("PlanResume words an error's stored cause after the frame sentence", async () => {
  const t = await planResumeText(answer("error", "camera stopped"));
  assert(t.includes("M31 stopped at frame 2 of 80. Camera stopped. Resume picks up where it left off;"),
    `the card said: ${t}`);
});
await test("RecoveryCards words an error's stored cause in the engine line", async () => {
  const t = await recoveryText(answer("error", "camera stopped"));
  assert(t.includes(`"M31" stopped at frame 2/80 and its frames are still on disk (Camera stopped)`),
    `the card said: ${t}`);
});

// ------------------------------------------------- the ruling, card by card
await test("Interrupted still words the default operator STOP and a restart", async () => {
  const stop = await interruptedText(answer("aborted", WORDS));
  assert(stop.includes("You stopped it; the frames on disk are intact."), `a STOP read: ${stop}`);
  const restart = await interruptedText(answer("restart", null));
  assert(restart.includes("The server restarted; the frames on disk are intact."), `a restart read: ${restart}`);
});

for (const [what, a] of [
  ["a STOP with the default operator cause", answer("aborted", WORDS)],
  ["a restart with no cause", answer("restart", null)],
  ["a STOP with no end_cause key (an older server)", answer("aborted", undefined)],
] as const) {
  await test(`PlanResume prints today's text for ${what}`, async () => {
    const t = await planResumeText(a);
    assert(t.includes(EXACT_PLAN_NO_CAUSE), `PlanResume read: ${t}`);
    assert(!t.includes("You stopped it") && !t.includes("The server restarted"),
      `PlanResume words a cause the ruling withholds: ${t}`);
  });
  await test(`RecoveryCards prints today's text for ${what}`, async () => {
    const t = await recoveryText(a);
    assert(t.includes(`"M31" stopped at frame 2/80 and its frames are still on disk`), `RecoveryCards read: ${t}`);
    assert(!t.includes("still on disk ("), `RecoveryCards adds a cause the ruling withholds: ${t}`);
    assert(!t.includes("You stopped it") && !t.includes("The server restarted"),
      `RecoveryCards words a cause the ruling withholds: ${t}`);
  });
}

await test("PlanResume names an abort that carries its own cause", async () => {
  const t = await planResumeText(answer("aborted", DISCONNECT));
  assert(t.includes("M31 stopped at frame 2 of 80. The rig was disconnected. Resume picks up"), `PlanResume read: ${t}`);
});
await test("RecoveryCards names an abort that carries its own cause", async () => {
  const t = await recoveryText(answer("aborted", DISCONNECT));
  assert(t.includes("still on disk (The rig was disconnected)"), `RecoveryCards read: ${t}`);
});

// ------------------------------------- the plan editor's hook, the real mapping
// `planModel.ts`'s `useRecoverable` mounted over the mocked route (the way
// `w7PlanResumeMapping.test.tsx` mounts it), so the card's `end_cause` is read
// off the hook and not off a hand-built `rec`.
function PlanHookHarness(): any {
  const { rec } = usePlanRecoverable(false);
  return createElement("div", {
    "data-testid": "plan-hook",
    "data-end-cause": rec ? JSON.stringify(rec.end_cause) : "none",
  });
}

async function planHookEndCause(a: any): Promise<unknown> {
  RECOVERABLE = a;
  await act(async () => { root.render(createElement("div")); });
  await act(async () => { root.render(createElement(PlanHookHarness)); });
  await settle();
  await settle();
  const el = container.querySelector('[data-testid="plan-hook"]') as any;
  assert(el != null, "the hook never produced a record - the fixture is wrong, not the mapping");
  return JSON.parse(el.getAttribute("data-end-cause"));
}

await test("planModel's useRecoverable carries the route's end_cause", async () => {
  eq(await planHookEndCause(answer("error", "camera stopped")), "camera stopped");
});
await test("planModel's useRecoverable maps an answer with no end_cause key to null", async () => {
  eq(await planHookEndCause(answer("aborted", undefined)), null);
});

act(() => { root.unmount(); });

// ------------------------------------------------------------------ tally
const total = passed + failed;
console.log(`w1357ResumeCause: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
export default { passed, failed, total };
export { passed, failed, total };
