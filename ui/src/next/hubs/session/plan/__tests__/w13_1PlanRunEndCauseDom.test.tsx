// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w13_1PlanRunEndCauseDom.test.tsx - WP 13.1 (#1313): the plan editor's run
// header states the engine's own words for an unsafe stop, once, with no
// event-log advice, and keeps today's card (raw detail line, advice) for a
// server that sends no cause.
//
//   Run directly:  npx tsx src/next/hubs/session/plan/__tests__/w13_1PlanRunEndCauseDom.test.tsx
//
// MUTANT "PlanRunHeader stops passing endCause": RED -
//   x the plan header states why an unsafe stop ended, once: ...

/* eslint-disable @typescript-eslint/no-explicit-any */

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
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event",
  "CustomEvent", "MouseEvent", "KeyboardEvent", "localStorage", "getComputedStyle",
  "matchMedia", "WebSocket", "requestAnimationFrame", "cancelAnimationFrame",
  "location", "history", "fetch", "ResizeObserver",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../../store");
const { PlanRunHeader } = await import("../PlanRunHeader");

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
const container = win.document.getElementById("root") as any;
const text = () => container.textContent || "";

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

const root = createRoot(container);
const props = {
  plan: { name: "M31 mosaic", targets: [] } as any,
  recoverable: null, onStart: () => {}, startLockedReason: null,
};

ended({ end_cause: UNSAFE });
act(() => { root.render(createElement(PlanRunHeader, props)); });
test("the plan header shows the ended run's card (precondition)", () => {
  assert(container.querySelector('[data-testid="plan-run-failure"]') != null,
    `no failure card: ${text().slice(0, 200)}`);
});
test("the plan header states why an unsafe stop ended, once", () => {
  const p = container.querySelector('[data-testid="end-cause"]');
  assert(p != null && /Unsafe for over 20 min \(roof stays closed\): clouds\./.test(p.textContent),
    `the engine's words are not on the card: ${p?.textContent}`);
  const n = text().split("roof stays closed").length - 1;
  assert(n === 1, `the cause is on the card ${n} times (the raw detail line repeats it)`);
  assert(!/event log/i.test(text()), "the card still points at the event log");
});

ended({ end_cause: undefined });
test("a server that sends no end_cause gets the card it always did", () => {
  assert(/Open the event log for the exact message/.test(text()), text());
  assert(text().split("roof stays closed").length - 1 === 1,
    "the raw detail line it showed is gone");
});
act(() => { root.unmount(); });

const total = passed + failed;
console.log(`w13_1PlanRunEndCauseDom.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
