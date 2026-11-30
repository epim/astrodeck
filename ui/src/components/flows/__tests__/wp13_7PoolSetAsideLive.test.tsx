// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// wp13_7PoolSetAsideLive.test.tsx - a RUNNING session's set-aside pool
// candidate is offered a retry in the classic POOL inspector, through the real
// FlowInspector and the real store (#1336; backlog wave 13, WP 13.7).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/wp13_7PoolSetAsideLive.test.tsx   (from ui/)
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// The progress answer is the SERVER's own for a running session (a recording
// its test holds equal to the real answer): it carries the pool's `group_id`
// and no `set_aside`. The live rows are `state.group.set_aside`.
//
// WHAT IS GUARDED
//   1. The live rows are drawn with the dormant rows' words, and the press names
//      the pool's group with no session id and re-reads no progress.
//   2. The answer is a queue: the rows stay, marked "retry queued", the button is
//      locked with what a second press would do, a second click sends nothing,
//      and the rows leave when the run's group stops listing them.
//   3. A candidate set aside after the press leaves the button live; one set
//      aside again after the run took it up is a fresh row.
//   4. Closing and reopening forgets the queue and the press is then harmless.
//   5. CONTROLS: a viewer sees a locked button; another flow's run, a mosaic's
//      group state, another group's id, a block with no group id and a stale
//      dormant answer under a live run each offer nothing.
//
// NAMED MUTANT "no live branch" (`usePoolSetAside`'s live source removed, so a
// running session has no rows): cases 1 to 4 fail, "a running session's
// set-aside candidate has no row".
// SECOND MUTANT "group_id only for a dormant session": the recording below
// has no pool `group_id`, so the live control has no group to name and every
// live case fails (that case, in the server's own test, goes red first).
//
// disk-reads: server/tests/fixtures/flow_progress_pool_running.json, server/tests/fixtures/flow_progress_pool_set_aside.json

/* eslint-disable @typescript-eslint/no-explicit-any */

// @ts-ignore  node built-ins; tsx supplies them at runtime
import { readFileSync } from "node:fs";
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
const { createParams } = await import("../nodeDefs");
const { flowsApi } = await import("../../../lib/flowsApi");
const FlowInspector = (await import("../FlowInspector")).default;
const {
  RETRY_SET_ASIDE_CANDIDATES, RETRY_CANDIDATES_NEEDS_ACCESS,
  CANDIDATE_ASIDE_TONIGHT, CANDIDATE_ASIDE_FOR_NOW, CANDIDATE_RETRY_QUEUED,
} = await import("../PoolSetAside");
const { retryWords } = await import("../retrySetAside");
type FlowNodeRec = import("../flowsTypes").FlowNodeRec;
type FlowProgress = import("../../../lib/flowsApi").FlowProgress;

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
  readFileSync(new URL(`../../../../../server/tests/fixtures/${name}`, import.meta.url), "utf8") as string).response;
const RUNNING = read("flow_progress_pool_running.json") as FlowProgress;
const DORMANT = read("flow_progress_pool_set_aside.json") as FlowProgress;
const POOL_BLOCK = RUNNING.blocks.find((b) => b.kind === "pool")!;
const GROUP_ID = POOL_BLOCK.group_id!;
const SESSION_ID = RUNNING.session!.id;
assert(GROUP_ID && POOL_BLOCK.set_aside === undefined,
  "premise: a running session's pool block names its group and lists nothing");

const POOL: FlowNodeRec = {
  id: POOL_BLOCK.node_id, type: "pool", x: 0, y: 0,
  params: { ...createParams("pool"), members: "M42, M13, M31" },
};
const TARGET: FlowNodeRec = {
  id: "tg", type: "target", x: 0, y: 0, params: { ...createParams("target"), name: "Alpha" },
};
const OPERATOR = ["view.status", "view.preview", "control.capture", "control.mount"];
const VIEWER = ["view.status"];

