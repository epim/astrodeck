// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// p4UnreadableProfile.test.tsx - both Profiles screens draw a profile file the
// server could not read as one read-only line that says why, and never say "No
// profiles yet" while such a file is all there is (#1376, UI half).
//
//   Run directly:  npx tsx src/next/hubs/rig/profiles/__tests__/p4UnreadableProfile.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// `GET /api/profiles` lists a damaged file as `{id, name?, unreadable}` and
// nothing else (no `mode`, no `active`). Before this, a file that failed one
// optional rule vanished from the picker; when it was the only file the screen
// said "No profiles yet", which is false, and the operator had no way to learn
// that a file was there.
//
//   1. THE LINE: each unreadable name (else its id) and its reason appear in the
//      text once, inside an element marked `profile-unreadable`, with no button
//      in it (nothing to activate) and no `title` repeating the reason; it wraps
//      (`overflow-wrap: anywhere`) so a 160-character reason cannot run off a
//      phone. The reason is said once on the line, the section sentence says
//      what is true of every such profile.
//   2. THE EMPTY STATE IS FOR AN EMPTY LIBRARY: with only unreadable rows it is
//      absent; with `[]` it is present (the control).
//
// Mutants, each with the failure it produced when it was run from a byte backup:
//   7a ProfilesEditor.tsx `) : rows.length === 0 && unreadable.length === 0 ? (`
//      reduced to `) : rows.length === 0 ? (` -> the next-screen case "only
//      unreadable rows" finds `profiles-empty`.
//   7b ProfileList.tsx the same condition reduced -> the classic-screen case
//      "only unreadable rows" finds the text "No profiles yet".

/* eslint-disable @typescript-eslint/no-explicit-any */

// ------------------------------------------------------------------ css stub
// The editor is an area root and imports its own `profiles.css`; Node cannot
// load a `.css` file, so a synchronous load hook answers with an empty module.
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

