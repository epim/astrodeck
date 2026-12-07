// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w1355PoolControlOffGroup.test.tsx - a pool's retry control is offered while
// the scheduler is on ANOTHER group of the flow (#1355).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/w1355PoolControlOffGroup.test.tsx   (from ui/)
//
// `state.group` is the mosaic's, `state.group_set_aside` lists the pool's
// set-aside candidate: `usePoolSetAside` reads the list by group id and yields
// the row and the offer. With the list absent nothing is offered (control).
//
// NAMED MUTANT "no list read" (`usePoolSetAside`'s live group read from
// `poolGroupForBlock` alone): the pool has no row while the scheduler is on
// the mosaic, "the pool's candidate has no row".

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

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../store");
const { FLOWS_INIT } = await import("../flowsSlice");
const { usePoolSetAside } = await import("../poolSetAsideModel");
type PoolSetAsideModel = import("../poolSetAsideModel").PoolSetAsideModel;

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
const root = createRoot(win.document.getElementById("root"));

// ------------------------------------------------------------------ fixtures
const POOL_NODE = "pool-node";
const POOL_GROUP = "g-pool";
const MOSAIC_GROUP = "g-mosaic";
const SESSION = "sess-1";
const OPERATOR = ["view.status", "view.preview", "control.capture", "control.mount"];

const progress: any = {
  flow_id: "flow-1", session: { id: SESSION, status: "running" },
  blocks: [{ node_id: POOL_NODE, kind: "pool", group_id: POOL_GROUP }],
};
// The scheduler is on the mosaic: `group` is the mosaic's, the pool is in the list only.
const mosaicState = (group_set_aside: any): any => ({
  state: "running", session: { id: SESSION },
  group: {
    id: MOSAIC_GROUP, name: "Mosaic", kind: "mosaic", mode: "rotate", pass: 1, panel: "1-1",
    visit_elapsed_s: 0, panels_done: 0, panels_total: 4, set_aside: [], skipped: [],
    meridian_wait: false,
  },
  ...(group_set_aside === undefined ? {} : { group_set_aside }),
});
const POOL_ASIDE = { id: POOL_GROUP, kind: "pool", set_aside: [{ panel: "M13", kind: "rejects", for_now: false }] };

let model: PoolSetAsideModel | null = null;
function Probe(): null { model = usePoolSetAside(POOL_NODE); return null; }

function seed(sequence: any): void {
  model = null;
  act(() => {
    useStore.setState({
      principal: { role: "operator", email: null, caps: OPERATOR },
      sequence,
      flows: {
        ...FLOWS_INIT,
        record: { id: "flow-1", name: "flow", folder: "", tagline: "", graph: { nodes: [], edges: [] },
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        progress, sessionIds: [SESSION],
      },
    } as any);
  });
  act(() => { root.render(createElement(Probe)); });
}

// ======================================================================= cases

await test("the pool's candidate has a row and an offer while the scheduler is on the mosaic", () => {
  seed(mosaicState([POOL_ASIDE]));
  assert(model !== null && (model as PoolSetAsideModel).rows.length === 1, "the pool's candidate has no row");
  const m = model as unknown as PoolSetAsideModel;
  eq(m.rows.map((r) => [r.name, r.forNow, r.queued]), [["M13", false, false]], "the row");
  eq(m.offer, { groupId: POOL_GROUP, sessionId: null }, "the offer names the pool's group and no session");
  eq(m.locked, null, "an operator's button is live");
});

await test("a for_now candidate keeps its flag", () => {
  seed(mosaicState([{ ...POOL_ASIDE, set_aside: [{ panel: "M13", kind: "centring", for_now: true }] }]));
  eq((model as unknown as PoolSetAsideModel).rows.map((r) => r.forNow), [true], "forNow");
});

await test("CONTROL: with the list absent, or listing only another group, nothing is offered", () => {
  seed(mosaicState(undefined));
  eq((model as unknown as PoolSetAsideModel).rows.length, 0, "the list absent");
  assert((model as unknown as PoolSetAsideModel).offer === null, "an offer with no row");
  seed(mosaicState([{ id: MOSAIC_GROUP, kind: "mosaic", set_aside: [{ panel: "1-2", kind: "floor", for_now: false }] }]));
  eq((model as unknown as PoolSetAsideModel).rows.length, 0, "a mosaic's entry is not the pool's rows");
  seed(mosaicState([{ ...POOL_ASIDE, kind: "mosaic" }]));
  eq((model as unknown as PoolSetAsideModel).rows.length, 0, "an entry of the wrong kind");
});

await test("CONTROL: a run that is over offers nothing", () => {
  seed({ ...mosaicState([POOL_ASIDE]), state: "complete" });
  eq((model as unknown as PoolSetAsideModel).rows.length, 0, "a finished run");
});

// ------------------------------------------------------------------- report
act(() => { root.unmount(); });
const total = passed + failed;
console.log(`w1355PoolControlOffGroup.test: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
