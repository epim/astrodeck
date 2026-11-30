// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// wp12_3PoolSetAside.test.tsx - a POOL's set-aside candidates are rows with a
// RETRY control, in a real DOM, drawn from the SERVER's own answer (#1245;
// backlog wave 12, WP 12.3).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/wp12_3PoolSetAside.test.tsx   (from ui/)
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// THE RULE. The progress route lists a dormant session's set-aside pool
// candidates on the pool's block (`set_aside`, with the pool's `group_id`);
// `PoolSetAside` draws a row for each, "candidate" in every word, and a button
// that sends the group and the session through the shared retry hook, says
// what was cleared and re-reads the progress so the rows leave.
//
// THE BLOCK IS THE SERVER'S. `server/tests/fixtures/flow_progress_pool_set_
// aside.json` is the real `flow_progress` answer, held equal to it by
// test_wp12_3_pool_set_aside_progress.py, so a change to the wire that this
// control cannot read turns a test red here and a change to the server turns
// the recording red there.
//
// NAMED MUTANT "retry row dropped from the payload" (progress.py's pool branch
// of `_set_aside_tonight` a no-op): the recording no longer equals the real
// answer (server side), and with the recording regenerated from the mutant
// this file fails at load on its premise, "the recorded pool block lists its
// candidates" (no `set_aside`, so no row and no button to test).
//
// disk-reads: server/tests/fixtures/flow_progress_pool_set_aside.json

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
win.fetch = async (url: string) => { throw new Error(`no network in this fixture: ${url}`); };
win.WebSocket = class { close() {} addEventListener() {} send() {} };
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event", "CustomEvent",
  "MouseEvent", "localStorage", "getComputedStyle", "matchMedia", "fetch", "WebSocket",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

// ------------------------------------------------------------------- imports
const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../store");
const { FLOWS_INIT } = await import("../flowsSlice");
const { flowsApi } = await import("../../../lib/flowsApi");
const poolModule = await import("../PoolSetAside");
const PoolSetAside = poolModule.default;
const {
  CANDIDATE_ASIDE_FOR_NOW, CANDIDATE_ASIDE_TONIGHT, POOL_ASIDE_HEADING,
  RETRY_SET_ASIDE_CANDIDATES, RETRY_CANDIDATES_NEEDS_ACCESS,
} = poolModule;
const { RETRY_IN_FLIGHT, retryWords } = await import("../retrySetAside");
// The sheet and PANELS are imported HERE ONLY, to hold the copied sentences and
// the re-exports equal; the component itself must never import them
// (classicFrameHost.test.tsx walks the classic view's static imports).
const sheetModule = await import("../framing/TargetFramingSheet");
const { runLine, SET_ASIDE_FOR_NOW, SET_ASIDE_TONIGHT } = await import("../framing/sections/PanelsSection");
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
const FIXTURES = "../../../../../server/tests/fixtures/";
const RECORDED = JSON.parse(
  readFileSync(new URL(FIXTURES + "flow_progress_pool_set_aside.json", import.meta.url), "utf8") as string,
).response as FlowProgress;
const POOL = RECORDED.blocks.find((b) => b.kind === "pool")!;
const MOSAIC = RECORDED.blocks.find((b) => b.grid !== undefined)!;
assert(RECORDED.session?.status === "dormant", "premise: the recorded session is dormant");
assert(POOL.set_aside?.length === 2, "premise: the recorded pool block lists its candidates");
assert(typeof POOL.group_id === "string" && POOL.group_id.length > 0, "premise: it names its group");
const FOR_NOW = POOL.set_aside!.find((r) => r.for_now)!;
const TONIGHT = POOL.set_aside!.find((r) => !r.for_now)!;
assert(FOR_NOW && TONIGHT, "premise: one candidate for now, one for the night");

const OPERATOR = ["view.status", "view.preview", "view.site_derived", "control.capture", "control.mount"];
const VIEWER = ["view.status", "view.preview"];

