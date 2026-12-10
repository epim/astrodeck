// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20_12PolarDriftDom.test.tsx - the DRIFT METHOD choice on both Polar screens
// (#1449), mounted.
//
//   Run directly:  npx tsx src/views/__tests__/w20_12PolarDriftDom.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// WHAT IS UNDER TEST. A drift run publishes on the same `polar` event as a
// three-point run, with zeros for az_error, alt_error and total_error: they
// mean nothing, and the answer is the words in `polar.drift`. So the screens
// must (1) offer the method and post the hold the operator chose, (2) never
// read a running or finished drift run as a three-point reading (no "0.0',
// excellent", no "nothing was aligned", no measure-to-adjust tiles), and (3)
// show the server's words and arrow for each axis verbatim.

/* eslint-disable @typescript-eslint/no-explicit-any */

const { JSDOM } = await import("jsdom");
const dom = new JSDOM(
  `<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/#/rig/devices/mount/polar", pretendToBeVisual: true },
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

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "HTMLSelectElement", "Element", "Node", "Event", "CustomEvent", "MouseEvent",
  "KeyboardEvent", "PointerEvent", "Image", "localStorage", "getComputedStyle",
  "matchMedia", "WebSocket", "requestAnimationFrame", "cancelAnimationFrame",
  "ResizeObserver",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const asked: Array<{ method: string; url: string; body: any }> = [];
g.fetch = async (url: string, init?: { method?: string; body?: string }) => {
  asked.push({
    method: init?.method ?? "GET", url: String(url),
    body: init?.body ? JSON.parse(init.body) : undefined,
  });
  if (String(url).includes("/api/drivers")) {
    return { ok: true, status: 200, statusText: "OK", json: async () => ({ roles: [], drivers: [] }) };
  }
  return { ok: true, status: 200, statusText: "OK", json: async () => ({ started: true }) };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../store");
const PolarView = (await import("../PolarView")).default;
const { PolarSheet } = await import("../../next/hubs/rig/sheets/polar");

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }

const OPERATOR = {
  role: "operator", email: "op@rig",
  caps: ["view.status", "view.preview", "control.capture", "control.mount"],
};
const VIEWER = { role: "viewer", email: null, caps: ["view.status", "view.preview"] };

const base = {
  az_error: 0, alt_error: 0, total_error: 0, progress: 0, message: "",
  source: "native",
};
const IDLE = { ...base, state: "idle" };
const RUNNING = {
  ...base, state: "running", method: "drift", phase: "drift", progress: 0.3,
  message: "field 1 of 2: holding still while the mount tracks, 2:10 left",
  drift: { stage: "start", seconds: 180 },
};
const AZ_WORDS = "Azimuth: turn the azimuth knob so the polar axis moves west, about 2 degrees.";
const ALT_WORDS = "Altitude: lower the polar axis with the altitude knob, about 1 degree.";
const NOTE = "This is a coarse figure from two fields held for 3 minutes each.";
const DONE = {
  ...base, state: "done", method: "drift", phase: "drift", progress: 1,
  message: "drift measurement complete",
  drift: {
    stage: "done", seconds: 180, coarse: true, note: NOTE,
    summary: `${AZ_WORDS} ${ALT_WORDS} ${NOTE}`,
    az: { turn: "west", degrees: 2, direction: "left_west", words: AZ_WORDS },
    alt: { turn: "lower", degrees: 1, direction: "down", words: ALT_WORDS },
  },
};

function seed(polar: Record<string, unknown>, principal = OPERATOR): void {
  act(() => {
    useStore.setState({
      status: {
        connected: { telescope: { connected: true, name: "ZWO AM5N" } },
        looping: false, busy_lanes: [], busy: null,
        backend_links: [{ role: "telescope", connected: true, error: null }],
        mount: { tracking: true, parked: false, slewing: false, can_find_home: true },
        meridian: { status: "counting", hours_to_flip: 1.6, flip_enabled: true, pier_side: "east" },
      },
      equipConnected: true, wsPhase: "up", principal, polar, logs: [], toasts: [],
      config: { providers: { autofocus: "auto", polar_align: "auto", solve: "auto", guide: "auto" } },
    } as never);
  });
}

const container = win.document.getElementById("root") as any;
let rootRef: ReturnType<typeof createRoot> | null = null;
function mount(node: any): void {
  if (rootRef) act(() => { rootRef!.unmount(); });
  rootRef = createRoot(container);
  act(() => { rootRef!.render(node); });
}
const settle = async () => {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
};
const q = (sel: string) => container.querySelector(sel) as any;
const text = () => (container.textContent || "") as string;
const click = (node: any) => {
  assert(node != null, "click target missing");
  act(() => { node.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
};
const inert = (b: any) => !!b && (b.disabled === true || b.getAttribute("aria-disabled") === "true");
const driftPosts = () => asked.filter((a) => a.method === "POST" && a.url.includes("/api/polar/drift/start"));
function choose(select: any, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(win.HTMLSelectElement.prototype, "value")!.set!;
  act(() => {
    setter.call(select, value);
    select.dispatchEvent(new win.Event("change", { bubbles: true }));
  });
}

// ============================================================ the classic screen
seed(IDLE);
mount(createElement(PolarView));

test("classic: the Align screen offers the drift method beside Start", () => {
  const section = q("[data-polar-drift]");
  assert(section != null, "no drift section on the Control panel");
  assert(/Drift method/.test(section.textContent), "the section is not named");
  assert(/cannot turn its RA axis alone/.test(section.textContent),
    "the section does not say who it is for");
  const select = q("#polar-drift-hold");
  assert(select != null && select.value === "180", "the hold does not default to three minutes");
  const btn = q("[data-polar-drift-start]");
  assert(btn != null && !inert(btn), "the drift button is not usable for an operator");
});

asked.length = 0;
click(q("[data-polar-drift-start]"));
await settle();
test("classic: the button posts the default hold", () => {
  assert(driftPosts().length === 1 && driftPosts()[0].body.seconds === 180,
    `default hold not posted: ${JSON.stringify(asked)}`);
});

seed(IDLE);
mount(createElement(PolarView));
choose(q("#polar-drift-hold"), "300");
asked.length = 0;
click(q("[data-polar-drift-start]"));
await settle();
test("classic: a different hold is the one sent", () => {
  assert(driftPosts().length === 1 && driftPosts()[0].body.seconds === 300,
    `the chosen hold was not sent: ${JSON.stringify(asked)}`);
});

seed(RUNNING);
mount(createElement(PolarView));
test("classic: a running drift run is not read as a three-point reading", () => {
  assert(!/Not started/.test(text()), "a live drift run reads 'Not started'");
  assert(/Measuring drift/.test(text()), "nothing says a drift measurement is under way");
  assert(q('[aria-label^="solve 1"]') == null,
    "the three-point measure-to-adjust tiles are shown for a drift run");
  assert(inert(q("[data-polar-drift-start]")), "the drift button is live during a run");
  assert(/holding still while the mount tracks/.test(text()),
    "the step line the server publishes is not on screen");
});

seed(DONE);
mount(createElement(PolarView));
test("classic: a finished drift run shows the server's words and arrows, and no verdict", () => {
  const result = q("[data-polar-drift-result]");
  assert(result != null, "no drift answer on a finished run");
  assert(result.textContent.includes(AZ_WORDS), "the azimuth words are not shown verbatim");
  assert(result.textContent.includes(ALT_WORDS), "the altitude words are not shown verbatim");
  assert(result.textContent.includes(NOTE), "the coarse-figure note is missing");
  assert(result.textContent.includes("◀") && result.textContent.includes("▼"),
    "the arrows from the server's direction tokens are missing");
  assert(!/aligned to/.test(text()), "a drift run is printed as 'aligned to ...'");
  assert(!/before any error was measured/.test(text()),
    "a finished drift run is described as a session that measured nothing");
  assert(!/Excellent|Keep going|Good - keep refining/.test(text()),
    "a three-point verdict is printed over a drift run's zero");
});

seed(IDLE, VIEWER as any);
mount(createElement(PolarView));
asked.length = 0;
click(q("[data-polar-drift-start]"));
await settle();
test("classic: a viewer cannot start one and sends nothing", () => {
  assert(inert(q("[data-polar-drift-start]")), "the drift button is live for a viewer");
  assert(driftPosts().length === 0, "a viewer's press reached the rig");
});

const { PolarQuickBar } = await import("../../components/PolarQuickBar");
seed(DONE);
mount(createElement(PolarQuickBar, { polar: DONE as any }));
test("quick bar: a finished drift run has no green dot and no number", () => {
  assert(q(".bg-good") == null, "a finished drift run shows the green done dot");
  assert(!/\u2014/.test(text()), "a finished drift run shows the em-dash number");
  assert(/drift measured/.test(text()), "the bar does not say the drift run finished");
});
mount(createElement(PolarQuickBar, { polar: { ...DONE, method: undefined, total_error: 1.2 } as any }));
test("quick bar: a three-point done keeps its green dot and number", () => {
  assert(q(".bg-good") != null, "the three-point done dot is gone");
  assert(/1\.2/.test(text()), "the three-point number is gone");
});

// ============================================================ the #/next sheet
seed(IDLE);
mount(createElement(PolarSheet as any, { params: {}, depth: 1 }));

test("next: the Polar sheet offers the drift method with a hold choice", () => {
  const card = q('[data-testid="polar-drift"]');
  assert(card != null, "no drift card on the sheet");
  assert(/DRIFT METHOD/.test(card.textContent), "the card is not named");
  assert(q('[data-testid="polar-drift-hold"]').value === "180", "the hold does not default to 3 minutes");
  assert(!inert(q('[data-testid="polar-drift-start"]')), "the drift button is locked for an operator");
});

choose(q('[data-testid="polar-drift-hold"]'), "480");
asked.length = 0;
click(q('[data-testid="polar-drift-start"]'));
await settle();
test("next: the button posts the hold that was chosen", () => {
  assert(driftPosts().length === 1 && driftPosts()[0].body.seconds === 480,
    `the chosen hold was not sent: ${JSON.stringify(asked)}`);
});

seed(RUNNING);
mount(createElement(PolarSheet as any, { params: {}, depth: 1 }));
test("next: a running drift run says so and shows no three-point phase", () => {
  assert(/measuring drift/.test(text()), "the header does not say a drift run is measuring");
  assert(q('[data-testid="polar-phase"]') == null, "the measure-to-adjust card is shown for a drift run");
  assert(!/adjusting - turn the bolts/.test(text()), "a drift run is told to turn the bolts");
  assert(inert(q('[data-testid="polar-drift-start"]')), "the drift button is live during a run");
});

seed(DONE);
mount(createElement(PolarSheet as any, { params: {}, depth: 1 }));
test("next: a finished drift run shows the words, the note and no verdict", () => {
  const result = q('[data-testid="polar-drift-result"]');
  assert(result != null, "no drift answer on a finished run");
  assert(result.textContent.includes(AZ_WORDS) && result.textContent.includes(ALT_WORDS),
    "the words are not shown verbatim");
  assert(result.textContent.includes(NOTE), "the coarse-figure note is missing");
  assert(/drift measured/.test(text()), "the header does not say the drift run finished");
  assert(q('[data-testid="polar-summary"]') == null,
    "the three-point session summary is shown for a drift run");
  assert(!/Excellent|Keep going/.test(text()), "a three-point verdict is shown over a drift run");
});

seed(IDLE, VIEWER as any);
mount(createElement(PolarSheet as any, { params: {}, depth: 1 }));
asked.length = 0;
click(q('[data-testid="polar-drift-start"]'));
await settle();
test("next: a viewer's drift button is honest-disabled and sends nothing", () => {
  const b = q('[data-testid="polar-drift-start"]');
  assert(b.getAttribute("aria-disabled") === "true", "the drift button is not disabled for a viewer");
  assert(/needs operator or admin access/.test(b.getAttribute("title") || ""),
    "the disabled button does not say who may press it");
  assert(driftPosts().length === 0, "a viewer's press reached the rig");
});

await act(async () => { rootRef!.unmount(); });
const total = passed + failed;
console.log(`w20_12PolarDriftDom.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
