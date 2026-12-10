// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20CameraTurnBannerDom.test.tsx - the #/next banner strip's camera-turn entry
// (#1387): shown only while `status.camera_turn.latched`, standing (no dismiss),
// and its CTA, ACKNOWLEDGE CAMERA TURN, POSTs /api/rotator-watch/acknowledge.
//
//   Run directly:  node --import ./test-css-stub.mjs --import tsx src/next/shell/__tests__/w20CameraTurnBannerDom.test.tsx
//
// NAMED MUTANT (applied to a byte backup, restored byte-identical):
//   K2 "no entry"  Banners.tsx: `if (cameraTurnLatched(status)) {` becomes
//      `if (false) {`.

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
const dom = new JSDOM(`<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/", pretendToBeVisual: true });
const win = dom.window as any;
win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {} });
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
win.scrollTo = () => {};
win.WebSocket = class { close() {} addEventListener() {} removeEventListener() {} send() {} };
const g = globalThis as any;
for (const k of ["window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "localStorage", "sessionStorage", "getComputedStyle", "matchMedia", "WebSocket",
  "ResizeObserver", "requestAnimationFrame", "cancelAnimationFrame", "location", "history"]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;
const posts: { url: string; method: string }[] = [];
g.fetch = async (url: any, init: any) => {
  const u = String(url);
  posts.push({ url: u, method: String(init?.method ?? "GET") });
  if (u === "/api/profiles") {
    return { ok: true, status: 200, statusText: "OK", headers: { get: () => "application/json" },
      json: async () => [{ id: "p1", name: "the rig" }], text: async () => "[]" };
  }
  return { ok: true, status: 200, statusText: "OK", headers: { get: () => "application/json" },
    json: async () => ({ acknowledged: true }), text: async () => "{}" };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../store");
const { Banners } = await import("../Banners");

let passed = 0, failed = 0;
const failures: string[] = [];
async function testAsync(name: string, fn: () => Promise<void>) {
  try { await fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(c: unknown, m: string) { if (!c) throw new Error(m); }
const byId = (id: string) => document.getElementById("root")!.querySelector(`[data-testid="${id}"]`) as any;
const settle = async () => { for (let i = 0; i < 4; i++) await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };

document.body.innerHTML = `<div id="root"></div>`;
const root = createRoot(document.getElementById("root")!);

const OPERATOR = { role: "operator", email: "o@b.c", caps: ["view.status", "control.capture"] };
const VIEWER = { role: "viewer", email: "v@b.c", caps: ["view.status"] };
function seed(principal: any, camera_turn?: { latched: boolean }) {
  act(() => { useStore.setState({
    wsPhase: "up", wsConnected: true, telemetryStale: false, equipConnected: true,
    principal, authMethods: { methods: [], first_run: false } as any,
    previews: [{ id: "f1" }] as any,
    site: { latitude: 10, longitude: 20, is_default: false, name: "test site" } as any,
    config: { version: 1,
      site: { latitude: 10, longitude: 20, is_default: false, name: "test site" },
      optics_computed: { have_optics: true, fov_w_deg: 1.2, fov_h_deg: 0.8 },
      active_profile_id: "p1", weather: { enabled: true } } as any,
    status: { connected: { camera: { name: "sim", kind: "sim", connected: true } },
      camera: { temperature: -10, can_cool: false }, mode: "sim",
      ...(camera_turn ? { camera_turn } : {}) } as any,
    safety: null, weather: null, runBanner: null, armedBannerDismissed: null,
    resumeArm: null, sequence: { state: "idle" } as any,
  } as never); });
}
async function render() {
  await act(async () => {
    root.render(createElement(Banners as any, {
      route: { hub: "rig", sub: "devices", sheets: [], params: {} }, nowMs: Date.now() }));
  });
  await settle();
}

await testAsync("control: not latched, or no key, shows no camera-turn banner", async () => {
  seed(OPERATOR, { latched: false });
  await render();
  assert(byId("banner-camera-turn") == null, "a banner with nothing latched");
  seed(OPERATOR, undefined);
  await render();
  assert(byId("banner-camera-turn") == null, "a banner on the strength of a missing key");
});

await testAsync("latched: the banner is there, standing, and its action acknowledges", async () => {
  seed(OPERATOR, { latched: true });
  await render();
  const b = byId("banner-camera-turn");
  assert(b != null, "no camera-turn banner for a latched stop");
  assert(String(b.textContent).includes("Imaging is stopped for tonight"), b.textContent);
  assert(String(b.textContent).includes("Acknowledge camera turn"), `no action: ${b.textContent}`);
  assert(b.querySelector('button[aria-label="Dismiss this notice"]') == null,
    "a standing stop can be dismissed");
  posts.length = 0;
  const btn = [...b.querySelectorAll("button")].find((el: any) => /Acknowledge camera turn/.test(el.textContent || ""));
  await act(async () => { (btn as any).click(); await new Promise((r) => setTimeout(r, 0)); });
  assert(posts.some((p) => p.method === "POST" && p.url.endsWith("/api/rotator-watch/acknowledge")),
    `no POST to /api/rotator-watch/acknowledge: ${JSON.stringify(posts)}`);
});

await testAsync("a viewer sees the stop and no action", async () => {
  seed(VIEWER, { latched: true });
  await render();
  const b = byId("banner-camera-turn");
  assert(b != null, "a viewer is not told the stop is latched");
  assert(!String(b.textContent).includes("Acknowledge camera turn"), "a viewer was offered the acknowledgement");
});

act(() => { root.unmount(); });
const total = passed + failed;
console.log(`w20CameraTurnBannerDom (next): ${passed}/${total} passed`);
for (const f of failures) console.error(f);
export const result = { passed, failed, total };
