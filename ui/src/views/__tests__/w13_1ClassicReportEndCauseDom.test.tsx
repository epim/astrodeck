// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w13_1ClassicReportEndCauseDom.test.tsx - WP 13.1 (#1302, #1313): the classic
// Report view's end-reason chip names what closed a `dawn_cutoff` run's last
// window, and an unsafe stop's report says what ended it. A report written
// before the fields keeps DAWN CUTOFF.
//
//   Run directly:  npx tsx src/views/__tests__/w13_1ClassicReportEndCauseDom.test.tsx
//
// MUTANT "ReasonChip stops passing windowEnd": RED -
//   x a stop-time report reads STOP TIME, not DAWN CUTOFF (classic chip): ...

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

// The wire: the index and one report, answered from this table.
let index: any[] = [];
let detail: any = null;
win.fetch = async (url: any) => {
  const u = String(url);
  const body = u.includes("/bundle") ? { groups: [], warnings: [], keep_threshold: null }
    : /\/api\/reports\/[^/?]+$/.test(u.split("?")[0]) ? detail
      : u.includes("/api/reports") ? index : {};
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
};

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event",
  "CustomEvent", "MouseEvent", "KeyboardEvent", "localStorage", "getComputedStyle",
  "matchMedia", "WebSocket", "requestAnimationFrame", "cancelAnimationFrame", "fetch",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../store");
const ReportView = (await import("../ReportView")).default;

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
async function flush(): Promise<void> {
  for (let i = 0; i < 8; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  }
}

const ID = "Veil-20260805-203000";
function summary(over: Record<string, unknown>) {
  return {
    id: ID, plan_name: "Veil", started_at: 1_754_000_000, ended_at: 1_754_020_000,
    end_reason: "dawn_cutoff", frames_captured: 42, frames_rejected: 0,
    integration_s: 12600, ...over,
  };
}

const container = win.document.getElementById("root") as any;
const text = () => String(container.textContent || "");

async function showReport(over: Record<string, unknown>): Promise<any> {
  index = [summary(over)];
  detail = { ...summary(over), by_filter: [], targets: [], safety_events: [],
             trends: { hfr: [], temp: [], rms: [] } };
  act(() => {
    useStore.setState({
      principal: { role: "admin", email: null, caps: ["view.status", "control.capture"] },
    } as never);
  });
  const root = createRoot(container);
  act(() => { root.render(createElement(ReportView)); });
  await flush();
  return root;
}

let root = await showReport({ window_end: "time", end_cause: "stopped at its stop time" });
test("precondition: the classic report is on screen", () => {
  assert(/Veil/.test(text()), `the report never rendered: ${text().slice(0, 200)}`);
});
test("a stop-time report reads STOP TIME, not DAWN CUTOFF (classic chip)", () => {
  assert(/STOP TIME/.test(text()) && !/DAWN CUTOFF/.test(text()),
    `the chip reads: ${text().slice(0, 300)}`);
});
test("a dawn-family report grows no second sentence", () => {
  assert(container.querySelector('[data-testid="report-end-cause"]') == null,
    "the label says it already");
});
act(() => { root.unmount(); });

root = await showReport({});
test("a report written before the field keeps DAWN CUTOFF (classic chip)", () => {
  assert(/DAWN CUTOFF/.test(text()), text().slice(0, 300));
});
act(() => { root.unmount(); });

root = await showReport({ end_reason: "unsafe",
  end_cause: "unsafe for over 20 min (roof stays closed): clouds" });
test("an unsafe stop's classic report says what ended it", () => {
  const line = container.querySelector('[data-testid="report-end-cause"]');
  assert(line != null && /Unsafe for over 20 min \(roof stays closed\): clouds\./.test(line.textContent),
    `no cause line: ${text().slice(0, 300)}`);
});
act(() => { root.unmount(); });

const total = passed + failed;
console.log(`w13_1ClassicReportEndCauseDom.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
