// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// p4ListProfileLibrary.test.ts - the profile list keeps a file the server could
// not read apart from the profiles it could (#1376, UI half).
//
//   Run directly:  npx tsx src/api/__tests__/p4ListProfileLibrary.test.ts
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// `GET /api/profiles` lists a damaged profile file as `{id, name?, unreadable}`
// beside the readable rows. Ten callers of `listProfiles` read `mode`,
// `devices_count` or `active` off every element, so the one helper they all
// share must hand them readable rows only; `listProfileLibrary` is the reading
// for the two screens that show the unreadable ones.
//
// Mutant "listProfiles returns the raw list" (backends.ts, the one-line
// definition of `listProfiles`): the second case sees four elements, not two.
//
// Convention: no jsdom needed; printed tally plus the `{ passed, failed, total }`
// export (shell-and-tests.md section 4).

/* eslint-disable @typescript-eslint/no-explicit-any */

// `../backends` reaches `api.ts` -> `lib/base.ts`, which reads `window.location`
// at module scope. Stub first, import dynamically.
(globalThis as unknown as { window: unknown }).window = {
  location: { pathname: "/", origin: "http://local" },
} as unknown as Window;

const READABLE_A = {
  id: "backyard", name: "Backyard SCT", mode: "alpaca" as const, devices_count: 4,
  site_name: null, active: true,
};
const READABLE_B = {
  id: "refractor", name: "Dark site refractor", mode: "mixed" as const, devices_count: 6,
  site_name: null, active: false,
};
const NAMED_BAD = {
  id: "bad-optics", name: "Old reducer rig",
  unreadable: "fails validation: optics.focal_length_mm: input should be less than or equal to 20000",
};
const EMPTY_REASON = { id: "blank-reason", unreadable: "" };

let answer: unknown = [];
let asks = 0;
(globalThis as any).fetch = async (_url: any, _init: any) => {
  asks += 1;
  return {
    ok: true, status: 200, statusText: "OK",
    headers: { get: () => "application/json" },
    json: async () => JSON.parse(JSON.stringify(answer)),
    text: async () => "{}",
  };
};

const { listProfileLibrary, listProfiles, UNREADABLE_PROFILE_FALLBACK } =
  await import("../backends");

// ------------------------------------------------------------------ harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function eq<T>(got: T, want: T, msg: string): void {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg} (expected ${JSON.stringify(want)}, got ${JSON.stringify(got)})`);
  }
}

// -------------------------------------------------------------- 1. partition
await test("listProfileLibrary splits readable rows from unreadable ones in one request", async () => {
  answer = [READABLE_A, NAMED_BAD, READABLE_B, EMPTY_REASON];
  asks = 0;
  const lib = await listProfileLibrary();
  eq(lib.rows.map((r) => r.id), ["backyard", "refractor"], "the readable rows");
  eq(lib.unreadable.map((r) => r.id), ["bad-optics", "blank-reason"], "the unreadable rows");
  eq(asks, 1, "the library read the list more than once");
});

await test("an unreadable row keeps its name and its reason, an empty reason reads as the fallback", async () => {
  answer = [READABLE_A, NAMED_BAD, READABLE_B, EMPTY_REASON];
  const lib = await listProfileLibrary();
  eq(lib.unreadable[0], NAMED_BAD, "a named row with a reason passes through");
  eq(lib.unreadable[1], { id: "blank-reason", unreadable: UNREADABLE_PROFILE_FALLBACK },
    "an empty reason is a broken reason, never a readable profile");
  eq(UNREADABLE_PROFILE_FALLBACK, "this profile file could not be read", "the fallback sentence");
});

// ------------------------------------------------------------- 2. containment
await test("listProfiles hands its ten callers the readable rows only", async () => {
  answer = [READABLE_A, NAMED_BAD, READABLE_B, EMPTY_REASON];
  const rows = await listProfiles();
  eq(rows.length, 2, "an unreadable element reached a caller that reads `mode` off every row");
  eq(rows.every((r) => typeof r.mode === "string" && !("unreadable" in r)), true,
    "a row without a mode reached a caller");
});

// -------------------------------------------------------------- 3. controls
await test("a list with no unreadable file reads exactly as before", async () => {
  answer = [READABLE_A, READABLE_B];
  const lib = await listProfileLibrary();
  eq(lib.rows, [READABLE_A, READABLE_B], "readable rows pass through untouched");
  eq(lib.unreadable, [], "nothing is unreadable");
  eq(await listProfiles(), [READABLE_A, READABLE_B], "listProfiles on the same answer");
});

await test("an empty library is empty on both sides", async () => {
  answer = [];
  const lib = await listProfileLibrary();
  eq(lib, { rows: [], unreadable: [] }, "an empty answer");
});

// ---------------------------------------------------------------- report
const total = passed + failed;
console.log(`p4ListProfileLibrary.test: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
export default { passed, failed, total };
export { passed, failed, total };
