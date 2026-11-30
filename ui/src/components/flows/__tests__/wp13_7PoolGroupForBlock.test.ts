// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// wp13_7PoolGroupForBlock.test.ts - `poolGroupForBlock`, the pool's reader of
// the live group state (#1336; backlog wave 13, WP 13.7).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/wp13_7PoolGroupForBlock.test.ts   (from ui/)
//
// The live group is a pool block's by GROUP ID, never by name, only while a
// run is live, and only when it is a pool: a mosaic's state is never a pool's,
// and `groupForBlock` still answers null for a pool's state.
import type { SequenceGroupState, SequenceState } from "../../../types";
import { groupForBlock, poolGroupForBlock } from "../flowRunState";

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function eq<T>(got: T, want: T, msg: string): void {
  if (got !== want) throw new Error(`${msg}: expected ${String(want)}, got ${String(got)}`);
}

const GROUP = {
  id: "pool-g", name: "M42, M13", kind: "pool", mode: "sequential", panel: "M42",
  visit_elapsed_s: 0, panels_done: 0, panels_total: 2, set_aside: [], skipped: [],
  meridian_wait: false,
} as unknown as SequenceGroupState;
const MOSAIC = { ...GROUP, id: "mosaic-g", kind: "mosaic" } as SequenceGroupState;
const run = (state: string, group: SequenceGroupState | undefined) =>
  ({ state, group } as unknown as SequenceState);

test("the live pool group is found by its id", () => {
  eq(poolGroupForBlock(run("running", GROUP), "pool-g"), GROUP, "the pool's group");
  eq(poolGroupForBlock(run("holding", GROUP), "pool-g"), GROUP, "through a cloud hold");
});

test("a group is never a pool block's by name, nor another id", () => {
  eq(poolGroupForBlock(run("running", GROUP), GROUP.name), null, "the name as an id");
  eq(poolGroupForBlock(run("running", GROUP), "another"), null, "another id");
});

test("a mosaic's state is never a pool's, and a pool's is never a mosaic's", () => {
  eq(poolGroupForBlock(run("running", MOSAIC), "mosaic-g"), null, "mosaic read as a pool");
  eq(groupForBlock(run("running", GROUP), "pool-g"), null, "pool read as a mosaic");
  eq(poolGroupForBlock(run("running", { ...GROUP, kind: undefined } as any), "pool-g"), null,
    "a state with no kind is a mosaic's");
});

test("no group once the run is over, none without an id or a group", () => {
  eq(poolGroupForBlock(run("complete", GROUP), "pool-g"), null, "a finished run");
  eq(poolGroupForBlock(run("idle", GROUP), "pool-g"), null, "no run");
  eq(poolGroupForBlock(run("running", GROUP), null), null, "no id");
  eq(poolGroupForBlock(run("running", GROUP), ""), null, "an empty id");
  eq(poolGroupForBlock(run("running", undefined), "pool-g"), null, "no group published");
  eq(poolGroupForBlock(undefined, "pool-g"), null, "no state");
});

const total = passed + failed;
console.log(`wp13_7PoolGroupForBlock.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
