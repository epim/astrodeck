// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20NextRig.test.tsx - the next UI's Mount and Polar sheets: a Stop beside FIND
// HOME / PARK and beside the alignment (#1474), and a stale polar number greyed
// with its age (`stale_age_s`).
//
//   Run directly:  npx tsx src/next/hubs/rig/__tests__/w20NextRig.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.

/* eslint-disable @typescript-eslint/no-explicit-any */

const { JSDOM } = await import("jsdom");
const dom = new JSDOM(
  `<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/#/rig/devices/mount", pretendToBeVisual: true },
);
const win = dom.window as any;
win.matchMedia = () => ({
  matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {},
});
win.WebSocket = class { close() {} addEventListener() {} send() {} };
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
win.Element.prototype.setPointerCapture = function () {};
win.Element.prototype.releasePointerCapture = function () {};
win.Element.prototype.hasPointerCapture = function () { return true; };

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "PointerEvent", "Image", "localStorage", "getComputedStyle", "matchMedia",
  "WebSocket", "requestAnimationFrame", "cancelAnimationFrame", "ResizeObserver",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const asked: string[] = [];
g.fetch = async (url: string, init?: { method?: string }) => {
  asked.push(`${init?.method ?? "GET"} ${String(url)}`);
  const path = String(url);
  const json = path.includes("/api/catalog") ? []
    : path.includes("/api/drivers") ? { roles: ["telescope"], drivers: [] } : {};
  return { ok: true, status: 200, statusText: "OK", json: async () => json };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../store");
const { MountSheet } = await import("../sheets/mount");
const { PolarSheet } = await import("../sheets/polar");

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
const settle = async () => {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
};

const OPERATOR = {
  role: "operator", email: "op@rig",
  caps: ["view.status", "view.preview", "view.site_derived", "control.capture",
    "control.mount", "control.guide"],
};
const VIEWER = { role: "viewer", email: null, caps: ["view.status", "view.preview"] };

function seed(lanes: string[], principal: unknown, polar: Record<string, unknown> = {}): void {
  act(() => {
    useStore.setState({
      status: {
        connected: { telescope: { connected: true, name: "ZWO AM5N" } },
        looping: false, busy_lanes: lanes, busy: null,
        backend_links: [{ role: "telescope", connected: true, error: null }],
        mount: {
          ra_hours: 20.5, dec_deg: 60.1, ra_str: "20h 30m", dec_str: "+60d 06m",
          alt: 62, az: 41, tracking: true, parked: false, slewing: lanes.includes("goto"),
          tracking_rate: "sidereal", can_set_tracking_rate: true, can_find_home: true,
        },
        meridian: { status: "counting", hours_to_flip: 1.63, flip_enabled: true, pier_side: "east" },
      },
      equipConnected: true, wsPhase: "up", principal,
      sequence: { state: "idle" },
      polar: {
        state: "idle", az_error: 0, alt_error: 0, total_error: 0,
        progress: 0, message: "", source: null, ...polar,
      },
      logs: [], toasts: [], mountOp: null, locked: false,
      config: { providers: { autofocus: "auto", polar_align: "auto", solve: "auto", guide: "auto" },
        safety: { solar_avoidance: true, solar_exclusion_deg: 30 } },
    } as never);
  });
}

const container = win.document.getElementById("root") as any;
let rootRef: ReturnType<typeof createRoot> | null = null;
function mountSheet(sheet: any, depth = 0): void {
  if (rootRef) act(() => { rootRef!.unmount(); });
  rootRef = createRoot(container);
  act(() => { rootRef!.render(createElement(sheet, { params: {}, depth })); });
}
const q = (sel: string) => container.querySelector(sel) as any;
function click(node: any): void {
  assert(node != null, "click target missing");
  act(() => { node.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
}
const posted = (needle: string) => asked.some((a) => a === `POST ${needle}`);

// ===================================================== the Mount sheet's Stop
seed(["goto"], OPERATOR);
mountSheet(MountSheet);
await settle();

test("the Mount sheet has a STOP MOUNT in the row with PARK and FIND HOME", () => {
  const stop = q('[data-testid="mount-stop"]');
  assert(stop != null, "no STOP MOUNT on the Mount sheet");
  assert(q('[data-testid="mount-actions"]').contains(stop), "STOP MOUNT is outside the action row");
  assert(q('[data-testid="mount-home"]') != null, "no FIND HOME beside it - the fixture is wrong");
});

asked.length = 0;
click(q('[data-testid="mount-stop"]'));
await settle();
test("STOP MOUNT posts /api/mount/stop while a goto holds the lane", () => {
  assert(q('[data-testid="mount-stop"]').getAttribute("aria-disabled") !== "true",
    "STOP MOUNT went dead during a goto");
  assert(posted("/api/mount/stop"), `STOP MOUNT sent nothing: ${JSON.stringify(asked)}`);
});

seed([], VIEWER);
mountSheet(MountSheet);
await settle();
asked.length = 0;
click(q('[data-testid="mount-stop"]'));
await settle();
test("a viewer's STOP MOUNT is locked and sends nothing", () => {
  assert(q('[data-testid="mount-stop"]').getAttribute("aria-disabled") === "true",
    "a viewer's STOP MOUNT is not locked");
  assert(!posted("/api/mount/stop"), `a viewer's press reached the rig: ${JSON.stringify(asked)}`);
});

