// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// monitorRefocusDom.test.tsx - the classic Monitor's REFOCUS NOW (#1460).
//
//   Run directly:  npx tsx src/views/__tests__/monitorRefocusDom.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// The control asks the live run to refocus at its next frame boundary
// (`POST /api/sequence/refocus`). It is offered only while a run is live or
// paused AND a focuser is on the rig, it is locked while a request is already
// owed, and a refusal shows the server's own sentence.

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

interface Ask { url: string; method: string }
const asks: Ask[] = [];
let refusal: { status: number; body: unknown } | null = null;
win.fetch = async (url: any, init: any) => {
  const method = (init?.method ?? "GET").toUpperCase();
  asks.push({ url: String(url), method });
  if (method === "POST" && String(url).includes("/api/sequence/refocus") && refusal) {
    return { ok: false, status: refusal.status, json: async () => refusal!.body };
  }
  if (method === "POST") return { ok: true, status: 200, json: async () => ({}) };
  throw new Error("offline in this test");
};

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

let passed = 0;
let failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }

const FOCUSER = { connected: { focuser: { connected: true, name: "sim" } }, looping: false };
const NO_FOCUSER = { connected: { camera: { connected: true, name: "sim" } }, looping: false };

function seed(state: string, status: unknown, pending?: boolean): void {
  act(() => {
    useStore.setState({
      principal: { role: "admin", email: null, caps: ["view.status", "control.mount"] },
      wsConnected: true,
      status,
      toasts: [],
      sequence: {
        state, plan_name: "Tonight", target: "NGC 7000",
        ...(pending === undefined ? {} : { refocus_pending: pending }),
        progress: { frames_done: 3, frames_total: 10, percent: 30, elapsed_s: 60,
          rejected: 0, eta_s: 600, eta_confident: true },
      },
    } as never);
  });
}

const container = win.document.getElementById("root") as any;
const root = createRoot(container);
act(() => { root.render(createElement(MonitorView)); });
const btn = (): any => container.querySelector('[data-testid="monitor-refocus"]');
const posts = () => asks.filter((a) => a.method === "POST" && a.url.includes("/api/sequence/refocus"));
const settle = async () => { await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };

seed("running", FOCUSER);
await test("the fixture rendered a live run with its controls row", () => {
  assert(/RUNNING/.test(container.textContent || ""), "no RUNNING badge: the fixture is wrong");
  assert([...container.querySelectorAll("button")].some((b: any) => /Pause/.test(b.textContent)),
    "no Pause button: the controls row is not up");
});

await test("REFOCUS NOW is offered on a live run with a focuser, and a press posts once", async () => {
  assert(btn() != null, "no Refocus now button on a running run with a focuser");
  await act(async () => { btn().dispatchEvent(new win.MouseEvent("click", { bubbles: true })); });
  await settle();
  assert(posts().length === 1, `expected one POST /api/sequence/refocus, got ${posts().length}`);
});

await test("it is offered on a paused run too", () => {
  seed("paused", FOCUSER);
  assert(btn() != null, "no Refocus now button on a paused run");
});

await test("it is not offered without a focuser, nor with no run", () => {
  seed("running", NO_FOCUSER);
  assert(btn() == null, "offered on a rig with no focuser");
  seed("idle", FOCUSER);
  assert(btn() == null, "offered with no run");
});

await test("it is locked while a refocus is already pending, and a press posts nothing", async () => {
  seed("running", FOCUSER, true);
  assert(btn() != null && btn().disabled === true, "not disabled while refocus_pending");
  const before = posts().length;
  await act(async () => { btn().dispatchEvent(new win.MouseEvent("click", { bubbles: true })); });
  assert(posts().length === before, "a locked press reached the server");
});

await test("a refusal shows the server's own sentence", async () => {
  seed("running", FOCUSER, false);
  refusal = { status: 409, body: { detail: { detail: "this rig has no focuser, so the run cannot refocus",
    code: "refocus_refused" } } };
  await act(async () => { btn().dispatchEvent(new win.MouseEvent("click", { bubbles: true })); });
  await settle();
  await settle();
  const toasts = (useStore.getState() as any).toasts as { title: string; detail?: string }[];
  assert(toasts.some((t) => /409/.test(t.title) && /no focuser/.test(t.detail ?? "")),
    `the 409 sentence was not shown: ${JSON.stringify(toasts)}`);
  refusal = null;
});

act(() => { root.unmount(); });
const total = passed + failed;
console.log(`monitorRefocusDom.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
