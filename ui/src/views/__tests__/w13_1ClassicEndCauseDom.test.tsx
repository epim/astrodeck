// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w13_1ClassicEndCauseDom.test.tsx - WP 13.1 (#1313): the classic Monitor and
// the classic Sequence view state WHY a run ended when the engine said, and no
// longer send the operator to the event log for a message the card holds.
//
//   Run directly:  npx tsx src/views/__tests__/w13_1ClassicEndCauseDom.test.tsx
//
// The state frames are the ones the engine publishes (sequence/engine.py's
// unsafe arm: state "aborted", end_reason "unsafe", detail and end_cause the
// safety words). The "no end_cause" frame is a server older than the field,
// whose card must be exactly what it was.
//
// MUTANT "diagnoseFailure ignores ctx.endCause" (or the view stops passing
// it): RED -
//   x the classic Monitor card does not state why an unsafe stop ended: ...

/* eslint-disable @typescript-eslint/no-explicit-any */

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
win.fetch = () => Promise.reject(new Error("offline in this test"));
win.Element.prototype.scrollIntoView = function () {};

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event",
  "CustomEvent", "MouseEvent", "KeyboardEvent", "localStorage", "getComputedStyle",
  "matchMedia", "WebSocket", "requestAnimationFrame", "cancelAnimationFrame",
  "fetch",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../store");
const MonitorView = (await import("../MonitorView")).default;
const SequenceView = (await import("../SequenceView")).default;

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }

const UNSAFE = "unsafe for over 20 min (roof stays closed): clouds";
const PROGRESS = { frames_done: 141, frames_total: 624, percent: 22.6, elapsed_s: 8340, rejected: 1 };

function ended(extra: Record<string, unknown>): void {
  act(() => {
    useStore.setState({
      principal: { role: "admin", email: null, caps: ["view.status", "control.mount"] },
      wsConnected: true,
      sequence: {
        state: "aborted", plan_name: "M31 mosaic", target: "M31 2-1",
        detail: UNSAFE, end_reason: "unsafe", progress: PROGRESS, ...extra,
      },
    } as never);
  });
}

const container = win.document.getElementById("root") as any;
const text = () => container.textContent || "";

function mount(view: any): any {
  const root = createRoot(container);
  act(() => { root.render(createElement(view)); });
  return root;
}

// ------------------------------------------------------------ classic Monitor
ended({ end_cause: UNSAFE });
let root = mount(MonitorView);
test("the classic Monitor card is on screen for the unsafe stop (precondition)", () => {
  assert(/Sequence aborted/.test(text()), `no end-of-run card: ${text().slice(0, 200)}`);
});
test("the classic Monitor card states why an unsafe stop ended", () => {
  const p = container.querySelector('[data-testid="end-cause"]');
  assert(p != null, "the card has no cause paragraph");
  assert(/Unsafe for over 20 min \(roof stays closed\): clouds\./.test(p.textContent),
    `the engine's words are not on the card: ${p.textContent}`);
});
test("the card that states the words does not also send the operator to the event log", () => {
  assert(!/event log/i.test(container.querySelector('[data-testid="end-cause"]').textContent),
    "the cause card still says to open the event log");
  assert(!/Something interrupted the sequence/.test(text()), "the generic sentence is still there");
});

ended({ end_cause: undefined });
test("a server that sends no end_cause gets the card it always did, advice included", () => {
  const p = container.querySelector('[data-testid="end-cause"]');
  assert(p != null && /Open the event log for the exact message/.test(p.textContent),
    `the unknown case lost its advice: ${p?.textContent}`);
});

ended({ detail: "sequence aborted", end_reason: "aborted",
        end_cause: "stopped on an operator's request" });
test("an operator's stop still reads as the operator's own, not a fault", () => {
  assert(/You stopped the run/.test(text()), `the stop card is gone: ${text().slice(0, 200)}`);
  assert(!/Sequence aborted/.test(container.querySelector('[data-testid="end-cause"]')?.textContent ?? ""),
    "the stop card was dressed as a failure");
});
act(() => { root.unmount(); });

// ----------------------------------------------------------- classic Sequence
ended({ end_cause: UNSAFE });
root = mount(SequenceView);
test("the classic Sequence card states why an unsafe stop ended, once", () => {
  const p = container.querySelector('[data-testid="end-cause"]');
  assert(p != null, `no cause paragraph: ${text().slice(0, 200)}`);
  assert(/Unsafe for over 20 min \(roof stays closed\): clouds\./.test(p.textContent), p.textContent);
  const n = text().split("roof stays closed").length - 1;
  assert(n === 1, `the cause is on the card ${n} times (the raw detail line repeats it)`);
});
ended({ end_cause: undefined });
test("without end_cause the raw detail line is still drawn under the card", () => {
  assert(text().split("roof stays closed").length - 1 === 1,
    "the older server's card lost the raw detail it showed");
});
act(() => { root.unmount(); });

const total = passed + failed;
console.log(`w13_1ClassicEndCauseDom.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
