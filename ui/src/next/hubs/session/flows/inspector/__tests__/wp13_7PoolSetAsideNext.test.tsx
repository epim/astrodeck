// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// wp13_7PoolSetAsideNext.test.tsx - the #/next stage editor offers a POOL's
// set-aside candidates and their retry, from a dormant session and from a
// running one, through the real FlowNodeEditor and the real store (#1336;
// backlog wave 13, WP 13.7).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/next/hubs/session/flows/inspector/__tests__/wp13_7PoolSetAsideNext.test.tsx   (from ui/)
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// WHAT IS GUARDED
//   1. DORMANT: a pool stage draws its candidates and RETRY SET-ASIDE
//      CANDIDATES, the press names the pool's group and the session, and the
//      rows leave once the progress is re-read.
//   2. LIVE: a running session's candidates (the run's published group) are
//      drawn in the same words, the press names the group alone, queues, locks
//      the button with what a second press would do, and the rows leave when
//      the run's group stops listing them.
//   3. The sheet variant carries the same control.
//   4. CONTROLS: a TARGET stage and a pool with nothing set aside draw none; a
//      viewer's button is locked with the access reason.
//
// NAMED MUTANT "no mount" (the `node.type === "pool"` line of FlowNodeEditor
// removed): every case fails, "the #/next pool stage draws no set-aside
// control". NAMED MUTANT "no live branch" is the classic file's
// (wp13_7PoolSetAsideLive.test.tsx): the hook is shared, so this file's live
// case fails with it too.
//
// disk-reads: server/tests/fixtures/flow_progress_pool_running.json, server/tests/fixtures/flow_progress_pool_set_aside.json

/* eslint-disable @typescript-eslint/no-explicit-any */

// @ts-ignore  node built-ins; tsx supplies them at runtime
import { readFileSync } from "node:fs";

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
g.fetch = async (url: any) => { throw new Error(`no network in this fixture: ${String(url)}`); };

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../../../store");
const { FLOWS_INIT } = await import("../../../../../../components/flows/flowsSlice");
const { createParams } = await import("../../../../../../components/flows/nodeDefs");
const { flowsApi } = await import("../../../../../../lib/flowsApi");
const {
  RETRY_SET_ASIDE_CANDIDATES, RETRY_CANDIDATES_NEEDS_ACCESS,
  CANDIDATE_ASIDE_TONIGHT, CANDIDATE_ASIDE_FOR_NOW, CANDIDATE_RETRY_QUEUED,
} = await import("../../../../../../components/flows/poolSetAsideModel");
const { retryWords } = await import("../../../../../../components/flows/retrySetAside");
const { FlowNodeEditor } = await import("../index");
type FlowNodeRec = import("../../../../../../components/flows/flowsTypes").FlowNodeRec;
type FlowProgress = import("../../../../../../lib/flowsApi").FlowProgress;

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
const read = (name: string): any => JSON.parse(
  readFileSync(new URL(`../../../../../../../../server/tests/fixtures/${name}`, import.meta.url), "utf8") as string).response;
const RUNNING = read("flow_progress_pool_running.json") as FlowProgress;
const DORMANT = read("flow_progress_pool_set_aside.json") as FlowProgress;
const DORMANT_POOL = DORMANT.blocks.find((b) => b.kind === "pool")!;
const GROUP_ID = RUNNING.blocks.find((b) => b.kind === "pool")!.group_id!;
const SESSION_ID = RUNNING.session!.id;
assert(DORMANT_POOL.set_aside?.length === 2 && DORMANT.session?.status === "dormant" && GROUP_ID === DORMANT_POOL.group_id,
  "premise: the dormant recording has two candidates set aside, the running one the same group");

const POOL: FlowNodeRec = {
  id: DORMANT_POOL.node_id, type: "pool", x: 0, y: 0,
  params: { ...createParams("pool"), members: "M42, M13, M31" },
};
const TARGET: FlowNodeRec = {
  id: "tg", type: "target", x: 0, y: 0, params: { ...createParams("target"), name: "Alpha" },
};
const OPERATOR = ["view.status", "view.preview", "control.capture", "control.mount"];
const ASIDE = (panel: string, for_now = false) => ({ panel, reason: "x", kind: "floor", for_now });
const live = (set_aside: any[]): any => ({
  state: "running", session: { id: SESSION_ID },
  group: { id: GROUP_ID, name: "M42, M13, M31", kind: "pool", mode: "sequential", panel: "M31",
    visit_elapsed_s: 0, panels_done: 0, panels_total: 3, set_aside, skipped: [], meridian_wait: false },
});