// ==================================================== the Polar sheet's Stop
seed([], OPERATOR);
mountSheet(PolarSheet, 1);
await settle();
asked.length = 0;
click(q('[data-testid="polar-stop-mount"]'));
await settle();
test("the Polar sheet's STOP MOUNT stops the session, then the mount", () => {
  const s = asked.indexOf("POST /api/polar/stop");
  const m = asked.indexOf("POST /api/mount/stop");
  assert(s >= 0, `the session was not stopped: ${JSON.stringify(asked)}`);
  assert(m >= 0, `the mount was not stopped: ${JSON.stringify(asked)}`);
  assert(s < m, `the mount was stopped before the session: ${JSON.stringify(asked)}`);
});

// ===================================================== the stale polar number
const RUNNING = {
  state: "running", phase: "adjusting", total_error: 6.4, az_error: -2.1, alt_error: 6.0,
  reading_ts: 1,
};
seed([], OPERATOR, { ...RUNNING, stale_updates: 3, stale_age_s: 42 });
mountSheet(PolarSheet, 1);
await settle();
test("a stale polar number is greyed and says how old it is", () => {
  const total = q('[data-testid="polar-total"]');
  assert(total.getAttribute("data-stale") === "true", "the stale number is not marked stale");
  assert(/text-faint/.test(total.style.color), `the stale number is not grey: ${total.style.color}`);
  const age = q('[data-testid="polar-stale-age"]');
  assert(age != null && /42 s old/.test(age.textContent || ""),
    `no age beside the stale number: ${age?.textContent}`);
});

seed([], OPERATOR, { ...RUNNING, stale_updates: 3, stale_age_s: null });
mountSheet(PolarSheet, 1);
await settle();
test("a stale number with no published age is still grey and shows no age", () => {
  assert(q('[data-testid="polar-total"]').getAttribute("data-stale") === "true", "not marked stale");
  assert(q('[data-testid="polar-stale-age"]') == null, "an age is printed that nobody published");
});

seed([], OPERATOR, { ...RUNNING, stale_updates: 0, stale_age_s: null });
mountSheet(PolarSheet, 1);
await settle();
test("CONTROL: a fresh number is not grey and shows no age", () => {
  const total = q('[data-testid="polar-total"]');
  assert(total.getAttribute("data-stale") == null, "a fresh number is marked stale");
  assert(!/text-faint/.test(total.style.color), `a fresh number is grey: ${total.style.color}`);
  assert(q('[data-testid="polar-stale-age"]') == null, "a fresh number shows an age");
});

act(() => { rootRef!.unmount(); });
const total = passed + failed;
for (const f of failures) console.error(f);
console.log(`w20NextRig: ${passed}/${total} passed`);

export { passed, failed, total };
export const result = { passed, failed, total };
