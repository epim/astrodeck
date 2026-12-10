// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// refocusNow.test.tsx - SESSION / NOW's REFOCUS NOW control (#1460).
//
//   Run directly:  npx tsx src/next/hubs/session/__tests__/refocusNow.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// REFOCUS NOW posts `/api/sequence/refocus`: the live run serves it with its
// own autofocus at its next frame boundary. Offered only while a run is live or
// paused AND a focuser is on the rig; locked while a request is already owed;
// a refusal shows the server's own sentence.
//
// disk-reads: ui/src/api.ts, ui/src/api/, ui/src/components/, ui/src/lib/, ui/src/next/, ui/src/store.ts
// disk-reads: ui/src/ws.ts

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

interface Ask { url: string; method: string }
const asks: Ask[] = [];
let refusal: { status: number; body: unknown } | null = null;
g.fetch = async (url: any, init: any) => {
  const method = (init?.method ?? "GET").toUpperCase();
  asks.push({ url: String(url), method });
  if (method === "POST" && String(url).includes("/api/sequence/refocus") && refusal) {
    return { ok: false, status: refusal.status, statusText: "Conflict",
      headers: { get: () => "application/json" },
      json: async () => refusal!.body, text: async () => "" };
  }
  return { ok: true, status: 200, statusText: "OK",
    headers: { get: () => "application/json" },
    json: async () => ({ ok: true }), text: async () => "" };
};
const posts = () => asks.filter((a) => a.method === "POST" && a.url.includes("/api/sequence/refocus"));

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../store");
const { RunControls } = await import("../now/RunControls");

let passed = 0;
let failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
const settle = async () => {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
};

const NOW = Date.now();
const FOCUSER = { connected: { focuser: { connected: true, name: "sim" } }, looping: false };
const NO_FOCUSER = { connected: { camera: { connected: true, name: "sim" } }, looping: false };

function seed(state: string, status: unknown, pending?: boolean): void {
  act(() => {
    useStore.setState({
      principal: { role: "operator", email: null, caps: ["view.status", "view.preview", "control.mount"] },
      wsPhase: "up", wsConnected: true, equipConnected: true,
      toasts: [],
      status,
      sequence: {
        state, plan_name: "Tonight", target: "NGC 7000",
        ...(pending === undefined ? {} : { refocus_pending: pending }),
        progress: { frames_done: 3, frames_total: 10, percent: 30, elapsed_s: 60,
          rejected: 0, eta_s: 600, eta_confident: true, server_now_ms: NOW },
      },
    } as never);
  });
}

const container = win.document.getElementById("root") as any;
const root = createRoot(container);
const byId = (id: string) => container.querySelector(`[data-testid="${id}"]`) as any;
const click = async (el: any) => {
  assert(el != null, "click: the element is not there");
  await act(async () => {
    el.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true }));
  });
  await settle();
};

seed("running", FOCUSER);
await act(async () => { root.render(createElement(RunControls)); });
await settle();

await test("the controls row rendered - the precondition", () => {
  assert(byId("now-run-controls") != null && byId("now-pause") != null,
    "no run controls: the fixture is wrong, not the component");
});

await test("REFOCUS NOW is offered on a live run with a focuser; a press posts once", async () => {
  assert(byId("now-refocus") != null, "no REFOCUS NOW on a running run with a focuser");
  await click(byId("now-refocus"));
  assert(posts().length === 1, `expected one POST /api/sequence/refocus, got ${posts().length}`);
});

await test("it is offered on a paused run, and absent without a focuser or without a run", async () => {
  seed("paused", FOCUSER); await settle();
  assert(byId("now-refocus") != null, "not offered on a paused run");
  seed("running", NO_FOCUSER); await settle();
  assert(byId("now-refocus") == null, "offered on a rig with no focuser");
  seed("idle", FOCUSER); await settle();
  assert(byId("now-refocus") == null, "offered with no run");
});

await test("it is locked while a refocus is pending, and a press posts nothing", async () => {
  seed("running", FOCUSER, true); await settle();
  const el = byId("now-refocus");
  assert(el != null, "not rendered while pending");
  assert(el.getAttribute("aria-disabled") === "true", "not locked while refocus_pending");
  const before = posts().length;
  await click(el);
  assert(posts().length === before, "a locked press reached the server");
});

await test("a refusal shows the server's own sentence", async () => {
  seed("running", FOCUSER, false); await settle();
  refusal = { status: 409, body: { detail: { detail: "this rig has no focuser, so the run cannot refocus",
    code: "refocus_refused" } } };
  await click(byId("now-refocus"));
  const toasts = (useStore.getState() as any).toasts as { title: string; detail?: string }[];
  assert(toasts.some((t) => /409/.test(t.title) && /no focuser/.test(t.detail ?? "")),
    `the 409 sentence was not shown: ${JSON.stringify(toasts)}`);
  refusal = null;
});

act(() => { root.unmount(); });
const total = passed + failed;
console.log(`refocusNow.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
