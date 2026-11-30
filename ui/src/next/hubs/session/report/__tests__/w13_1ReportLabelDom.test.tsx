// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w13_1ReportLabelDom.test.tsx - WP 13.1 (#1302, #1313): on the new Session
// screens a report that ended at a stop time or a run-length cap no longer
// reads DAWN CUTOFF (the report pill, the picker row, "Last night" on the
// empty Now screen), and an unsafe stop's report says what ended it. A report
// written before the fields keeps the label it always had.
//
//   Run directly:  node --import ./test-css-stub.mjs --import tsx src/next/hubs/session/report/__tests__/w13_1ReportLabelDom.test.tsx
//
// MUTANT "endReasonMeta ignores windowEnd": RED -
//   x a stop-time report reads STOP TIME, not DAWN CUTOFF (report pill): ...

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
win.WebSocket = class {
  static OPEN = 1;
  readyState = 0;
  close() {} send() {} addEventListener() {} removeEventListener() {}
};
win.scrollTo = () => {};

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "localStorage", "sessionStorage", "getComputedStyle", "matchMedia", "WebSocket",
  "requestAnimationFrame", "cancelAnimationFrame", "location", "history",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

// The report index the empty Now screen reads for "Last night".
let reportRows: any[] = [];
g.fetch = async (url: any) => {
  const u = String(url);
  const body = u.includes("/api/reports") ? reportRows
    : u.includes("/api/sessions") ? { sessions: [] }
      : u.includes("/api/plans") ? [] : u.includes("/api/flows") ? [] : { ok: true };
  return {
    ok: true, status: 200, statusText: "OK",
    headers: { get: () => "application/json" },
    json: async () => body, text: async () => JSON.stringify(body),
  };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../../store");
const { ReportSummary } = await import("../ReportSummary");
const { ReportPicker } = await import("../ReportPicker");
const { NowEmpty } = await import("../../now/NowEmpty");

let passed = 0;
let failed = 0;
const failures: string[] = [];
async function testAsync(name: string, fn: () => Promise<void> | void): Promise<void> {
  try { await fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
const settle = async () => {
  for (let i = 0; i < 6; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  }
};

const container = win.document.getElementById("root") as any;
const root = createRoot(container);
const text = () => String(container.textContent || "");
const byId = (id: string) => container.querySelector(`[data-testid="${id}"]`) as any;

function summary(over: Record<string, unknown>) {
  return {
    id: "Veil-20260805-203000", plan_name: "Veil", started_at: 1_754_000_000,
    ended_at: 1_754_020_000, end_reason: "dawn_cutoff", frames_captured: 42,
    frames_rejected: 1, integration_s: 12600, ...over,
  };
}
const full = (over: Record<string, unknown>) => ({
  ...summary(over), by_filter: [], targets: [], safety_events: [],
  trends: { hfr: [], temp: [], rms: [] },
}) as any;

async function show(el: any): Promise<void> {
  await act(async () => { root.render(el); });
  await settle();
}

// ------------------------------------------------------------- report summary
await show(createElement(ReportSummary, {
  report: full({ window_end: "time", end_cause: "stopped at its stop time" }) }));
await testAsync("precondition: the report pill is on screen", () => {
  assert(byId("report-end-reason") != null, `no report pill: ${text().slice(0, 200)}`);
});
await testAsync("a stop-time report reads STOP TIME, not DAWN CUTOFF (report pill)", () => {
  const pill = String(byId("report-end-reason").textContent);
  assert(/STOP TIME/.test(pill) && !/DAWN CUTOFF/.test(pill), `the pill reads: ${pill}`);
});
await testAsync("the label that says the cause is not said again under it", () => {
  assert(byId("report-end-cause") == null, `a dawn-family report grew a cause line: ${text()}`);
});

await show(createElement(ReportSummary, {
  report: full({ window_end: "max_run" }) }));
await testAsync("a run-length cap reads RUN-LENGTH CAP", () => {
  assert(/RUN-LENGTH CAP/.test(String(byId("report-end-reason").textContent)), text());
});

await show(createElement(ReportSummary, { report: full({}) }));
await testAsync("a report written before the field keeps DAWN CUTOFF", () => {
  assert(/DAWN CUTOFF/.test(String(byId("report-end-reason").textContent)), text());
});

await show(createElement(ReportSummary, {
  report: full({ end_reason: "unsafe",
                 end_cause: "unsafe for over 20 min (roof stays closed): clouds" }) }));
await testAsync("an unsafe stop's report says what ended it, under the pill", () => {
  const line = byId("report-end-cause");
  assert(line != null && /Unsafe for over 20 min \(roof stays closed\): clouds\./.test(line.textContent),
    `no cause line: ${text()}`);
});

await show(createElement(ReportSummary, { report: full({ end_reason: "unsafe" }) }));
await testAsync("an unsafe report with no stored cause says nothing extra", () => {
  assert(byId("report-end-cause") == null, "a cause line appeared with no cause stored");
});

// ---------------------------------------------------------------- picker row
const rows = [
  summary({ id: "A-1", plan_name: "Stop night", window_end: "time" }),
  summary({ id: "B-1", plan_name: "Old night" }),
];
await show(createElement(ReportPicker, {
  list: rows, listLoading: false, listErr: null, onRetry: () => {},
  sel: null, onSelect: () => {} }));
await act(async () => {
  container.querySelector("button[aria-expanded]")
    .dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true }));
});
await testAsync("the picker row of a stop-time report reads STOP TIME, an older one DAWN CUTOFF", () => {
  const a = byId("report-pick-A-1");
  const b = byId("report-pick-B-1");
  assert(a != null && b != null, `the picker rows are not rendered: ${text().slice(0, 200)}`);
  assert(/STOP TIME/.test(a.textContent) && !/DAWN CUTOFF/.test(a.textContent), a.textContent);
  assert(/DAWN CUTOFF/.test(b.textContent), b.textContent);
});

// ------------------------------------------------------- Now, last night
reportRows = [summary({ window_end: "time", plan_name: "Veil" })];
await act(async () => {
  useStore.setState({
    principal: { role: "operator", email: "op@rig",
      caps: ["view.status", "view.preview", "control.capture", "control.mount"] },
    sequence: { state: "idle" },
    resumeArm: { armed: null, hold: null, recovering: false, recovery: null },
    safety: { connected: true, streak: 0, reading: null },
    site: null, masters: [], toasts: [],
    status: { connected: { camera: { connected: true, name: "sim" } },
              looping: false, busy_lanes: [] },
  } as never);
});
await show(createElement(NowEmpty));
await testAsync("'Last night' on the empty Now screen reads stop time, not dawn cutoff", () => {
  const t = text();
  assert(/Last night: Veil/.test(t), `no Last night line (the fixture is wrong): ${t.slice(0, 300)}`);
  assert(/stop time\./.test(t) && !/dawn cutoff/i.test(t), `it reads: ${t.slice(0, 300)}`);
});

await act(async () => { root.unmount(); });
const total = passed + failed;
console.log(`w13_1ReportLabelDom.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
