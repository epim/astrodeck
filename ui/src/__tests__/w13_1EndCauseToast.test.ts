// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// w13_1EndCauseToast.test.ts - WP 13.1 (#1313): the toast a run's `error`
// raises states the engine's own words (`end_cause`) and no longer tells the
// operator to open the event log for a message it holds; with no cause (an
// older server) it is the toast it always was.
//
//     npx tsx src/__tests__/w13_1EndCauseToast.test.ts
//
// MUTANT "the store stops passing endCause": RED -
//   x an error toast states the engine's words: ...

class MemStorage {
  private m = new Map<string, string>();
  getItem(k: string): string | null { return this.m.has(k) ? (this.m.get(k) as string) : null; }
  setItem(k: string, v: string): void { this.m.set(k, String(v)); }
  removeItem(k: string): void { this.m.delete(k); }
  clear(): void { this.m.clear(); }
}
const g = globalThis as unknown as { localStorage?: Storage; document?: unknown; window?: unknown };
if (typeof g.localStorage === "undefined") g.localStorage = new MemStorage() as unknown as Storage;
if (typeof g.window === "undefined") {
  g.window = { location: { pathname: "/", host: "localhost", protocol: "http:" } };
}
if (typeof g.document === "undefined") {
  g.document = {
    documentElement: {
      classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
      style: { setProperty() {}, getPropertyValue: () => "" },
    },
  };
}

const { useStore } = await import("../store");

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(c: boolean, msg: string): void { if (!c) throw new Error(msg); }

function fail(data: Record<string, unknown>) {
  useStore.setState({ toasts: [], sequence: { state: "running" } } as never);
  useStore.getState().handleEvent({
    type: "sequence", ts: 1, data: { state: "error", end_reason: "error", ...data },
  });
  return useStore.getState().toasts.find((t) => t.kind === "sequence");
}

test("an error toast states the engine's words", () => {
  const t = fail({ detail: "camera stopped answering after 3 tries",
                   end_cause: "camera stopped answering after 3 tries" });
  assert(t != null, "no sequence toast was raised (the precondition)");
  assert(/Camera stopped answering after 3 tries\./.test(t!.detail ?? ""),
    `the toast says: ${t!.detail}`);
  assert(!/event log/i.test(t!.detail ?? ""), `it still points at the log: ${t!.detail}`);
});

test("an error with an empty message states its class name", () => {
  const t = fail({ detail: "", end_cause: "TimeoutError" });
  assert(t != null && /TimeoutError\./.test(t.detail ?? ""), `the toast says: ${t?.detail}`);
  assert(!/event log/i.test(t!.detail ?? ""), `it points at the log: ${t!.detail}`);
});

test("with no end_cause the toast is the one it always was", () => {
  const t = fail({ detail: "disk full" });
  assert(t != null && /event log/i.test(t.detail ?? ""), `the unknown case lost its advice: ${t?.detail}`);
});

console.log(`w13_1EndCauseToast.test: ${passed}/${passed + failed} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total: passed + failed };
export { passed, failed };