const ASIDE = (panel: string, for_now = false) => ({ panel, reason: "x", kind: "floor", for_now });
function poolState(set_aside: any[], over: any = {}): any {
  return {
    state: "running", session: { id: SESSION_ID },
    group: {
      id: GROUP_ID, name: "M42, M13, M31", kind: "pool", mode: "sequential", panel: "M31",
      visit_elapsed_s: 0, panels_done: 0, panels_total: 3, set_aside, skipped: [],
      meridian_wait: false, ...over,
    },
  };
}
function seed(opts: { progress?: FlowProgress | null; sequence?: any; caps?: string[];
                      sessionIds?: string[] } = {}): void {
  const graph = { nodes: [POOL, TARGET], edges: [] };
  answered = opts.progress === undefined ? RUNNING : opts.progress as FlowProgress;
  act(() => {
    useStore.setState({
      principal: { role: "operator", email: null, caps: opts.caps ?? OPERATOR },
      sequence: opts.sequence ?? poolState([ASIDE("M42"), ASIDE("M13", true)]),
      flows: {
        ...FLOWS_INIT,
        record: { id: RUNNING.flow_id, name: "pool", folder: "", tagline: "", graph,
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        graph, progress: opts.progress === undefined ? RUNNING : opts.progress,
        sessionIds: opts.sessionIds ?? [SESSION_ID],
      },
    } as any);
  });
}
function publish(sequence: any): void {
  act(() => { useStore.setState({ sequence } as any); });
}

let retryCalls: any[][] = [];
let progressReads = 0;
let retryAnswer: any = { queued: ["M42", "M13"], live: true };
(flowsApi as any).retrySetAside = async (...args: any[]) => { retryCalls.push(args); return retryAnswer; };
// What a live re-read would answer: the answer the test seeded.
let answered: FlowProgress = RUNNING;
(flowsApi as any).progress = async () => { progressReads++; return answered; };

async function render(nodeId: string): Promise<void> {
  act(() => { root.render(null); });
  retryCalls = []; progressReads = 0;
  retryAnswer = { queued: ["M42", "M13"], live: true };
  act(() => { root.render(createElement(FlowInspector as any, { variant: "sheet", nodeId })); });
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

// ======================================================================= cases

await test("1. a running session's set-aside candidates are drawn in the dormant rows' words, and the press names the group alone", async () => {
  seed();
  await render(POOL.id);
  assert(section(), "a running session's set-aside candidate has no row");
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_TONIGHT}`, `M13: ${CANDIDATE_ASIDE_FOR_NOW}`], "the rows");
  eq(button().textContent, RETRY_SET_ASIDE_CANDIDATES, "the button's words");
  assert(!button().hasAttribute("aria-disabled") || button().getAttribute("aria-disabled") === "false", "the button is live");
  await press();
  eq(retryCalls, [[GROUP_ID]], "the live retry names the pool's group and no session");
  eq(progressReads, 0, "a live retry re-reads no progress");
  eq(note(), retryWords({ queued: ["M42", "M13"] }), "the answer in words: queued, taken up at the next selection");
});

await test("2. the rows stay as queued, a second click sends nothing, and the rows leave when the run drops them", async () => {
  seed();
  await render(POOL.id);
  await press();
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_TONIGHT}, ${CANDIDATE_RETRY_QUEUED}`,
    `M13: ${CANDIDATE_ASIDE_FOR_NOW}, ${CANDIDATE_RETRY_QUEUED}`], "queued rows stay");
  eq(why(), null, "the queued-lock sentence is not drawn beside the note");
  const saysQueued = [...doc.querySelectorAll('[data-testid^="pool-set-aside-"]')]
    .filter((e: any) => /retry queued/i.test(e.textContent) && e.getAttribute("data-testid") !== "pool-set-aside-row"
      && !e.querySelector('[data-testid^="pool-set-aside-"]'));
  eq(saysQueued.length, 1, "besides the row, exactly one element says the retry is queued (the note)");
  eq(button().getAttribute("aria-disabled"), "true", "the button stays locked");
  await press();
  eq(retryCalls.length, 1, "a second click at queued rows sends nothing");
  publish(poolState([]));
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  assert(section() && rows().length === 0 && button() === null, "the rows and the button leave with the run's group");
  assert(note() !== null, "what the press did stays on screen");
});

