// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w14_4GuideScaleClassic.test.tsx - the classic half of WP 14.4 (#1284): the
// guide camera pixel size field on the Optics panel, and the "no guide scale"
// notice in each classic place a guide RMS ceiling is set (the flow editor's
// rule, Settings > Imaging standards "Reject above"), plus the pixels note on
// the Guide view.
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/w14_4GuideScaleClassic.test.tsx   (from ui/)
//
// Real components and the real store in jsdom. The sentences belong to
// `lib/guideScaleNotice.ts`; these cases pin where each shows and when it must
// not.
//
// NAMED MUTANTS (each shown red): the notice shown without the rule's `When`
// check in FlowInspector; the Optics panel writing the field under the wrong
// key; the Standards row without its notice; the pixels note always naming the
// focal length; the live-arcsec check or the ten-times-the-ceiling figure
// dropped from lib/guideScaleNotice.ts.

/* eslint-disable @typescript-eslint/no-explicit-any */
import { installAutoRaf } from "../../../testing/rafPolyfill";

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
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "HTMLSelectElement", "Element", "Node", "Event", "CustomEvent", "MouseEvent",
  "FocusEvent", "KeyboardEvent", "localStorage", "sessionStorage",
  "getComputedStyle", "matchMedia", "WebSocket",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
installAutoRaf(g);
g.IS_REACT_ACT_ENVIRONMENT = true;

let putOptics: any = null;
const ok = (data: unknown) => ({
  ok: true, status: 200, statusText: "OK", json: async () => data,
});
g.fetch = async (url: any, init: any) => {
  const u = String(url);
  const method = String(init?.method ?? "GET").toUpperCase();
  if (u.includes("/api/optics") && method === "PUT") {
    putOptics = JSON.parse(String(init?.body ?? "null"));
    return ok({});
  }
  if (u.includes("/api/config")) return ok(CONFIG);
  return ok({});
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../store");
const { FLOWS_INIT } = await import("../flowsSlice");
const { createParams } = await import("../nodeDefs");
const FlowInspector = (await import("../FlowInspector")).default;
const OpticsPanel = (await import("../../settings/OpticsPanel")).default;
const StandardsPanel = (await import("../../settings/StandardsPanel")).default;
const GuideView = (await import("../../../views/GuideView")).default;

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
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
};
const container = win.document.getElementById("root") as any;
const root = createRoot(container);
const render = async (el: any): Promise<void> => {
  await act(async () => { root.render(null); });
  await act(async () => { root.render(el); });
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
  "config.backend", "control.capture", "control.mount", "control.guide",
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
  active_profile_id: null, safety: {}, escalation: {}, alerts: [], deadman_url: "",
  providers: { autofocus: "auto", polar_align: "auto", solve: "auto", guide: "auto" },
  guide_scale: NO_SCALE,
};
const COND = (id: string, when: string): any => ({
  id, type: "condition", x: 0, y: 0, params: { ...createParams("condition"), when },
});

