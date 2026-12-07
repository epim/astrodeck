// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w14_4GuideScaleNext.test.tsx - the #/next half of WP 14.4 (#1284): the guide
// camera pixel size field on the Optics sheet, and the "no guide scale" notice
// in each #/next place a guide RMS ceiling is set (the flow editor's rule, the
// Imaging standards "Reject above" row, the plan editor's automation row).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/next/hubs/settings/__tests__/w14_4GuideScaleNext.test.tsx   (from ui/)
//
// Real components, the real store, jsdom by hand. The sentences are the ones
// `lib/guideScaleNotice.ts` owns; the cases below pin WHERE each shows and when
// it must not.
//
// NAMED MUTANTS (each shown red): the notice shown without the rule's `When`
// ("Guide RMS above") check in FlowNodeEditor; the notice shown while a
// connected guider reports arcsec (`liveArcsec` ignored in guideScaleNotice);
// the Optics sheet writing the pixel size into the wrong key; the plan
// automation row without its notice; the runaway figure not ten times the
// ceiling.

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
  { url: "http://local/#/settings/general/optics", pretendToBeVisual: true },
);
const win = dom.window as any;
win.matchMedia = () => ({
  matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {},
});
win.WebSocket = class { close() {} addEventListener() {} send() {} };
win.Element.prototype.setPointerCapture = function () { /* jsdom has none */ };
win.Element.prototype.releasePointerCapture = function () { /* jsdom has none */ };
win.isSecureContext = true;
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "HTMLSelectElement", "Element", "Node", "Event", "CustomEvent", "MouseEvent",
  "KeyboardEvent", "FocusEvent", "localStorage", "sessionStorage",
  "getComputedStyle", "matchMedia", "WebSocket", "requestAnimationFrame",
  "cancelAnimationFrame", "DOMException",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