await test("3. a candidate set aside after the press leaves the button live, and one set aside again is a fresh row", async () => {
  seed();
  await render(POOL.id);
  await press();
  publish(poolState([ASIDE("M42"), ASIDE("M13", true), ASIDE("M31")]));
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  assert(why() === null, "a candidate not yet retried makes the button live");
  retryAnswer = { queued: ["M42", "M13", "M31"], live: true };
  await press();
  eq(retryCalls.length, 2, "the second press goes out for the new candidate");
  publish(poolState([ASIDE("M42")]));
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  publish(poolState([ASIDE("M42"), ASIDE("M13")]));
  await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
  eq(rows(), [`M42: ${CANDIDATE_ASIDE_TONIGHT}, ${CANDIDATE_RETRY_QUEUED}`, `M13: ${CANDIDATE_ASIDE_TONIGHT}`],
    "M42 is still waiting on the run; M13 came back set aside and is a fresh row");
  assert(why() === null, "the fresh row leaves the button live");
});

await test("4. closed and reopened, the queue is forgotten and the press goes out again (the engine queues once)", async () => {
  seed();
  await render(POOL.id);
  await press();
  await render(POOL.id);
  assert(button() && why() === null, "a reopened control offers the button");
  await press();
  eq(retryCalls, [[GROUP_ID]], "the press goes out again");
});

await test("5. a viewer sees the rows and a locked button with the access reason", async () => {
  seed({ caps: VIEWER });
  await render(POOL.id);
  eq(rows().length, 2, "a viewer sees the rows");
  eq(why(), RETRY_CANDIDATES_NEEDS_ACCESS, "the reason is on screen");
  await press();
  eq(retryCalls.length, 0, "a locked press sends nothing");
});

await test("CONTROL: another flow's run, another group, a mosaic's state and a block with no group id offer nothing", async () => {
  seed({ sessionIds: ["some-other-session"] });
  await render(POOL.id);
  assert(section() === null, "another flow's run offers a retry");
  seed({ sequence: poolState([ASIDE("M42")], { id: "another-group" }) });
  await render(POOL.id);
  assert(section() === null, "another group's state is offered as this pool's");
  seed({ sequence: poolState([ASIDE("M42")], { kind: "mosaic" }) });
  await render(POOL.id);
  assert(section() === null, "a mosaic's state is offered as a pool's");
  const { group_id: _g, ...bare } = POOL_BLOCK as any;
  seed({ progress: { ...RUNNING, blocks: RUNNING.blocks.map((b) => (b === POOL_BLOCK ? bare : b)) } });
  await render(POOL.id);
  assert(section() === null, "a block with no group id is matched by something else");
  seed({ sequence: { ...poolState([ASIDE("M42")]), state: "idle" } });
  await render(POOL.id);
  assert(section() === null, "a run that is over offers a live retry");
  seed();
  await render(TARGET.id);
  assert(section() === null, "a TARGET's inspector draws the pool control");
});

await test("CONTROL: a stale dormant answer under a live run is not offered, and the dormant rows are what they were", async () => {
  seed({ progress: DORMANT, sequence: poolState([ASIDE("M42")]), sessionIds: [DORMANT.session!.id] });
  const dormantPool = DORMANT.blocks.find((b) => b.kind === "pool")!;
  act(() => { useStore.setState({ sequence: { ...poolState([ASIDE("M42")], { id: "unrelated" }), session: { id: DORMANT.session!.id } } } as any); });
  await render(dormantPool.node_id);
  assert(section() === null, "a dormant answer is drawn while this flow's run is live");
  seed({ progress: DORMANT, sequence: { state: "idle" } });
  await render(dormantPool.node_id);
  eq(rows().length, 2, "with no run live the dormant rows are drawn");
  await press();
  eq(retryCalls, [[dormantPool.group_id, DORMANT.session!.id]], "the dormant press names the group and the session");
});

// ------------------------------------------------------------------- report
act(() => { root.unmount(); });
const total = passed + failed;
console.log(`wp13_7PoolSetAsideLive.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
