// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20EngineBehind.test.tsx - both UIs' update panels say, in one line, that the
// native engine is behind the release and must be reinstalled with the server
// stopped, when `engine.match` is false (#1470).
//
//   Run directly:  npx tsx src/components/settings/__tests__/w20EngineBehind.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// Controls: a matching engine, no engine installed (`match` null, an optional
// wheel) and a reply with no `engine` object at all say nothing.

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
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement", "Element",
  "Node", "Event", "CustomEvent", "MouseEvent", "localStorage", "sessionStorage",
  "requestAnimationFrame", "cancelAnimationFrame", "getComputedStyle", "location",
  "matchMedia", "WebSocket", "ResizeObserver",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const BASE = {
  current: "0.3.52", latest: "0.3.52", update_available: false, phase: "idle",
  progress: 0, last_check_ts: null, channel: "stable", notes_md: "",
  can_apply: false, apply_blocked_reason: "no update available", supervised: true,
  last_result: null, error: null,
};
const ENGINE_BEHIND = {
  expected: 2, installed: 1, status: "behind", match: false, wheel_version: "0.1.0",
  message: "native engine is behind this release: installed is API 1, this release expects API 2.",
};
const ENGINE_MATCH = {
  expected: 2, installed: 2, status: "match", match: true, wheel_version: "0.2.0",
  message: "native engine API 2 (expected 2)",
};
const ENGINE_ABSENT = {
  expected: 2, installed: null, status: "absent", match: null, wheel_version: null,
  message: "no native engine installed (optional)",
};
const UPDATE_CONFIG = {
  enabled: true, auto_check: true, check_interval_hours: 24, channel: "stable",
  repo: "epim/astrodeck", signing_pubkey: "AAAApubkey", health_timeout_s: 60,
  last_check_ts: null,
};
let reply: Record<string, unknown> = { ...BASE };
g.fetch = async (url: string) => {
  const body = String(url).includes("/api/update/status") ? reply : {};
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../store");
const UpdatePanel = (await import("../UpdatePanel")).default;
const { UpdateEditor } = await import("../../../next/hubs/settings/tuning/system");

let passed = 0;
let failed = 0;
const failures: string[] = [];
async function testAsync(name: string, fn: () => Promise<void>): Promise<void> {
  try { await fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
const flush = async () => { for (let i = 0; i < 8; i++) await act(async () => { await Promise.resolve(); }); };

const container = win.document.getElementById("root") as any;
let rootRef: ReturnType<typeof createRoot> | null = null;
async function mount(el: unknown, status: Record<string, unknown>): Promise<void> {
  reply = status;
  if (rootRef) act(() => { rootRef!.unmount(); });
  act(() => {
    useStore.setState({
      principal: { role: "admin", email: null, caps: ["view.status", "system.update"] },
      authGate: "open", wsPhase: "up", toasts: [], confirm: null,
      sequence: { state: "idle" },
      config: { update: UPDATE_CONFIG } as never,
      update: status as never,
      status: { connected: {}, looping: false, busy: null, busy_lanes: [] },
    } as never);
  });
  rootRef = createRoot(container);
  await act(async () => { rootRef!.render(el as never); });
  await flush();
}
const q = (sel: string) => container.querySelector(sel) as any;
const text = (): string => (container.textContent || "").replace(/\s+/g, " ");

const PANELS: Array<[string, () => unknown, string]> = [
  ["classic UpdatePanel", () => createElement(UpdatePanel), '[data-testid="update-engine-behind"]'],
  ["next UpdateEditor", () => createElement(UpdateEditor as any), '[data-testid="update-engine-behind"]'],
];

for (const [name, make, sel] of PANELS) {
  await testAsync(`${name}: a behind engine gets one line saying reinstall with the server stopped`, async () => {
    await mount(make(), { ...BASE, engine: ENGINE_BEHIND });
    const line = q(sel);
    assert(line != null, "no engine line while engine.match is false");
    assert(/engine is behind/i.test(line.textContent || ""), `the line does not say behind: ${line.textContent}`);
    assert(/reinstalled with the server stopped/i.test(line.textContent || ""),
      `the line does not say how to fix it: ${line.textContent}`);
    assert(container.querySelectorAll(sel).length === 1, "the engine line is printed more than once");
  });
  await testAsync(`${name}: CONTROL a matching engine says nothing`, async () => {
    await mount(make(), { ...BASE, engine: ENGINE_MATCH });
    assert(q(sel) == null && !/native engine/i.test(text()), "a matching engine printed a warning");
  });
  await testAsync(`${name}: CONTROL no engine installed, or no engine object, says nothing`, async () => {
    await mount(make(), { ...BASE, engine: ENGINE_ABSENT });
    assert(q(sel) == null, "an absent (optional) engine printed a warning");
    await mount(make(), { ...BASE });
    assert(q(sel) == null, "a reply with no engine object printed a warning");
  });
}

act(() => { rootRef!.unmount(); });
const total = passed + failed;
for (const f of failures) console.error(f);
console.log(`w20EngineBehind: ${passed}/${total} passed`);

export { passed, failed, total };
export const result = { passed, failed, total };