const asked: string[] = [];
let putOptics: any = null;
const ok = (data: unknown) => ({
  ok: true, status: 200, statusText: "OK", json: async () => data,
});
g.fetch = async (url: any, init: any) => {
  const u = String(url);
  const method = String(init?.method ?? "GET").toUpperCase();
  asked.push(`${method} ${u}`);
  if (u.includes("/api/optics") && method === "PUT") {
    putOptics = JSON.parse(String(init?.body ?? "null"));
    return ok({});
  }
  if (u.includes("/api/config")) return ok(CONFIG);
  return ok({});
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../store");
const { OpticsSheet } = await import("../sheets/OpticsSheet");
const { StandardsEditor } = await import("../tuning/files/StandardsEditor");
const { FlowNodeEditor } = await import("../../session/flows/inspector/index");
const { PlanAutomationSection } = await import("../../session/plan/automation/index");
const { FLOWS_INIT } = await import("../../../../components/flows/flowsSlice");
const { createParams } = await import("../../../../components/flows/nodeDefs");

let passed = 0;
let failed = 0;
const failures: string[] = [];
async function testAsync(name: string, fn: () => Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: unknown, msg: string): void { if (!cond) throw new Error(msg); }
function eq<T>(got: T, want: T, msg: string): void {
  if (got !== want) throw new Error(`${msg} (expected ${String(want)}, got ${String(got)})`);
}
const settle = async () => {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
};
const container = win.document.getElementById("root") as any;
const root = createRoot(container);
const render = async (el: any): Promise<void> => {
  await act(async () => { root.render(el); });
  await settle();
};
const clearTree = async (): Promise<void> => {
  await act(async () => { root.render(null); });
  await settle();
};
const q = (sel: string) => container.querySelector(sel) as any;
const qa = (sel: string) => Array.from(container.querySelectorAll(sel)) as any[];
const byId = (id: string) => q(`[data-testid="${id}"]`);
const click = (el: any) => {
  act(() => { el.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
};
const typeInto = async (el: any, value: string) => {
  const setter = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, "value")!.set!;
  await act(async () => {
    setter.call(el, value);
    el.dispatchEvent(new win.Event("input", { bubbles: true }));
  });
};

const ALL_CAPS = [
  "view.status", "view.preview", "config.safety", "config.site_optics",
  "config.backend", "control.capture", "control.mount",
];
const OPTICS = {
  focal_length_mm: 530, pixel_size_um: 3.76, sensor_width_px: 6248,
  sensor_height_px: 4176, auto_from_camera: true, guide_focal_length_mm: 240,
  telescope_name: "Askar FRA400", aperture_mm: 0, reducer: 1,
  guide_pixel_size_um: null,
};
const NO_SCALE = { known: false, missing: ["guide_focal_length_mm", "guide_pixel_size_um"], applies: true };
const CONFIG: any = {
  version: 42, site: { is_default: false, horizon_min_deg: 25 }, optics: OPTICS,
  optics_computed: {
    have_optics: true, source: "config", focal_length_mm: 530, pixel_size_um: 3.76,
    sensor_width_px: 6248, sensor_height_px: 4176, image_scale_arcsec_px: 1.46,
    fov_w_deg: 2.54, fov_h_deg: 1.7, fov_diag_deg: 3.06, aperture_mm: 0, reducer: 1,
    f_ratio: null,
  },
  active_profile_id: null,
  safety: {}, escalation: {}, alerts: [], deadman_url: "",
  providers: { autofocus: "auto", polar_align: "auto", solve: "auto", guide: "auto" },
  guide_scale: NO_SCALE,
};

const COND = (when: string): any => ({
  id: "c1", type: "condition", x: 0, y: 0, params: { ...createParams("condition"), when },
});

const PLAN = {
  name: "p", targets: [{
    id: "t1", name: "NGC 7331", ra_hours: 22.6, dec_deg: 34.4, center: true,
    autofocus_first: true, calibration: false,
    steps: [{ id: "s1", filter: "Ha", exposure_s: 300, gain: 100, offset: 30, binning: 1, count: 6, frame_type: "Light" }],
  }],
  guide: true, dither_every: 5, dither_pixels: 3, autofocus_every: 20, cool_to: -10,
  cool_timeout_s: null, apply_filter_offsets: true, refocus_on_temp_delta_c: 1.5,
  meridian_flip: true, recover_guiding: true, hfr_reject_factor: 1.6,
  park_when_done: true, warm_cooler_when_done: true, safety_check: true,
  meridian_flip_warn_min: 15, count_mode: "attempts", min_stars: 25,
  max_guide_rms: 1.2, max_consecutive_rejects: 3, max_consecutive_rejects_night: 8,
  max_eccentricity: 0.65, instructions: [],
};

function seed(over: Record<string, unknown> = {}, cfg: Record<string, unknown> = {}): void {
  useStore.setState({
    config: { ...CONFIG, ...cfg },
    status: null, guide: null,
    principal: { role: "admin", email: "a@example.com", caps: ALL_CAPS },
    authGate: "open", wsPhase: "up", equipConnected: true, preview: null, toasts: [],
    plan: JSON.parse(JSON.stringify(PLAN)),
    sequence: { state: "idle" },
    safety: { connected: true, reading: null, streak: 0 },
    flows: {
      ...FLOWS_INIT,
      record: { id: "f", name: "f", folder: "", tagline: "", graph: { nodes: [COND("Guide RMS above")], edges: [] },
        created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
      graph: { nodes: [COND("Guide RMS above"), { ...COND("HFR above"), id: "c2" }], edges: [] },
    },
    ...over,
  } as never);
}

const RULE_NO_SCALE =
  "No guide scale is set. If the guider reports pixels, this rule never fires. "
  + "Set the guide scope focal length and guide camera pixel size in Settings > Optics.";
const REJECT_NO_SCALE =
  "No guide scale is set. If the guider reports pixels, this only rejects a runaway over 50 px, "
  + "and every other frame is kept and recorded as not judged in arcsec. "
  + "Set the guide scope focal length and guide camera pixel size in Settings > Optics.";

// ----------------------------------------------------------- the Optics sheet
await clearTree();
seed();
await render(createElement(OpticsSheet));

await testAsync("optics sheet: the guide camera pixel size field is on the page, blank, and says who it is for", async () => {
  const px = byId("optics-guide-px");
  assert(px != null, "the sheet has no guide camera pixel size field");
  eq(px.value, "", "an unset pixel size is not blank");
  assert(/PHD2/.test(container.textContent) && /native guider reads its own camera/.test(container.textContent)
    && /NINA guider does not use this/.test(container.textContent),
    "the hint does not say it serves PHD2 only");
  const w = px.getBoundingClientRect ? px.getBoundingClientRect() : null;
  assert(w != null, "the field has no box");
});

await testAsync("optics sheet: a typed pixel size is saved under guide_pixel_size_um, and blank saves null", async () => {
  const px = byId("optics-guide-px");
  await typeInto(px, "3.75");
  asked.length = 0; putOptics = null;
  click(byId("optics-save"));
  await settle();
  assert(asked.includes("PUT /api/optics"), `SAVE did not PUT: ${asked.join(", ")}`);
  eq(putOptics?.optics?.guide_pixel_size_um, 3.75, "the pixel size on the wire");
  eq(putOptics?.optics?.guide_focal_length_mm, 240, "the focal length was disturbed");
  // blank
  await clearTree();
  seed({}, { optics: { ...OPTICS, guide_pixel_size_um: 3.75 } });
  await render(createElement(OpticsSheet));
  const again = byId("optics-guide-px");
  eq(again.value, "3.75", "a stored pixel size is not shown");
  await typeInto(again, "");
  putOptics = null;
  click(byId("optics-save"));
  await settle();
  eq(putOptics?.optics?.guide_pixel_size_um, null, "a blank box did not save null");
});

// ------------------------------------------------------------ the flow editor
const ruleNotice = () => qa('[data-testid="guide-scale-notice"]');

await testAsync("flow editor: the rule's threshold carries the notice, with the sentence", async () => {
  await clearTree();
  seed();
  await render(createElement(FlowNodeEditor as any, { id: "c1", variant: "column" }));
  const n = ruleNotice();
  eq(n.length, 1, "notices on the rule");
  eq(n[0].textContent, RULE_NO_SCALE, "the sentence");
  // directly under the Threshold row, before the Within row
  const html = container.innerHTML as string;
  assert(html.indexOf("guide-scale-notice") > html.indexOf("Threshold")
    && html.indexOf("guide-scale-notice") < html.indexOf("Within"),
    "the notice is not between Threshold and Within");
  const r = n[0].getBoundingClientRect();
  assert(r != null, "the notice has no box");
});

await testAsync("flow editor: only the Guide RMS rule, only when no scale is known, never over a live arcsec guider", async () => {
  await clearTree();
  seed();
  await render(createElement(FlowNodeEditor as any, { id: "c2", variant: "column" }));
  eq(ruleNotice().length, 0, "an HFR rule carries a guide scale notice");
  for (const [cfg, live, why] of [
    [{ guide_scale: { known: true, missing: [], applies: true } }, null, "the scale is known"],
    [{ guide_scale: { ...NO_SCALE, applies: false } }, null, "the profile reaches NINA"],
    [{ guide_scale: undefined }, null, "the server sent no readout"],
    [{}, { is_arcsec: true, rms_total: 1 }, "a connected guider reports arcsec"],
  ] as [any, any, string][]) {
    await clearTree();
    seed({ guide: live }, cfg);
    await render(createElement(FlowNodeEditor as any, { id: "c1", variant: "column" }));
    eq(ruleNotice().length, 0, `the notice showed although ${why}`);
  }
});

await testAsync("flow editor: one missing half names only that half", async () => {
  await clearTree();
  seed({}, { guide_scale: { known: false, missing: ["guide_pixel_size_um"], applies: true } });
  await render(createElement(FlowNodeEditor as any, { id: "c1", variant: "column" }));
  eq(ruleNotice()[0].textContent,
    "No guide scale is set. If the guider reports pixels, this rule never fires. "
    + "Set the guide camera pixel size in Settings > Optics.", "the one-half sentence");
});

// ----------------------------------------------------------------- standards
await testAsync("standards sheet: Reject above carries the reject sentence and no other row does", async () => {
  await clearTree();
  seed();
  await render(createElement(StandardsEditor));
  const n = ruleNotice();
  eq(n.length, 1, "notices on the sheet");
  eq(n[0].textContent, REJECT_NO_SCALE, "the sentence");
  const field = n[0].previousElementSibling;
  assert(field != null && (field.getAttribute("data-testid") === "standards-max_guide_rms"
    || field.querySelector('[data-testid="standards-max_guide_rms"]') != null),
    "the notice does not follow the Reject above field");
});

await testAsync("standards sheet: no notice when the reject is off", async () => {
  await clearTree();
  seed({}, { standards: { ...(CONFIG.standards ?? {}), max_guide_rms: 0, min_stars: 25 } });
  await render(createElement(StandardsEditor));
  eq(ruleNotice().length, 0, "a notice about a reject that is off");
});

// ---------------------------------------------------------------- plan editor
await testAsync("plan automation: the guide RMS row carries the reject sentence for ITS ceiling", async () => {
  await clearTree();
  seed();
  await render(createElement(PlanAutomationSection as any, { lockedReason: null, onExplain: () => {} }));
  click(qa('[data-testid="plan-automation-group"] button[aria-expanded]')
    .find((b: any) => /QUALITY/i.test(b.textContent)));
  await settle();
  const n = ruleNotice();
  eq(n.length, 1, "notices on the automation section");
  eq(n[0].textContent, REJECT_NO_SCALE.replace("over 50 px", "over 12 px"),
    "the sentence names the plan's 1.2 arcsec ceiling as 12 px");
  assert(n[0].parentElement.querySelector('[data-testid="plan-guard-max_guide_rms"]') != null,
    "the notice is not in the max_guide_rms row");
});

await testAsync("plan automation: a plan whose ceiling is 0 says nothing", async () => {
  await clearTree();
  seed({ plan: { ...JSON.parse(JSON.stringify(PLAN)), max_guide_rms: 0 } });
  await render(createElement(PlanAutomationSection as any, { lockedReason: null, onExplain: () => {} }));
  eq(ruleNotice().length, 0, "a notice about a reject that is off");
});

await clearTree();
act(() => { root.unmount(); });
const total = passed + failed;
console.log(`w14_4GuideScaleNext.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
