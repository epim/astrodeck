// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w1355AsideOnlyGroup.test.ts - `asideOnlyGroup`, the reader of the set-aside
// list the engine publishes for EVERY group (#1355).
//
//   Run:  node --import ./test-css-stub.mjs --import tsx src/components/flows/__tests__/w1355AsideOnlyGroup.test.ts   (from ui/)
//
// `state.group` is the active group's alone, so `groupForBlock` and
// `poolGroupForBlock` answer null for a group the scheduler is not on.
// `state.group_set_aside` lists every group that holds a set-aside; the
// reader answers it as a group that carries the set-aside rows and nothing
// else, so `panelStateOf` yields `set_aside` states and invents no shooting
// state. Live run only, by id and kind, never by name.
//
// NAMED MUTANT "kind ignored" (the `find` callback matching on the id alone):
// the kind-mismatch case fails, "a mosaic id asked as a pool".
import type { SequenceGroupSetAside, SequenceState } from "../../../types";
import { asideOnlyGroup, groupForBlock, panelStateOf, poolGroupForBlock } from "../flowRunState";

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function eq<T>(got: T, want: T, msg: string): void {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
  }
}

const ASIDE: SequenceGroupSetAside[] = [
  { id: "g-m", kind: "mosaic", set_aside: [{ panel: "1-1", kind: "centring", for_now: true }] },
  { id: "g-p", kind: "pool", set_aside: [{ panel: "B", kind: "rejects", for_now: false }] },
];
// The scheduler is on the pool: `group` is the pool's, the mosaic is in the list only.
const POOL_GROUP = {
  id: "g-p", name: "Pool", kind: "pool", mode: "sequential", panel: "A",
  visit_elapsed_s: 0, panels_done: 0, panels_total: 2, set_aside: [], skipped: [],
  meridian_wait: false,
};
const run = (state: string, group_set_aside: SequenceGroupSetAside[] | undefined = ASIDE) =>
  ({ state, group: POOL_GROUP, group_set_aside } as unknown as SequenceState);

test("a group the scheduler is not on is read from the list, by id and kind", () => {
  const seq = run("running");
  eq(groupForBlock(seq, "g-m"), null, "premise: the mosaic is not the published group");
  const mosaic = asideOnlyGroup(seq, "g-m", "mosaic");
  eq(mosaic?.id, "g-m", "the mosaic's stand-in");
  eq(mosaic?.kind, "mosaic", "its kind");
  eq(panelStateOf("1-1", mosaic, seq), { kind: "set_aside", reason: "", forNow: true },
    "the set-aside panel, with no reason and its for_now");
  eq(panelStateOf("1-2", mosaic, seq), null, "a panel that is not set aside has no state");
});

test("no shooting state is invented for the group's other members", () => {
  const seq = run("running");
  const pool = asideOnlyGroup(seq, "g-p", "pool");
  eq(pool?.set_aside, [{ reason: "", panel: "B", kind: "rejects", for_now: false }], "the pool's rows");
  eq(panelStateOf("A", pool, seq), null, "the pool's running candidate is not drawn as shot");
  eq(panelStateOf("B", pool, seq), { kind: "set_aside", reason: "", forNow: false }, "its set-aside");
});

test("a mosaic id asked as a pool, and a pool id asked as a mosaic, are not found", () => {
  const seq = run("running");
  eq(asideOnlyGroup(seq, "g-m", "pool"), null, "a mosaic id asked as a pool");
  eq(asideOnlyGroup(seq, "g-p", "mosaic"), null, "a pool id asked as a mosaic");
});

test("null for a run that is not live, an empty id, an unknown id, no list", () => {
  eq(asideOnlyGroup(run("complete"), "g-m", "mosaic"), null, "a finished run");
  eq(asideOnlyGroup(run("idle"), "g-m", "mosaic"), null, "no run");
  eq(asideOnlyGroup(run("running"), "", "mosaic"), null, "an empty id");
  eq(asideOnlyGroup(run("running"), null, "mosaic"), null, "no id");
  eq(asideOnlyGroup(run("running"), "g-other", "mosaic"), null, "another id");
  eq(asideOnlyGroup(run("running"), "1-1", "mosaic"), null, "a panel label as an id");
  eq(asideOnlyGroup({ state: "running", group: POOL_GROUP } as unknown as SequenceState, "g-m", "mosaic"), null,
    "the list absent");
  eq(asideOnlyGroup(undefined, "g-m", "mosaic"), null, "no state");
});

test("the published-group readers keep their contract: null for a group that is not the active one", () => {
  const seq = run("running");
  eq(groupForBlock(seq, "g-m"), null, "groupForBlock, a mosaic that is not active");
  eq(poolGroupForBlock(seq, "g-m"), null, "poolGroupForBlock, a mosaic id");
  eq(poolGroupForBlock(seq, "g-p")?.id, "g-p", "poolGroupForBlock, the active pool");
});

const total = passed + failed;
console.log(`w1355AsideOnlyGroup.test: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
