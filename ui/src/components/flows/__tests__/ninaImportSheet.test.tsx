// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// ninaImportSheet.test.tsx -- the NINA import review sheet and its library entry
// point (#766).
//
//   Run directly:  npx tsx src/components/flows/__tests__/ninaImportSheet.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// What is pinned: the warnings are listed WARN before NOTE (the operator reads
// what changed first), nothing is saved by looking at the sheet (SAVE FLOW is
// the only thing that posts the flow, CANCEL posts nothing), and the library has
// the control beside QUICK FLOW. The translation is the server's, tested there.

/* eslint-disable @typescript-eslint/no-explicit-any */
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
const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "Element", "Node", "Event",
  "CustomEvent", "MouseEvent", "localStorage", "getComputedStyle", "matchMedia",
  "WebSocket",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
installAutoRaf(g);
g.IS_REACT_ACT_ENVIRONMENT = true;

import { installAutoRaf } from "../../../testing/rafPolyfill";
import React from "react";
import { createRoot } from "react-dom/client";
import { act } from "react";

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  return Promise.resolve()
    .then(fn)
    .then(() => { passed++; })
    .catch((e) => { failed++; failures.push(`x ${name}: ${(e as Error).message}`); });
}
const assert = {
  ok(cond: unknown, msg?: string) { if (!cond) throw new Error(msg ?? "not ok"); },
  equal(a: unknown, b: unknown, msg?: string) {
    if (a !== b) throw new Error(msg ?? `${String(a)} !== ${String(b)}`);
  },
};

const { useStore } = await import("../../../store");
const { api } = await import("../../../api");
const { FlowLibrary } = await import("../FlowLibrary");
const {
  NinaImportSheet, orderWarnings, reviewHeading, ninaTypeName, NINA_IMPORT_LABEL,
} = await import("../NinaImportSheet");

const W = (code: string, level: "warn" | "note", text: string, type = "") =>
  ({ code, level, type, path: "", text });
const WARNINGS = [
  W("engine_does_it", "note", "ParkScope: every run parks the mount.",
    "NINA.Sequencer.SequenceItem.Telescope.ParkScope"),
  W("cooling_not_carried", "warn", "CoolCamera: cooling to -10 C is not carried.",
    "NINA.Sequencer.SequenceItem.Camera.CoolCamera"),
  W("absorbed", "note", "Center: the TARGET slews."),
  W("not_carried", "warn", "FindHome has no AstroFlows equivalent and was dropped.",
    "NINA.Sequencer.SequenceItem.Telescope.FindHome"),
];
const RESULT: any = {
  flow: { name: "LRGB M31", graph: { nodes: [], edges: [] } },
  warnings: WARNINGS,
  summary: { targets: 1, frames: 50, nodes: 9, wires: 11, warn: 2, note: 2,
             lines: ["1 target, 50 frames in all."] },
};

let root: ReturnType<typeof createRoot> | null = null;
function unmount() {
  if (!root) return;
  const r = root;
  root = null;
  act(() => { r.unmount(); });
}
async function render(el: React.ReactElement) {
  unmount();
  const host = document.getElementById("root")!;
  host.innerHTML = "";
  root = createRoot(host);
  await act(async () => { root!.render(el); });
}
const sheet = (over: Record<string, unknown> = {}) => {
  const calls = { save: 0, cancel: 0, explained: [] as string[] };
  const el = React.createElement(NinaImportSheet as any, {
    result: RESULT, fileName: "night.json", saving: false, saveReason: null,
    onSave: () => { calls.save++; }, onCancel: () => { calls.cancel++; },
    onExplain: (r: string) => { calls.explained.push(r); }, ...over,
  });
  return { calls, el };
};
const press = async (el: Element) => { await act(async () => { (el as HTMLElement).click(); }); };
const byText = (t: string) =>
  Array.from(document.querySelectorAll("button")).find((b) => (b.textContent || "").includes(t));

