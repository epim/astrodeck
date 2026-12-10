// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w20DialDrag.test.tsx - the flow inspector's CONDITION 'When' dial moves one
// predicate per at most 80 px of drag, though each stop is 216 px wide (#1452,
// the owner's ruling: keep the dial, shorten the drag).
//
//   Run directly:  npx tsx src/next/hubs/session/flows/inspector/__tests__/w20DialDrag.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `npx tsc --noEmit`.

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
const { dialDragPx, dialStopPx } = await import("../fieldModel");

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

const ptr = (type: string, x: number): any => {
  const ev = new win.Event(type, { bubbles: true, cancelable: true });
  ev.pointerId = 1; ev.pointerType = "mouse"; ev.button = 0; ev.buttons = 1;
  ev.isPrimary = true; ev.clientX = x; ev.clientY = 10;
  return ev;
};

/** Press on the 'When' dial, move by `dx` px and release; returns the selected predicate. */
async function dragWhen(dx: number): Promise<string> {
  await mountInspector("n-cond");
  const track = tid("flow-field-when").querySelector(".nx-dial-track") as any;
  act(() => { track.dispatchEvent(ptr("pointerdown", 200)); });
  act(() => { track.dispatchEvent(ptr("pointermove", 200 + dx)); });
  act(() => { track.dispatchEvent(ptr("pointerup", 200 + dx)); });
  await settle();
  const sel = tid("flow-field-when").querySelector('.nx-dial-stop[data-selected="true"]') as any;
  return String(sel.dataset.index);
}

test("the drag per predicate is the stop width, never more than 80 px", () => {
  eq(dialDragPx(216), 80, "a 216 px stop still needs 216 px of drag");
  eq(dialDragPx(64), 64, "a 64 px stop's drag changed");
});

await testAsync("80 px of drag moves the 'When' dial one predicate (stops are 216 px)", async () => {
  eq(String(dialStopPx(NODE_DEFS.condition.fields.find((f) => f.key === "when")!.options!)), "216",
    "premise: the stops are 216 px");
  eq(await dragWhen(-80), "1", "80 px of drag did not move one predicate");
});

await testAsync("CONTROL: 30 px of drag moves nothing", async () => {
  eq(await dragWhen(-30), "0", "a short drag moved the dial");
});

await testAsync("three predicates take 240 px of drag, not 648", async () => {
  eq(await dragWhen(-240), "3", "240 px of drag did not move three predicates");
});

await act(async () => { root.unmount(); });

const total = passed + failed;
for (const f of failures) console.error(f);
console.log(`w20DialDrag: ${passed}/${total} passed`);

export { passed, failed, total };
export const result = { passed, failed, total };