// ---------------------------------------------------------------- jsdom first
const { JSDOM } = await import("jsdom");
const dom = new JSDOM(
  `<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/#/rig/devices/profiles", pretendToBeVisual: true },
);
const win = dom.window as any;

win.matchMedia = () => ({
  matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {},
});
win.WebSocket = class { close() {} addEventListener() {} send() {} };
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "FocusEvent", "PointerEvent", "Blob", "File",
  "localStorage", "getComputedStyle", "matchMedia", "WebSocket",
  "requestAnimationFrame", "cancelAnimationFrame", "ResizeObserver",
]) {
  const v = k === "window" ? win : win[k];
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

// ------------------------------------------------------------- the fixture
const READABLE_A = {
  id: "p-a", name: "Backyard SCT", mode: "alpaca", devices_count: 4,
  site_name: null, active: true, providers: null, optics: null,
};
const READABLE_B = {
  id: "p-b", name: "Dark site refractor", mode: "mixed", devices_count: 6,
  site_name: null, active: false, providers: null, optics: null,
};
/** The longest reason the server cuts (160 characters of rule plus the path). */
const NAMED_REASON =
  "fails validation: optics.focal_length_mm: input should be less than or equal to 20000 (and 1 more error)";
const NAMED_BAD = { id: "bad-optics", name: "Old reducer rig", unreadable: NAMED_REASON };
const FALLBACK_REASON = "this profile file could not be read";
const BLANK_BAD = { id: "blank-reason-file", unreadable: "" };

let serverRows: any[] = [];
g.fetch = async (url: string, init?: { method?: string }) => {
  const method = init?.method ?? "GET";
  const body = method === "GET" && /\/api\/profiles$/.test(String(url)) ? serverRows : {};
  return {
    ok: true, status: 200, statusText: "OK",
    headers: { get: () => "application/json" },
    json: async () => JSON.parse(JSON.stringify(body)),
    text: async () => "{}",
  };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../../../../store");
const { ProfilesEditor } = await import("../ProfilesEditor");
const ProfileList = (await import("../../../../../components/settings/ProfileList")).default;

// ------------------------------------------------------------------ harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
function eq<T>(got: T, want: T, msg: string): void {
  if (got !== want) throw new Error(`${msg} (expected ${String(want)}, got ${String(got)})`);
}

const ADMIN = {
  role: "admin", email: "admin@rig",
  caps: ["view.status", "view.preview", "view.media", "view.site_precise",
    "view.site_derived", "view.weather", "control.capture", "control.mount",
    "control.guide", "control.power", "config.safety", "config.solar_override",
    "control.reconnect", "config.backend", "config.site_optics", "config.alerts",
    "admin.users", "system.update"],
};

const container = win.document.getElementById("root") as any;
let rootRef: ReturnType<typeof createRoot> | null = null;
const settle = async (rounds = 4) => {
  for (let i = 0; i < rounds; i++) {
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  }
};
async function mount(screen: "next" | "classic", rows: any[]): Promise<void> {
  serverRows = rows;
  act(() => {
    useStore.setState({
      principal: ADMIN, authGate: "open", wsPhase: "up", equipConnected: true,
      toasts: [], confirm: null, sequence: { state: "idle" },
      status: { connected: {}, backend_links: [], busy_lanes: [] },
    } as never);
  });
  if (rootRef) act(() => { rootRef!.unmount(); });
  rootRef = createRoot(container);
  act(() => {
    rootRef!.render(createElement((screen === "next" ? ProfilesEditor : ProfileList) as any, {}));
  });
  await settle();
}
const qa = (sel: string) => [...container.querySelectorAll(sel)] as any[];
const text = () => (container.textContent || "") as string;
const count = (hay: string, needle: string): number => hay.split(needle).length - 1;

/** What one unreadable line must satisfy on either screen. */
function assertLine(el: any, label: string, reason: string): void {
  const t = (el.textContent || "") as string;
  assert(t.includes(label), `the line for ${label} does not name it: "${t}"`);
  assert(t.includes(reason), `the line for ${label} does not say why: "${t}"`);
  eq(count(text(), label), 1, `${label} is on the screen more than once, so a second copy exists`);
  eq(count(text(), reason), count(
    qa('[data-testid="profile-unreadable"]').map((n) => n.textContent).join("\n"), reason),
  `the reason "${reason}" is said outside the lines that own it`);
  eq(el.querySelectorAll("button, a, input").length, 0,
    `the line for ${label} holds a control, but an unreadable profile cannot be activated`);
  const titled = [el, ...el.querySelectorAll("[title]")]
    .filter((n: any) => (n.getAttribute("title") || "").includes(reason));
  eq(titled.length, 0, `the line for ${label} repeats its reason in a title`);
  const style = (el.getAttribute("style") || "").replace(/\s+/g, "");
  assert(style.includes("overflow-wrap:anywhere"),
    `the line for ${label} does not wrap a long reason: style="${style}"`);
}

const SCREENS: ("next" | "classic")[] = ["next", "classic"];

// ------------------------------------------------- 1. the line, both screens
for (const screen of SCREENS) {
  await test(`${screen}: each unreadable file is one read-only line with its name and reason`, async () => {
    await mount(screen, [READABLE_A, NAMED_BAD, READABLE_B, BLANK_BAD]);
    const lines = qa('[data-testid="profile-unreadable"]');
    eq(lines.length, 2, "one line per unreadable file");
    assertLine(lines[0], "Old reducer rig", NAMED_REASON);
    assertLine(lines[1], "blank-reason-file", FALLBACK_REASON);
    assert(text().includes("Backyard SCT") && text().includes("Dark site refractor"),
      "the readable profiles are no longer listed");
    eq(qa('[data-testid="profiles-unreadable-note"]').length, 1,
      "the section sentence is said once, not once per line");
  });
}

// ------------------------------------------ 2. the empty state is for empty
await test("next: only unreadable files is not an empty library", async () => {
  await mount("next", [NAMED_BAD]);
  eq(qa('[data-testid="profiles-empty"]').length, 0,
    "the empty card is shown beside a profile file that exists");
  eq(qa('[data-testid="profile-unreadable"]').length, 1, "the unreadable line");
  assert(!text().includes("No profiles yet"), "the screen says there are no profiles");
});

await test("classic: only unreadable files is not an empty library", async () => {
  await mount("classic", [NAMED_BAD]);
  assert(!text().includes("No profiles yet"), "the screen says there are no profiles");
  eq(qa('[data-testid="profile-unreadable"]').length, 1, "the unreadable line");
});

// ---------------------------------------------------------------- controls
await test("next: an empty library still says so, with no unreadable line", async () => {
  await mount("next", []);
  eq(qa('[data-testid="profiles-empty"]').length, 1, "the empty card");
  eq(qa('[data-testid="profile-unreadable"]').length, 0, "an unreadable line from nothing");
  eq(qa('[data-testid="profiles-unreadable-note"]').length, 0, "a section sentence from nothing");
});

await test("classic: an empty library still says so, with no unreadable line", async () => {
  await mount("classic", []);
  assert(text().includes("No profiles yet"), "the empty state is gone");
  eq(qa('[data-testid="profile-unreadable"]').length, 0, "an unreadable line from nothing");
  eq(qa('[data-testid="profiles-unreadable-note"]').length, 0, "a section sentence from nothing");
});

for (const screen of SCREENS) {
  await test(`${screen}: readable profiles alone draw no unreadable line`, async () => {
    await mount(screen, [READABLE_A, READABLE_B]);
    eq(qa('[data-testid="profile-unreadable"]').length, 0, "an unreadable line for readable rows");
    assert(text().includes("Backyard SCT"), "a readable profile is not listed");
  });
}

if (rootRef) act(() => { rootRef!.unmount(); });

// ---------------------------------------------------------------- report
const total = passed + failed;
console.log(`p4UnreadableProfile.test: ${passed}/${total} passed`);
for (const f of failures) console.log(f);
export default { passed, failed, total };
export { passed, failed, total };
