// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20CameraTurnBannerDom.test.tsx - the classic root's camera-turn banner
// (#1387): shown only while the server says the stop is latched, with ONE
// action, ACKNOWLEDGE CAMERA TURN, which POSTs /api/rotator-watch/acknowledge.
//
//   Run directly:  node --import ./test-css-stub.mjs --import tsx src/components/__tests__/w20CameraTurnBannerDom.test.tsx
//
// NAMED MUTANT (applied to a byte backup, restored byte-identical):
//   K1 "the button posts nowhere"  lib/cameraTurn.ts: the path of
//      `acknowledgeCameraTurn` is changed to "/api/rotator-watch/ack".

/* eslint-disable @typescript-eslint/no-explicit-any */
const { JSDOM } = await import("jsdom");
const dom = new JSDOM(`<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/", pretendToBeVisual: true });
const win = dom.window as any;
win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {} });
win.WebSocket = class { close() {} addEventListener() {} send() {} };
const posts: { url: string; method: string }[] = [];
win.fetch = async (url: any, init: any) => {
  posts.push({ url: String(url), method: String(init?.method ?? "GET") });
  return { ok: true, status: 200, statusText: "OK",
    headers: { get: () => "application/json" },
    json: async () => ({ acknowledged: true }), text: async () => "{}" };
};
const g = globalThis as any;
for (const k of ["window", "document", "navigator", "HTMLElement", "Element", "Node",
  "Event", "CustomEvent", "MouseEvent", "KeyboardEvent", "localStorage",
  "getComputedStyle", "matchMedia", "WebSocket", "requestAnimationFrame",
  "cancelAnimationFrame", "fetch"]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const { createElement } = await import("react");
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../store");
const CameraTurnBanner = (await import("../CameraTurnBanner")).default;

let passed = 0, failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => Promise<void> | void) {
  try { await fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(c: unknown, m: string) { if (!c) throw new Error(m); }

const OPERATOR = { role: "operator", email: null, caps: ["view.status", "control.capture"] };
const VIEWER = { role: "viewer", email: null, caps: ["view.status"] };
const set = (principal: any, camera_turn?: { latched: boolean }) =>
  act(() => { useStore.setState({
    principal, status: { connected: {}, mode: "sim", ...(camera_turn ? { camera_turn } : {}) },
  } as never); });

const container = win.document.getElementById("root") as any;
const root = createRoot(container);
act(() => { root.render(createElement(CameraTurnBanner)); });
const banner = () => container.querySelector('[data-testid="camera-turn-banner"]') as any;
const ack = () => container.querySelector('[data-testid="camera-turn-ack"]') as any;

await test("control: not latched, and an older server with no key, show nothing", () => {
  set(OPERATOR, { latched: false });
  assert(banner() == null, "a banner with nothing latched");
  set(OPERATOR, undefined);
  assert(banner() == null, "a banner on the strength of a missing key");
});

await test("latched: the banner says imaging is stopped and an operator can acknowledge", async () => {
  set(OPERATOR, { latched: true });
  assert(banner() != null, "no banner for a latched stop");
  assert(String(banner().textContent).includes("Imaging is stopped for tonight"), banner().textContent);
  const b = ack();
  assert(b != null && /Acknowledge camera turn/.test(b.textContent), "no Acknowledge camera turn button");
  posts.length = 0;
  await act(async () => { b.click(); await new Promise((r) => setTimeout(r, 0)); });
  // K1 "the button posts nowhere", observed: the POST goes to .../ack, not .../acknowledge
  assert(posts.some((p) => p.method === "POST" && p.url.endsWith("/api/rotator-watch/acknowledge")),
    `no POST to /api/rotator-watch/acknowledge: ${JSON.stringify(posts)}`);
});

await test("a viewer sees the stop and no button", () => {
  set(VIEWER, { latched: true });
  assert(banner() != null, "a viewer is not told the stop is latched");
  assert(ack() == null, "a viewer was offered the acknowledgement");
});

act(() => { root.unmount(); });
const total = passed + failed;
console.log(`w20CameraTurnBannerDom (classic): ${passed}/${total} passed`);
for (const f of failures) console.error(f);
export const result = { passed, failed, total };
