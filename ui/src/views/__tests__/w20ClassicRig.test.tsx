// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20ClassicRig.test.tsx - the classic Mount and Polar pages: a Stop beside
// Home/Park and beside the alignment (#1474), and a stale polar number greyed
// with its age (`stale_age_s`).
//
//   Run directly:  npx tsx src/views/__tests__/w20ClassicRig.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.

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
win.Element.prototype.setPointerCapture = function () {};
win.Element.prototype.releasePointerCapture = function () {};
win.HTMLCanvasElement.prototype.getContext = () => null;

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event",
  "CustomEvent", "MouseEvent", "KeyboardEvent", "localStorage",
  "requestAnimationFrame", "cancelAnimationFrame", "getComputedStyle",
  "matchMedia", "WebSocket",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const posts: string[] = [];
g.fetch = async (url: string, init?: any) => {
  const path = String(url);
  if ((init?.method ?? "GET") === "POST") posts.push(path);
  return {
    ok: true, status: 200, statusText: "OK",
    json: async () => (path.includes("/api/catalog") ? [] : { started: "ok" }),
  } as any;
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../store");
const MountView = (await import("../MountView")).default;
const PolarView = (await import("../PolarView")).default;

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }

const OPERATOR = { role: "operator", email: null, caps: ["view.status", "control.mount"] };
const VIEWER = { role: "viewer", email: null, caps: ["view.status"] };

function seed(lanes: string[] = [], principal: unknown = OPERATOR, mount: Record<string, unknown> = {}): void {
  useStore.setState({
    status: {
      connected: { telescope: { connected: true, name: "Sim" } }, looping: false, mode: "sim",
      busy_lanes: lanes,
      mount: {
        ra_hours: 5.6, dec_deg: -5.4, ra_str: "05h35m", dec_str: "-05d23m",
        tracking: true, parked: false, slewing: false,
        can_find_home: true, can_set_tracking_rate: true, tracking_rate: "sidereal",
        ...mount,
      },
    },
    principal,
    polar: { state: "idle", az_error: 0, alt_error: 0, total_error: 0, progress: 0, message: "", source: "native" },
  } as never);
}

const container = win.document.getElementById("root") as any;
const root = createRoot(container);
async function mountView(view: any): Promise<void> {
  await act(async () => { root.render(createElement(view)); });
  await act(async () => { await new Promise((r) => setTimeout(r, 300)); });
}
const q = (sel: string): any => container.querySelector(sel);
const click = async (node: any): Promise<void> => {
  await act(async () => {
    node.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true }));
  });
};
async function publish(extra: Record<string, unknown>): Promise<void> {
  await act(async () => {
    useStore.setState({
      polar: {
        state: "running", phase: "adjusting", az_error: -2.1, alt_error: 6.0,
        total_error: 6.4, progress: 0.8, message: "", source: "native",
        reading_ts: 1, ...extra,
      },
    } as never);
  });
}

// ===================================================== the Mount page's Stop
seed(["goto"], OPERATOR, { slewing: true });
await mountView(MountView);

test("the Mount page has a Stop beside Home and Park", () => {
  const stop = q('[data-testid="mount-stop"]');
  assert(stop != null, "no Stop on the Mount page");
  assert(stop.parentElement === [...container.querySelectorAll("button")]
    .find((b: any) => /^Home$/.test((b.textContent || "").trim()))?.parentElement,
    "Stop is not in the row with Home");
});

posts.length = 0;
await click(q('[data-testid="mount-stop"]'));
test("Stop posts /api/mount/stop even while a goto holds the lane", () => {
  assert(!q('[data-testid="mount-stop"]').disabled, "Stop went dead during a goto");
  assert(posts.some((p) => p.includes("/api/mount/stop")), `Stop sent nothing: ${JSON.stringify(posts)}`);
});

seed([], VIEWER);
await mountView(MountView);
posts.length = 0;
await click(q('[data-testid="mount-stop"]'));
test("a viewer's Stop is dead and sends nothing", () => {
  assert(q('[data-testid="mount-stop"]').disabled === true, "a viewer can press Stop");
  assert(posts.length === 0, `a viewer's press reached the rig: ${JSON.stringify(posts)}`);
});

// ==================================================== the Polar page's Stop
seed([], OPERATOR);
await mountView(PolarView);
await publish({});
posts.length = 0;
await click(q('[data-testid="polar-stop-mount"]'));
test("the Polar page's Stop mount stops the session, then the mount", () => {
  const s = posts.findIndex((p) => p.includes("/api/polar/stop"));
  const m = posts.findIndex((p) => p.includes("/api/mount/stop"));
  assert(s >= 0, `the session was not stopped: ${JSON.stringify(posts)}`);
  assert(m >= 0, `the mount was not stopped: ${JSON.stringify(posts)}`);
  assert(s < m, `the mount was stopped before the session: ${JSON.stringify(posts)}`);
});

// ===================================================== the stale polar number
await publish({ stale_updates: 3, stale_age_s: 42 });
test("a stale polar number is greyed and says how old it is", () => {
  const total = q('[data-testid="polar-total"]');
  assert(total.getAttribute("data-stale") === "true", "the stale number is not marked stale");
  assert(/text-faint/.test(total.className) && !/text-accent/.test(total.className),
    `the stale number is not grey: ${total.className}`);
  const age = q('[data-testid="polar-stale-age"]');
  assert(age != null && /42 s old/.test(age.textContent || ""),
    `no age beside the stale number: ${age?.textContent}`);
});

await publish({ stale_updates: 3, stale_age_s: null });
test("a stale number with no published age is still grey and shows no age", () => {
  assert(q('[data-testid="polar-total"]').getAttribute("data-stale") === "true", "not marked stale");
  assert(q('[data-testid="polar-stale-age"]') == null, "an age is printed that nobody published");
});

await publish({ stale_updates: 0, stale_age_s: null });
test("CONTROL: a fresh number is not grey and shows no age", () => {
  const total = q('[data-testid="polar-total"]');
  assert(total.getAttribute("data-stale") == null, "a fresh number is marked stale");
  assert(/text-accent/.test(total.className), `a fresh number is not the accent colour: ${total.className}`);
  assert(q('[data-testid="polar-stale-age"]') == null, "a fresh number shows an age");
});

await act(async () => { root.unmount(); });
const total = passed + failed;
for (const f of failures) console.error(f);
console.log(`w20ClassicRig: ${passed}/${total} passed`);

export { passed, failed, total };
export const result = { passed, failed, total };
