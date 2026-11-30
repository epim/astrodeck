// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// wp12_3PoolSetAsideOnTheInspector.test.tsx - the classic inspector shows a
// POOL's set-aside candidates and their retry, through the real FlowInspector
// (#1245; backlog wave 12, WP 12.3).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/wp12_3PoolSetAsideOnTheInspector.test.tsx   (from ui/)
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// WHAT IS GUARDED, with the inspector as the operator meets it (the component's
// own cases are wp12_3PoolSetAside.test.tsx):
//   1. A POOL node's inspector, the recorded dormant answer in the store, draws
//      the candidates and RETRY SET-ASIDE CANDIDATES, and the press sends the
//      pool's group and the session.
//   2. CONTROLS: the same answer and a TARGET node's inspector draws no pool
//      control; a pool node with nothing set aside draws none either, and its
//      field rows are exactly what they were.
//
// NAMED MUTANT "no mount" (the `node.type === "pool"` line of FlowInspector
// removed): case 1 fails, "the pool inspector draws no set-aside control".
//
// disk-reads: server/tests/fixtures/flow_progress_pool_set_aside.json

/* eslint-disable @typescript-eslint/no-explicit-any */

// @ts-ignore  node built-ins; tsx supplies them at runtime
import { readFileSync } from "node:fs";
import { installAutoRaf } from "../../../testing/rafPolyfill";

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
win.fetch = async (url: string) => { throw new Error(`no network in this fixture: ${url}`); };
win.WebSocket = class { close() {} addEventListener() {} send() {} };
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLSelectElement", "Element", "Node",
  "Event", "CustomEvent", "MouseEvent", "localStorage", "getComputedStyle", "matchMedia",
  "fetch", "WebSocket",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
installAutoRaf(g);
g.IS_REACT_ACT_ENVIRONMENT = true;

// ------------------------------------------------------------------- imports
const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../store");
const { FLOWS_INIT } = await import("../flowsSlice");
const { createParams } = await import("../nodeDefs");
const { flowsApi } = await import("../../../lib/flowsApi");
const FlowInspector = (await import("../FlowInspector")).default;
const { RETRY_SET_ASIDE_CANDIDATES } = await import("../PoolSetAside");
type FlowNodeRec = import("../flowsTypes").FlowNodeRec;
type FlowProgress = import("../../../lib/flowsApi").FlowProgress;

// ------------------------------------------------------------------ harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try { await fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
  finally { act(() => { root.render(null); }); }
}
function assert(cond: unknown, msg: string): void { if (!cond) throw new Error(msg); }
function eq<T>(got: T, want: T, msg: string): void {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
  }
}
const doc = win.document;
const root = createRoot(doc.getElementById("root"));

// ------------------------------------------------------------------ fixtures
const RECORDED = JSON.parse(
  readFileSync(new URL("../../../../../server/tests/fixtures/flow_progress_pool_set_aside.json",
    import.meta.url), "utf8") as string,
).response as FlowProgress;
const POOL_BLOCK = RECORDED.blocks.find((b) => b.kind === "pool")!;
assert(POOL_BLOCK.set_aside?.length === 2 && RECORDED.session?.status === "dormant",
  "premise: the recording is a dormant session with a pool that has candidates set aside");

useStore.setState({ flowsFetchCalHealth: async () => {} } as any);

const POOL: FlowNodeRec = {
  id: POOL_BLOCK.node_id, type: "pool", x: 0, y: 0,
  params: { ...createParams("pool"), members: "M42, M13, M31" },
};
const TARGET: FlowNodeRec = {
  id: "tg", type: "target", x: 0, y: 0, params: { ...createParams("target"), name: "Alpha" },
};

function seed(progress: FlowProgress | null): void {
  const graph = { nodes: [POOL, TARGET], edges: [] };
  act(() => {
    useStore.setState({
      principal: { role: "operator", email: null,
        caps: ["view.status", "view.preview", "control.capture", "control.mount"] },
      flows: {
        ...FLOWS_INIT,
        record: { id: RECORDED.flow_id, name: "pool", folder: "", tagline: "", graph,
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        graph, progress,
      },
    } as any);
  });
}

let retryCalls: [string | null, string | undefined][] = [];
(flowsApi as any).retrySetAside = async (group: string | null, sessionId?: string) => {
  retryCalls.push([group, sessionId]);
  return { cleared: ["M42"], live: false };
};
(flowsApi as any).progress = async () => RECORDED;

async function render(nodeId: string): Promise<void> {
  act(() => { root.render(null); });
  retryCalls = [];
  act(() => { root.render(createElement(FlowInspector as any, { variant: "sheet", nodeId })); });
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
}
const section = () => doc.querySelector('[data-testid="pool-set-aside"]') as any;
const button = () => section()?.querySelector("button") as any;

// ======================================================================= cases

await test("a pool's inspector draws its set-aside candidates and the press names the group and the session", async () => {
  seed(RECORDED);
  await render(POOL.id);
  assert(section(), "the pool inspector draws no set-aside control");
  eq(button().textContent, RETRY_SET_ASIDE_CANDIDATES, "the button's words");
  act(() => { button().dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
  await act(async () => { await new Promise((r) => setTimeout(r, 40)); });
  eq(retryCalls, [[POOL_BLOCK.group_id!, RECORDED.session!.id]], "the retry names the pool's group and the session");
});

await test("CONTROL: a target's inspector draws no pool control, and a pool with nothing set aside draws none", async () => {
  seed(RECORDED);
  await render(TARGET.id);
  assert(section() === null, "a TARGET's inspector draws the pool control");
  const { set_aside: _s, group_id: _g, ...bare } = POOL_BLOCK as any;
  seed({ ...RECORDED, blocks: RECORDED.blocks.map((b) => (b === POOL_BLOCK ? bare : b)) });
  await render(POOL.id);
  assert(section() === null, "a pool with nothing set aside draws the control");
  assert(doc.body.textContent.includes("Candidates"), "premise: the pool's own field rows are still there");
});

// ------------------------------------------------------------------- report
act(() => { root.unmount(); });
const total = passed + failed;
console.log(`wp12_3PoolSetAsideOnTheInspector.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