/** The recorded answer, with a change to the pool block or the session. */
function answer(over: { block?: Record<string, unknown>; status?: string } = {}): FlowProgress {
  return {
    ...RECORDED,
    blocks: RECORDED.blocks.map((b) => (b === POOL ? { ...b, ...(over.block ?? {}) } : b)),
    session: { ...RECORDED.session!, status: (over.status ?? "dormant") as any },
  };
}

function seed(progress: FlowProgress | null, caps: string[] = OPERATOR): void {
  act(() => {
    useStore.setState({
      principal: { role: caps === VIEWER ? "viewer" : "operator", email: null, caps },
      flows: {
        ...FLOWS_INIT,
        record: { id: RECORDED.flow_id, name: "pool", folder: "", tagline: "", graph: { nodes: [], edges: [] },
          created_ts: 0, updated_ts: 0, last_run: null, last_result: "", readonly: false },
        progress,
      },
    } as any);
  });
}

// ------------------------------------------------------------------ the network
let retryCalls: [string | null, string | undefined][] = [];
let progressReads = 0;
/** What the retry answers; a promise a case may hold open. */
let retryAnswer: () => Promise<any> = async () => ({ cleared: [FOR_NOW.name, TONIGHT.name], live: false });
(flowsApi as any).retrySetAside = (group: string | null, sessionId?: string) => {
  retryCalls.push([group, sessionId]);
  return retryAnswer();
};
/** The server after the clear: the pool block without its rows or group. */
(flowsApi as any).progress = async () => {
  progressReads++;
  const { set_aside: _s, group_id: _g, ...bare } = POOL as any;
  return { ...RECORDED, blocks: RECORDED.blocks.map((b) => (b === POOL ? bare : b)) };
};

