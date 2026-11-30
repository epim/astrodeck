// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w12_3MosaicRetryRefreshesRows.test.tsx - after a successful DORMANT retry the
// Target modal re-reads the progress, so the cleared panel's row and the RETRY
// button leave the screen (#1335, found by WP 12.3 beside #1245).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/framing/__tests__/w12_3MosaicRetryRefreshesRows.test.tsx   (from ui/)
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// THE BUG. The sheet's retry said "Cleared 1-2 for tonight." and left the
// panel's row and the button on screen, because the rows read `flows.progress`
// and nothing re-read it (`fetchProgress` was private to the flows slice). A
// second press answered 409 "nothing is set aside". The shared retry hook
// (`retrySetAside.ts`) now asks the store to re-read the progress
// (`flowsRefreshProgress`) once a stored session's retry has settled.
//
// WHAT IS GUARDED, on the real sheet: the recorded dormant answer holds 1-2
// set aside; the press clears it; the progress route (a stub that answers what
// the server would after the clear: the block without `set_aside`) is read
// once; the row line and the button are gone, the note stays.
//
// NAMED MUTANT "no refresh" (the hook not calling `flowsRefreshProgress`).
// Written and observed RED BEFORE the fix, on the unfixed sheet:
//   x a cleared panel's row and the RETRY button leave the sheet: the button
//     is still on screen after the retry was cleared

// disk-reads: server/tests/fixtures/flow_progress_continue.json

/* eslint-disable @typescript-eslint/no-explicit-any */

// @ts-ignore  node built-ins; tsx supplies them at runtime
import { readFileSync } from "node:fs";

// ---------------------------------------------------------------- jsdom first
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
win.Element.prototype.setPointerCapture = function () { /* jsdom has none */ };
win.Element.prototype.releasePointerCapture = function () { /* jsdom has none */ };
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
win.HTMLCanvasElement.prototype.getContext = () => null;
win.URL.createObjectURL = () => "blob:stub";
win.URL.revokeObjectURL = () => {};
win.fetch = async (url: string) => { throw new Error(`no network in this fixture: ${url}`); };
win.WebSocket = class { close() {} addEventListener() {} send() {} };
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement", "HTMLSelectElement",
  "HTMLTextAreaElement", "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "FocusEvent", "localStorage", "sessionStorage", "getComputedStyle", "matchMedia", "ResizeObserver",
  "requestAnimationFrame", "cancelAnimationFrame", "Image", "URL", "fetch", "Blob", "WebSocket",
  "location", "history",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

// ------------------------------------------------------------------- imports
const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../store");
const { FLOWS_INIT } = await import("../../flowsSlice");
const { flowsApi } = await import("../../../../lib/flowsApi");
const { NODE_DEFS } = await import("../../nodeDefs");
const { framingApi, framingTiming } = await import("../framingApi");
const sheetModule = await import("../TargetFramingSheet");
const Sheet = sheetModule.default;
const { retryWords } = sheetModule;
type FlowNodeRec = import("../../flowsTypes").FlowNodeRec;
type FlowEdgeRec = import("../../flowsTypes").FlowEdgeRec;
type FlowProgress = import("../../../../lib/flowsApi").FlowProgress;

// ------------------------------------------------------------------ harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try { await fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
  finally { unmount(); }
}
function assert(cond: unknown, msg: string): void { if (!cond) throw new Error(msg); }
function eq<T>(got: T, want: T, msg: string): void {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
  }
}

// ------------------------------------------------------------------ fixtures
const FIXTURES = "../../../../../../server/tests/fixtures/";
const PROGRESS = JSON.parse(
  readFileSync(new URL(FIXTURES + "flow_progress_continue.json", import.meta.url), "utf8") as string,
).response as FlowProgress;
if (PROGRESS?.session?.status !== "dormant") throw new Error("premise: the recorded session is dormant");
const BLOCK = PROGRESS.blocks[0];
const GROUP_ID = "m31-mosaic-group";
const ASIDE = [{ target_id: "t-1-2", name: "M31 1-2", row: 0, col: 1, for_now: false }];

/** The recorded dormant answer with its block's group id and `set_aside`. */
function progress(over: { aside?: any[] | null; group?: string | null; status?: string } = {}): FlowProgress {
  const block: any = { ...BLOCK, group_id: over.group === undefined ? GROUP_ID : over.group };
  const aside = over.aside === undefined ? ASIDE : over.aside;
  if (aside !== null) block.set_aside = aside;
  return {
    ...PROGRESS, blocks: [block],
    session: { ...PROGRESS.session!, status: over.status ?? "dormant" } as any,
  };
}

const OPERATOR = ["view.status", "view.preview", "view.site_derived", "control.capture", "control.mount"];
const VIEWER = ["view.status", "view.preview"];

