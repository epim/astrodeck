// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// p4DialStopPx.test.tsx - the flow inspector's closed-list dial gives each stop
// a slot as wide as its longest label (#1400).
//
//   Run directly:  npx tsx src/next/hubs/session/flows/inspector/__tests__/p4DialStopPx.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `npx tsc --noEmit`.
//
// jsdom has no layout, so this file asserts the NUMBER `dialStopPx` returns and
// the inline width each rendered stop carries. That the labels' boxes do not
// intersect is measured in a real browser by `dial_stops_clear` in
// `tools/ui_probe/probe_w14_4_guide_scale.py`.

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
win.WebSocket = class { close() {} addEventListener() {} send() {} };
win.Element.prototype.setPointerCapture = function () { /* jsdom has none */ };
win.Element.prototype.releasePointerCapture = function () { /* jsdom has none */ };

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "FocusEvent", "localStorage", "sessionStorage", "getComputedStyle", "matchMedia",
  "WebSocket", "requestAnimationFrame", "cancelAnimationFrame", "location", "history",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;
g.fetch = async () => ({
  ok: false, status: 404, statusText: "Not Found",
  headers: { get: () => "application/json" }, json: async () => ({}), text: async () => "",
});

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../../../store");
const { NODE_DEFS } = await import("../../../../../../components/flows/nodeDefs");
const { FlowInspectorColumn } = await import("../index");
const { dialStopPx } = await import("../fieldModel");

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
async function testAsync(name: string, fn: () => Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function eq<T>(got: T, want: T, msg: string): void {
  if (got !== want) throw new Error(`${msg}\n  expected ${String(want)}\n  got      ${String(got)}`);
}

const container = win.document.getElementById("root") as any;
const root = createRoot(container);
const settle = async () => {
  for (let i = 0; i < 4; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  }
};
const tid = (t: string): any => container.querySelector(`[data-testid="${t}"]`);

const NODE_CAPTURE = {
  id: "n-cap", type: "capture" as const, x: 10, y: 20,
  params: { ...NODE_DEFS.capture.params },
};
const NODE_CONDITION = {
  id: "n-cond", type: "condition" as const, x: 200, y: 20,
  params: { ...NODE_DEFS.condition.params },
};

function seed(sel: string): void {
  act(() => {
    const s = useStore.getState();
    useStore.setState({
      authGate: "open",
      wsPhase: "up",
      principal: { role: "admin", email: null, caps: ["control.capture"] } as never,
      status: {} as never,
      flows: {
        ...s.flows,
        record: {
          id: "f1", name: "M31 LRGB", folder: "My flows", tagline: "",
          graph: { nodes: [], edges: [] }, created_ts: 0, updated_ts: 0,
          last_run: null, last_result: "", readonly: false,
        },
        graph: {
          nodes: [
            { ...NODE_CAPTURE, params: { ...NODE_CAPTURE.params } },
            { ...NODE_CONDITION, params: { ...NODE_CONDITION.params } },
          ],
          edges: [],
        },
        sel: { kind: "node" as const, id: sel },
        editNode: null,
        compiled: null,
      } as never,
    } as never);
  });
}

async function mountInspector(sel: string): Promise<void> {
  seed(sel);
  await act(async () => { root.render(createElement("div")); });
  await act(async () => { root.render(createElement(FlowInspectorColumn as any)); });
  await settle();
}

/** The inline width of every stop of the dial inside one field row. */
const stopWidths = (fieldKey: string): string[] =>
  Array.from(tid(`flow-field-${fieldKey}`).querySelectorAll(".nx-dial-stop"))
    .map((el: any) => String(el.style.width));

// ================================================== the number

test("the CONDITION 'When' labels need a 216 px slot: the longest is 24 characters", () => {
  eq(dialStopPx(["HFR above", "Guide RMS above", "Sensor temp off setpoint"]), 216,
    "the slot is not the longest label at the selected size plus the gap");
});

test("the real 'When' list is sized by its longest label", () => {
  const when = NODE_DEFS.condition.fields.find((f) => f.key === "when")!;
  eq(dialStopPx(when.options!), 216,
    "the 'When' list of the vocabulary does not get the slot its longest label needs");
});

test("CONTROL: short labels keep the Dial's own 64 px", () => {
  eq(dialStopPx(["Ha", "OIII", "SII"]), 64, "a list of short labels grew past 64 px");
});

test("CONTROL: an empty list is the Dial's own 64 px", () => {
  eq(dialStopPx([]), 64, "an empty list is not the 64 px floor");
});

// ================================================== the rendered stops

await testAsync("every stop of the CONDITION 'When' dial is 216 px wide", async () => {
  await mountInspector("n-cond");
  const widths = stopWidths("when");
  eq(widths.length, 15, "the 'When' dial did not render its 15 predicates");
  eq(widths.filter((w) => w !== "216px").length, 0,
    `stops are not all 216px: ${widths.join(",")}`);
});

await testAsync("CONTROL: the CAPTURE node's filter dial keeps its 64 px stops", async () => {
  await mountInspector("n-cap");
  const widths = stopWidths("filter");
  eq(widths.length, 7, "the filter dial did not render its seven stops");
  eq(widths.filter((w) => w !== "64px").length, 0,
    `filter stops are not all 64px: ${widths.join(",")}`);
});

await act(async () => { root.unmount(); });

const total = passed + failed;
for (const f of failures) console.error(f);
console.log(`p4DialStopPx: ${passed}/${total} passed`);

export { passed, failed, total };
export const result = { passed, failed, total };