await test("orderWarnings lists every warn before any note and keeps each group's order", () => {
  const got = orderWarnings(WARNINGS as any).map((w) => w.code);
  assert.equal(got.join(","), "cooling_not_carried,not_carried,engine_does_it,absorbed");
});

await test("the heading says how many need a look and how many are notes", () => {
  assert.equal(reviewHeading(RESULT), "2 to check, 2 notes");
  assert.equal(reviewHeading({ summary: { ...RESULT.summary, warn: 0, note: 1 } } as any),
    "0 to check, 1 note");
});

await test("a type is shown without its namespace", () => {
  assert.equal(ninaTypeName("NINA.Sequencer.SequenceItem.Camera.CoolCamera"), "CoolCamera");
  assert.equal(ninaTypeName(""), "");
});

await test("the sheet lists the warnings WARN first, then NOTE, with the flow's name", async () => {
  await render(sheet().el);
  const rows = Array.from(document.querySelectorAll("[data-nina-level]"))
    .map((r) => r.getAttribute("data-nina-level"));
  assert.equal(rows.join(","), "warn,warn,note,note");
  assert.equal(document.querySelector("[data-nina-name]")?.textContent, "LRGB M31");
  assert.ok((document.querySelector("[data-nina-warnings]")?.textContent || "")
    .includes("CoolCamera"), "the class a warning is about is named");
});

await test("SAVE FLOW saves and nothing else does; CANCEL only cancels", async () => {
  const { calls, el } = sheet();
  await render(el);
  assert.equal(calls.save, 0, "looking at the sheet saved");
  await press(byText("CANCEL")!);
  assert.equal(calls.cancel, 1);
  assert.equal(calls.save, 0, "CANCEL saved");
  await press(byText("SAVE FLOW")!);
  assert.equal(calls.save, 1);
});

await test("a blocked SAVE FLOW explains itself instead of saving", async () => {
  const { calls, el } = sheet({ saveReason: "Saving a flow needs the operator role." });
  await render(el);
  await press(byText("SAVE FLOW")!);
  assert.equal(calls.save, 0);
  assert.equal(calls.explained.join("|"), "Saving a flow needs the operator role.");
});

await test("the sheet is closed with no result", async () => {
  await render(sheet({ result: null }).el);
  assert.equal(document.querySelectorAll("[data-nina-import]").length, 0);
});

await test("the library has IMPORT NINA SEQUENCE in the toolbar after QUICK FLOW", async () => {
  unmount();
  const st = useStore.getState() as any;
  useStore.setState({
    flows: { ...st.flows, cards: [], folders: [{ name: "My flows", count: 0, readonly: false }],
             libraryLoaded: true, libraryError: null,
             ui: { ...st.flows.ui, query: "", folderChip: "all", highlightId: null } },
    principal: { role: "admin", email: "t@t", caps: ["control.capture"] },
  } as any);
  (api as any).get = async (path: string) =>
    (path.includes("folders") ? [{ name: "My flows", count: 0, readonly: false }] : []);
  await render(React.createElement(FlowLibrary));
  const labels = Array.from(document.querySelectorAll("button"))
    .map((b) => (b.textContent || "").trim());
  const quick = labels.findIndex((t) => t === "QUICK FLOW");
  const nina = labels.findIndex((t) => t === NINA_IMPORT_LABEL);
  assert.ok(quick >= 0 && nina > quick, `QUICK FLOW at ${quick}, ${NINA_IMPORT_LABEL} at ${nina}`);
  assert.ok(document.querySelector("input[data-nina-file]"), "no file picker");
});

unmount();
console.log(`ninaImportSheet.test.tsx: ${passed} passed, ${failed} failed`);
if (failed) {
  failures.forEach((f) => console.error(f));
  (globalThis as unknown as { process?: { exit(code: number): void } }).process?.exit(1);
}
export const result = { passed, failed, total: passed + failed };