function target(): FlowNodeRec {
  return {
    id: BLOCK.node_id, type: "target", x: 0, y: 0,
    params: {
      ...NODE_DEFS.target.params, name: BLOCK.name, ra: "00h 42m 44s", dec: "+41 16 09",
      rows: BLOCK.grid!.rows, cols: BLOCK.grid!.cols, overlap: 25, fovX: 2.0, fovY: 1.33, rotation: 0,
      angle: "Rotate to PA", counts: "Accepted subs", frameAnchor: "",
    },
  };
}
const CYCLE: FlowNodeRec = { id: "cy", type: "cycle", x: 260, y: 0, params: { ...NODE_DEFS.cycle.params } };
const E = (id: string, from: string, fromPort: string, to: string, toPort: string): FlowEdgeRec =>
  ({ id, from, fromPort, to, toPort });
const LANE = [E("a", BLOCK.node_id, "target", "cy", "run"), E("loop", "cy", "pass", BLOCK.node_id, "next")];
const COMPILED = { plan: {}, structural: [], issues: [], unmapped: [] };

// ------------------------------------------------------------------ the network
(framingApi as any).mosaic = () => new Promise(() => {});
(framingApi as any).compileDraft = async () => COMPILED;
(flowsApi as any).compileDraft = async () => COMPILED;
(flowsApi as any).progress = async () => { throw new Error("not asked in this file"); };
framingTiming.settleMs = 0;
let retryCalls: [string | null, string | undefined][] = [];
const ANSWER = { cleared: ["1-2"], live: false };
(flowsApi as any).retrySetAside = async (group: string | null, sessionId?: string) => {
  retryCalls.push([group, sessionId]);
  return ANSWER;
};

// ------------------------------------------------------------------ the store
const IDLE_SEQUENCE = useStore.getState().sequence;
useStore.setState({ flowsFetchTonight: async () => {} } as any);

function setup(prog: FlowProgress, caps: string[] = OPERATOR): void {
  const graph = { nodes: [target(), CYCLE], edges: LANE };
  act(() => {
    useStore.setState({
      principal: { role: caps === VIEWER ? "viewer" : "operator", email: null, caps },
      wsConnected: false,
      status: { sky_angle: null } as any,
      config: null,
      site: null,
      sequence: IDLE_SEQUENCE,
      flows: {
        ...FLOWS_INIT,
        record: { id: PROGRESS.flow_id, name: "M31 mosaic", folder: "", tagline: "", graph,
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        graph, compiled: COMPILED, progress: prog,
      },
    } as any);
  });
  retryCalls = [];
}

const doc = win.document;
const container = doc.getElementById("root");
const root = createRoot(container);
/** NOT run mode: `viewOnly` false, an idle sequence, a stored session. */
function mountSheet(): void {
  act(() => { root.render(null); });
  act(() => {
    root.render(createElement(Sheet as any, { nodeId: BLOCK.node_id, onClose: () => {}, viewOnly: false }));
  });
}
function unmount(): void { act(() => { root.render(null); }); }
async function flush(ms = 20): Promise<void> {
  await act(async () => { await new Promise((r) => setTimeout(r, ms)); });
}
const q = (id: string) => doc.querySelector(`[data-testid="${id}"]`) as any;
const retryButton = () => q("framing-retry")?.querySelector("button") as any;
function click(el: any): void {
  assert(el, "no element to click");
  act(() => { el.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
}


// ------------------------------------------------------------------ the answers
let progressReads = 0;
/** What the server answers once the dormant retry cleared 1-2: the same
 *  block, no `set_aside`. */
(flowsApi as any).progress = async () => {
  progressReads++;
  return progress({ aside: null });
};

// ======================================================================= cases

await test("a cleared panel's row and the RETRY button leave the sheet", async () => {
  setup(progress());
  progressReads = 0;
  mountSheet();
  await flush();
  assert(retryButton(), "premise: the dormant panel is set aside, so RETRY is drawn");
  assert(doc.querySelector('[data-panel-run="1-2"]'), "premise: the row says the panel is set aside");
  click(retryButton());
  await flush(60);
  eq(retryCalls, [[GROUP_ID, PROGRESS.session!.id]], "the retry named the group and the session");
  assert(!retryButton(), "the button is still on screen after the retry was cleared");
  assert(!doc.querySelector('[data-panel-run="1-2"]'), "the panel's row still says set aside after the retry");
  eq(q("framing-retry-note")?.textContent, retryWords(ANSWER),
    "what the press did stays on screen after the row that offered it has gone");
  eq(progressReads, 1, "the progress was read once, not once per render");
});

await test("CONTROL: opening the sheet re-reads nothing, so the read above is the retry's", async () => {
  setup(progress());
  progressReads = 0;
  mountSheet();
  await flush(60);
  eq(progressReads, 0, "an idle open of a sheet reads no progress");
});

// ------------------------------------------------------------------- tally
unmount();
const total = passed + failed;
console.log(`w12_3MosaicRetryRefreshesRows.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