async function flush(ms = 20): Promise<void> {
  await act(async () => { await new Promise((r) => setTimeout(r, ms)); });
}
async function mount(nodeId = POOL.node_id): Promise<void> {
  act(() => { root.render(null); });
  retryCalls = [];
  progressReads = 0;
  act(() => { root.render(createElement(PoolSetAside as any, { nodeId })); });
  await flush();
}
const q = (id: string) => doc.querySelector(`[data-testid="${id}"]`) as any;
const rows = () => Array.from(doc.querySelectorAll('[data-testid="pool-set-aside-row"]')).map((e: any) => e.textContent);
const button = () => q("pool-set-aside-retry")?.querySelector("button") as any;
function click(el: any): void {
  assert(el, "no element to click");
  act(() => { el.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
}

// ======================================================================= cases

await test("the recorded pool block draws a row per candidate and RETRY, and the press names the group and the session", async () => {
  seed(answer());
  await mount();
  assert(button(), "no RETRY: the recorded pool block's candidates drew nothing");
  eq(button().textContent, RETRY_SET_ASIDE_CANDIDATES, "the button's words");
  eq(button().getAttribute("aria-disabled"), null, "an operator's button is live");
  eq(q("pool-set-aside").textContent.includes(POOL_ASIDE_HEADING), true, "the heading");
  eq(rows(), [
    `${FOR_NOW.name}: ${CANDIDATE_ASIDE_FOR_NOW}`, `${TONIGHT.name}: ${CANDIDATE_ASIDE_TONIGHT}`,
  ], "one row per candidate, the pool's own order and words");
  click(button());
  await flush(60);
  eq(retryCalls, [[POOL.group_id!, RECORDED.session!.id]], "the retry names the pool's group and the dormant session");
  eq(progressReads, 1, "the progress is read once after the press");
  eq(rows(), [], "the cleared candidates' rows left once the progress was read");
  assert(!button(), "the button left with them");
  eq(q("pool-set-aside-note")?.textContent, retryWords({ cleared: [FOR_NOW.name, TONIGHT.name] }),
    "what the press did stays on screen");
});

await test("a refused retry says so in the server's words and still re-reads the progress", async () => {
  seed(answer());
  await mount();
  retryAnswer = async () => { throw new Error("nothing is set aside"); };
  click(button());
  await flush(60);
  retryAnswer = async () => ({ cleared: [], live: false });
  eq(q("pool-set-aside-note")?.textContent, "The retry was refused: nothing is set aside", "the refusal");
  eq(progressReads, 1, "a refusal says the rows were stale, so the progress is read");
  retryAnswer = async () => ({ cleared: [FOR_NOW.name, TONIGHT.name], live: false });
});

await test("the two phrases are PanelsSection's own, copied", () => {
  eq(CANDIDATE_ASIDE_TONIGHT, SET_ASIDE_TONIGHT, "set aside tonight");
  eq(CANDIDATE_ASIDE_FOR_NOW, runLine({ kind: "set_aside", reason: "", forNow: true }), "set aside for now, with the tail");
  assert(CANDIDATE_ASIDE_FOR_NOW.startsWith(SET_ASIDE_FOR_NOW), "the for-now words");
  eq(sheetModule.RETRY_IN_FLIGHT, RETRY_IN_FLIGHT, "the sheet re-exports the shared lock reason");
  eq(sheetModule.retryWords, retryWords, "and the shared words");
});

await test("a viewer sees RETRY locked with the candidate reason on screen, and the press sends nothing", async () => {
  seed(answer(), VIEWER);
  await mount();
  assert(button(), "a viewer sees no RETRY at all");
  eq(button().getAttribute("aria-disabled"), "true", "a viewer's button is locked");
  eq(q("pool-set-aside-why")?.textContent, RETRY_CANDIDATES_NEEDS_ACCESS, "its reason is on screen");
  assert(RETRY_CANDIDATES_NEEDS_ACCESS.includes("operator"), "the reason names who may");
  click(button());
  await flush();
  eq(retryCalls, [], "a locked press sent a retry");
});

await test("between the press and the answer the button reads RETRY_IN_FLIGHT and a second press sends nothing", async () => {
  seed(answer());
  await mount();
  let release: (v: any) => void = () => {};
  retryAnswer = () => new Promise((r) => { release = r; });
  click(button());
  await flush();
  eq(q("pool-set-aside-why")?.textContent, RETRY_IN_FLIGHT, "the reason while the request is out");
  eq(button().getAttribute("aria-disabled"), "true", "locked in flight");
  click(button());
  await flush();
  eq(retryCalls.length, 1, "a second press sent a second retry");
  release({ cleared: [FOR_NOW.name], live: false });
  await flush(60);
  retryAnswer = async () => ({ cleared: [FOR_NOW.name, TONIGHT.name], live: false });
});

await test("CONTROL: nothing is drawn for a session that is not dormant, a block with no rows, no group, or another node", async () => {
  const none = (why: string) => assert(q("pool-set-aside") === null, `drawn for ${why}`);
  seed(answer({ status: "active" }));
  await mount();
  none("an active session");
  seed(answer({ status: "complete" }));
  await mount();
  none("a complete session");
  seed(answer({ block: { set_aside: undefined } }));
  await mount();
  none("no set_aside key");
  seed(answer({ block: { set_aside: [] } }));
  await mount();
  none("an empty set_aside");
  seed(answer({ block: { group_id: null } }));
  await mount();
  none("a null group id: nothing to name, and group null would retry every mosaic");
  seed(answer({ block: { group_id: undefined } }));
  await mount();
  none("no group id");
  seed(null);
  await mount();
  none("no progress answer yet");
  seed(answer());
  await mount("some-other-node");
  none("a node the answer does not hold");
  await mount(MOSAIC.node_id);
  none("a mosaic's block, which the panels' sheet draws, not this");
});

await test("every word it draws is candidate wording, never panel", async () => {
  seed(answer(), VIEWER);
  await mount();
  const text = q("pool-set-aside").textContent as string;
  assert(/candidate/i.test(text), `says candidate: ${text}`);
  assert(!/panel/i.test(text), `says panel: ${text}`);
  seed(answer());
  await mount();
  click(button());
  await flush(60);
  assert(!/panel/i.test(doc.body.textContent), `the note says panel: ${doc.body.textContent}`);
});

// ------------------------------------------------------------------- report
act(() => { root.unmount(); });
const total = passed + failed;
console.log(`wp12_3PoolSetAside.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