let answered: FlowProgress = DORMANT;
function seed(progress: FlowProgress | null, sequence: any, caps = OPERATOR): void {
  const graph = { nodes: [POOL, TARGET], edges: [] };
  answered = progress as FlowProgress;
  act(() => {
    useStore.setState({
      principal: { role: "operator", email: null, caps },
      sequence,
      flows: {
        ...FLOWS_INIT,
        record: { id: DORMANT.flow_id, name: "pool", folder: "", tagline: "", graph,
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        graph, progress,
        sessionIds: [SESSION_ID],
      },
    } as any);
  });
}

let retryCalls: any[][] = [];
let retryAnswer: any = { cleared: ["M42", "M13"], live: false };
(flowsApi as any).retrySetAside = async (...args: any[]) => { retryCalls.push(args); return retryAnswer; };
(flowsApi as any).progress = async () => answered;

async function render(id: string, variant: "column" | "sheet" = "column"): Promise<void> {
  act(() => { root.render(null); });
  retryCalls = [];
  act(() => { root.render(createElement(FlowNodeEditor as any, { id, variant })); });
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
}
const section = () => doc.querySelector('[data-testid="pool-set-aside"]') as any;
const button = () => section()?.querySelector("button") as any;
const rows = () => [...doc.querySelectorAll('[data-testid="pool-set-aside-row"]')].map((r: any) => r.textContent as string);
const why = () => doc.querySelector('[data-testid="pool-set-aside-why"]')?.textContent ?? null;
const note = () => doc.querySelector('[data-testid="pool-set-aside-note"]')?.textContent ?? null;
async function press(): Promise<void> {
  act(() => { button().dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
  await act(async () => { await new Promise((r) => setTimeout(r, 40)); });
}
const IDLE = { state: "idle" };

// ======================================================================= cases

await test("dormant: the stage draws its candidates and the press names the group and the session, then the rows leave", async () => {
  seed(DORMANT, IDLE);
  await render(POOL.id);
  assert(section(), "the #/next pool stage draws no set-aside control");
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_FOR_NOW}`, `M13: ${CANDIDATE_ASIDE_TONIGHT}`], "the rows");
  eq(button().textContent, RETRY_SET_ASIDE_CANDIDATES, "the button's words");
  const { set_aside: _s, ...cleared } = DORMANT_POOL as any;
  answered = { ...DORMANT, blocks: DORMANT.blocks.map((b) => (b === DORMANT_POOL ? cleared : b)) };
  await press();
  eq(retryCalls, [[GROUP_ID, DORMANT.session!.id]], "the dormant retry names the group and the session");
  eq(note(), retryWords({ cleared: ["M42", "M13"] }), "the answer in words");
  assert(rows().length === 0 && button() === null, "the rows and the button leave once the progress is re-read");
});

await test("live: a running session's candidates are drawn, the press queues, and the rows leave with the run's group", async () => {
  seed(RUNNING, live([ASIDE("M42"), ASIDE("M13", true)]));
  await render(POOL.id);
  assert(section(), "a running session's set-aside candidate has no row");
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_TONIGHT}`, `M13: ${CANDIDATE_ASIDE_FOR_NOW}`], "the rows");
  retryAnswer = { queued: ["M42", "M13"], live: true };
  await press();
  eq(retryCalls, [[GROUP_ID]], "the live retry names the group alone");
  eq(note(), retryWords({ queued: ["M42", "M13"] }), "queued, taken up at the next selection");
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_TONIGHT}, ${CANDIDATE_RETRY_QUEUED}`,
    `M13: ${CANDIDATE_ASIDE_FOR_NOW}, ${CANDIDATE_RETRY_QUEUED}`], "the rows stay as queued");
  eq(why(), null, "the queued-lock sentence is not drawn beside the note");
  const saysQueued = [...doc.querySelectorAll('[data-testid^="pool-set-aside-"]')]
    .filter((e: any) => /retry queued/i.test(e.textContent) && e.getAttribute("data-testid") !== "pool-set-aside-row"
      && !e.querySelector('[data-testid^="pool-set-aside-"]'));
  eq(saysQueued.length, 1, "besides the row, exactly one element says the retry is queued (the note)");
  eq(button().getAttribute("aria-disabled"), "true", "the button stays locked");
  await press();
  eq(retryCalls.length, 1, "a second click sends nothing");
  act(() => { useStore.setState({ sequence: live([]) } as any); });
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  assert(rows().length === 0 && button() === null, "the rows leave when the run's group stops listing them");
});

await test("the sheet variant carries the same control, live", async () => {
  seed(RUNNING, live([ASIDE("M42")]));
  await render(POOL.id, "sheet");
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_TONIGHT}`], "the sheet's rows");
  eq(button().textContent, RETRY_SET_ASIDE_CANDIDATES, "the sheet's button");
});

await test("a viewer sees the rows and a locked button with the access reason", async () => {
  seed(RUNNING, live([ASIDE("M42")]), ["view.status"]);
  await render(POOL.id);
  eq(why(), RETRY_CANDIDATES_NEEDS_ACCESS, "the reason is on screen");
  await press();
  eq(retryCalls.length, 0, "a locked press sends nothing");
});

await test("CONTROL: a target stage and a pool with nothing set aside draw no pool control", async () => {
  seed(DORMANT, live([ASIDE("M42")]));
  await render(TARGET.id);
  assert(section() === null, "a TARGET stage draws the pool control");
  seed(RUNNING, live([]));
  await render(POOL.id);
  assert(section() === null, "a pool with nothing set aside draws the control");
  assert(doc.body.textContent.includes("DELETE STAGE"), "premise: the stage's own rows are still there");
});

// ------------------------------------------------------------------- report
act(() => { root.unmount(); });
const total = passed + failed;
console.log(`wp13_7PoolSetAsideNext.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