function seed(over: Record<string, unknown> = {}, cfg: Record<string, unknown> = {}): void {
  act(() => {
    useStore.setState({
      config: { ...CONFIG, ...cfg }, status: null, guide: null,
      principal: { role: "admin", email: "a@example.com", caps: ALL_CAPS },
      authGate: "open", wsPhase: "up", equipConnected: true, toasts: [],
      flows: {
        ...FLOWS_INIT,
        record: { id: "f", name: "f", folder: "", tagline: "",
          graph: { nodes: [COND("c1", "Guide RMS above")], edges: [] },
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        graph: { nodes: [COND("c1", "Guide RMS above"), COND("c2", "HFR above")], edges: [] },
      },
      ...over,
    } as never);
  });
}
const notices = () => qa('[data-testid="guide-scale-notice"]');

const RULE_NO_SCALE =
  "No guide scale is set. If the guider reports pixels, this rule never fires. "
  + "Set the guide scope focal length and guide camera pixel size in Settings > Optics.";
const REJECT_NO_SCALE =
  "No guide scale is set. If the guider reports pixels, this only rejects a runaway over 50 px, "
  + "and every other frame is kept and recorded as not judged in arcsec. "
  + "Set the guide scope focal length and guide camera pixel size in Settings > Optics.";

// ------------------------------------------------------------ the Optics panel
await testAsync("optics panel: the field is there, blank, and says it serves PHD2 only", async () => {
  seed();
  await render(createElement(OpticsPanel));
  const px = byId("optics-guide-px");
  assert(px != null, "the panel has no guide camera pixel size field");
  eq(px.value, "", "an unset pixel size is not blank");
  const t = container.textContent as string;
  assert(/Guide camera pixel size \(um\)/.test(t), "the field has no label");
  assert(/For a PHD2 guider with no pixel scale of its own\. A native guider reads its own camera; a NINA guider does not use this\./
    .test(String(byId("optics-guide-px-serves")?.textContent).replace(/\s+/g, " ")),
    "the visible note does not say who the field serves");
  assert(!/assumed 1/.test(t), "the focal length hint still claims an assumed 1 arcsec/px");
});

await testAsync("optics panel: a typed pixel size saves under guide_pixel_size_um; blank saves null", async () => {
  seed();
  await render(createElement(OpticsPanel));
  await typeInto(byId("optics-guide-px"), "3.75");
  const save = qa("button").find((b: any) => /Save optics/.test(b.textContent));
  assert(save != null, "no Save optics button");
  putOptics = null;
  click(save);
  await settle();
  eq(putOptics?.optics?.guide_pixel_size_um, 3.75, "the pixel size on the wire");
  eq(putOptics?.optics?.guide_focal_length_mm, 240, "the focal length was disturbed");
  seed({}, { optics: { ...OPTICS, guide_pixel_size_um: 3.75 } });
  await render(createElement(OpticsPanel));
  eq(byId("optics-guide-px").value, "3.75", "a stored pixel size is not shown");
  await typeInto(byId("optics-guide-px"), "");
  putOptics = null;
  click(qa("button").find((b: any) => /Save optics/.test(b.textContent)));
  await settle();
  eq(putOptics?.optics?.guide_pixel_size_um, null, "a blank box did not save null");
});

// ------------------------------------------------------------ the flow editor
await testAsync("flow inspector: the rule's threshold carries the notice, between Threshold and Within", async () => {
  seed();
  await render(createElement(FlowInspector as any, { variant: "sheet", nodeId: "c1" }));
  eq(notices().length, 1, "notices on the rule");
  eq(notices()[0].textContent, RULE_NO_SCALE, "the sentence");
  const html = container.innerHTML as string;
  assert(html.indexOf("guide-scale-notice") > html.indexOf("Threshold")
    && html.indexOf("guide-scale-notice") < html.indexOf("Within"),
    "the notice is not between Threshold and Within");
});

await testAsync("flow inspector: only the Guide RMS rule, only without a known scale, never over a live arcsec guider", async () => {
  seed();
  await render(createElement(FlowInspector as any, { variant: "sheet", nodeId: "c2" }));
  eq(notices().length, 0, "an HFR rule carries a guide scale notice");
  for (const [cfg, live, why] of [
    [{ guide_scale: { known: true, missing: [], applies: true } }, null, "the scale is known"],
    [{ guide_scale: { ...NO_SCALE, applies: false } }, null, "the profile reaches NINA"],
    [{ guide_scale: undefined }, null, "the server sent no readout"],
    [{}, { is_arcsec: true, rms_total: 1 }, "a connected guider reports arcsec"],
  ] as [any, any, string][]) {
    seed({ guide: live }, cfg);
    await render(createElement(FlowInspector as any, { variant: "sheet", nodeId: "c1" }));
    eq(notices().length, 0, `the notice showed although ${why}`);
  }
});

// ----------------------------------------------------------------- standards
await testAsync("standards panel: Reject above carries the reject sentence, and nothing when the reject is off", async () => {
  seed();
  await render(createElement(StandardsPanel));
  eq(notices().length, 1, "notices on the panel");
  eq(notices()[0].textContent, REJECT_NO_SCALE, "the sentence");
  seed({}, { standards: { max_guide_rms: 0 } });
  await render(createElement(StandardsPanel));
  eq(notices().length, 0, "a notice about a reject that is off");
});

// ----------------------------------------------------------------- guide view
await testAsync("guide view: the pixels note names the missing half, not always the focal length", async () => {
  const guide = { guiding: true, rms_ra: 1, rms_dec: 1, rms_total: 1.4, snr: 20,
    recent: [], is_arcsec: false, image_scale: 0 };
  seed({ guide }, { guide_scale: { known: false, missing: ["guide_pixel_size_um"], applies: true } });
  await render(createElement(GuideView));
  const note = byId("guide-pixels-note");
  assert(note != null, "the guide view has no pixels note");
  eq(note.textContent, "RMS is in guide-camera pixels, not arcsec: the guide camera pixel size is not set.",
    "the pixels note");
});

act(() => { root.unmount(); });
const total = passed + failed;
console.log(`w14_4GuideScaleClassic.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
