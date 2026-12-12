// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// setParkControl.test.tsx - "Set park here" (#1495) on BOTH surfaces: the
// #/next Mount sheet and the classic MountView.
//
//   Run directly:  npx tsx src/lib/__tests__/setParkControl.test.tsx
//   Also run by `npm test` (run-tests.mjs) and type-checked by `tsc -b`.
//
// WHAT IS UNDER TEST, and why each is here:
//
//   1. THE CONTROL IS OFFERED ONLY WHEN IT CAN WORK. It needs the mount to say
//      `can_set_park` AND the caller to hold BOTH `control.mount` and
//      `config.safety` (it changes where every park goes, the dawn and safety
//      parks included). An operator holds only the first: for them the control
//      is absent, not locked, because a locked button advertises a thing they
//      may not do.
//   2. IT ASKS FIRST, in words that carry information: what is stored, where
//      it applies (the dawn park and safety parks), and that nothing moves.
//      A cancelled question posts nothing.
//   3. THE RESULT IS THE MOUNT'S OWN ANSWER, and a refusal is the server's
//      reason verbatim, not "Success" and not "failed".
//   4. IT IS LOCKED, with the reason, while the mount is parked, moving or a
//      request is out.
//
// Named mutants (production edit, restored from a byte backup, sha compared):
//
//   sp1_no_flag    -- `m?.can_set_park === true` dropped from `showSetPark` in
//     BOTH surfaces: "x offered on a mount that cannot store a park".
//   sp2_one_cap    -- `&& canConfigSafety` dropped from `showSetPark`:
//     "x an operator without config.safety is offered the control".
//   sp3_no_confirm -- `await confirmDialog(...)` replaced by `true`:
//     "x pressing asks first".
//   sp4_title      -- the outcome's `title: res.message` made a constant:
//     "x the result is the mount's own answer".
//   sp5_parked     -- `m?.parked ? SET_PARK_PARKED_REASON` dropped from the
//     sheet's lock: "x locked while parked".
//
// disk-reads: ui/src/api.ts, ui/src/api/, ui/src/components/, ui/src/lib/, ui/src/next/, ui/src/store.ts, ui/src/views/

/* eslint-disable @typescript-eslint/no-explicit-any */

const { JSDOM } = await import("jsdom");
const dom = new JSDOM(
  `<!doctype html><html><body><div id="root"></div></body></html>`,
  { url: "http://local/#/rig/devices/mount", pretendToBeVisual: true },
);
const win = dom.window as any;
win.matchMedia = () => ({
  matches: false, addEventListener() {}, removeEventListener() {},
  addListener() {}, removeListener() {},
});
win.WebSocket = class { close() {} addEventListener() {} send() {} };
win.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
win.Element.prototype.setPointerCapture = function () {};
win.Element.prototype.releasePointerCapture = function () {};
win.Element.prototype.hasPointerCapture = function () { return true; };

const g = globalThis as any;
for (const k of [
  "window", "document", "navigator", "HTMLElement", "HTMLInputElement",
  "Element", "Node", "Event", "CustomEvent", "MouseEvent", "KeyboardEvent",
  "PointerEvent", "Image", "localStorage", "getComputedStyle", "matchMedia",
  "WebSocket", "requestAnimationFrame", "cancelAnimationFrame", "ResizeObserver",
]) {
  const v = k === "window" ? win : win[k];
  if (v === undefined) continue;
  Object.defineProperty(g, k, { value: v, writable: true, configurable: true });
}
g.IS_REACT_ACT_ENVIRONMENT = true;

// ------------------------------------------------------------- fetch recorder
const asked: string[] = [];
/** The next POST to this URL fragment answers with this status and body. */
let planted: { match: string; status: number; body: unknown } | null = null;
const STORED = {
  ok: true, status: "stored", code: "1",
  message: "Park position stored by the mount.",
  tracking_stopped: true,
  readback: {
    raw: "1:[0,default,0,-1920000]", parsed: { count: 1 }, verified: false,
    note: "the read-back (:Gpa#) is not documented by ZWO",
  },
};
g.fetch = async (url: string, init?: { method?: string; body?: string }) => {
  asked.push(`${init?.method ?? "GET"} ${String(url)}`);
  if (planted && String(url).includes(planted.match)) {
    const p = planted;
    planted = null;
    return {
      ok: p.status < 400, status: p.status, statusText: "X",
      json: async () => p.body,
    };
  }
  if (String(url).includes("/api/mount/set_park")) {
    return { ok: true, status: 200, statusText: "OK", json: async () => STORED };
  }
  if (String(url).includes("/api/catalog")) {
    return { ok: true, status: 200, statusText: "OK", json: async () => [] };
  }
  return { ok: true, status: 200, statusText: "OK", json: async () => ({}) };
};

const { createElement, act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useStore } = await import("../../store");
const { MountSheet } = await import("../../next/hubs/rig/sheets/mount");
const MountView = (await import("../../views/MountView")).default;
const {
  SET_PARK_CONFIRM_BODY, SET_PARK_CONFIRM_TITLE, SET_PARK_PARKED_REASON,
  setParkOutcome,
} = await import("../setPark");

// ------------------------------------------------------------------ harness
let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
async function testAsync(name: string, fn: () => Promise<void>): Promise<void> {
  try { await fn(); passed++; }
  catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function assert(cond: boolean, msg: string): void { if (!cond) throw new Error(msg); }
const settle = async () => {
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
};

const ADMIN = {
  role: "admin", email: "ad@rig",
  caps: ["view.status", "view.preview", "view.site_derived", "control.capture",
    "control.mount", "control.guide", "config.safety"],
};
const OPERATOR = {
  role: "operator", email: "op@rig",
  caps: ["view.status", "view.preview", "view.site_derived", "control.capture",
    "control.mount", "control.guide"],
};

function status(over: Record<string, unknown> = {}) {
  return {
    connected: { telescope: { connected: true, name: "ZWO AM5N" } },
    looping: false, busy_lanes: [], busy: null,
    backend_links: [{ role: "telescope", connected: true, error: null }],
    mount: {
      ra_hours: 20.5, dec_deg: 60.1, ra_str: "20h 30m", dec_str: "+60° 06'",
      alt: 62, az: 41, tracking: true, parked: false, slewing: false,
      tracking_rate: "sidereal", can_set_tracking_rate: true,
      can_find_home: true, can_set_park: true, max_rate_deg_s: 1.44,
      pointing: { verified: false, reason: "n/a", error_arcmin: 2.4 },
      ...over,
    },
    meridian: {
      status: "counting", hours_to_flip: 1.63, flip_enabled: true,
      pier_side: "east",
    },
  };
}
function seed(mountOver: Record<string, unknown> = {},
  principal: unknown = ADMIN): void {
  act(() => {
    useStore.setState({
      status: status(mountOver), equipConnected: true, wsPhase: "up",
      authGate: "open", principal, sequence: { state: "idle" },
      polar: { state: "idle", az_error: 0, alt_error: 0, total_error: 0,
        progress: 0, message: "", source: null },
      logs: [], config: { safety: { solar_avoidance: true, solar_exclusion_deg: 30 } },
      mountOp: null, toasts: [], confirm: null, locked: false,
    } as never);
  });
}

const container = win.document.getElementById("root") as any;
let rootRef: ReturnType<typeof createRoot> | null = null;
function mount(which: "sheet" | "classic"): void {
  if (rootRef) act(() => { rootRef!.unmount(); });
  rootRef = createRoot(container);
  act(() => {
    rootRef!.render(which === "sheet"
      ? createElement(MountSheet as any, { params: {}, depth: 0 })
      : createElement(MountView as any));
  });
}
const q = (sel: string) => container.querySelector(sel) as any;
const click = (node: any): void => {
  assert(node != null, "click target missing");
  act(() => { node.dispatchEvent(new win.MouseEvent("click", { bubbles: true, cancelable: true })); });
};
const confirmReq = () => (useStore.getState() as any).confirm;
const answer = (ok: boolean) => act(() => { useStore.getState().resolveConfirm(ok); });
const toasts = (): { level?: string; title?: string; detail?: string }[] =>
  ((useStore.getState().toasts ?? []) as any[]);
const lastToast = (): string => {
  const t = toasts();
  const top = t[t.length - 1];
  return top ? `${top.title ?? ""} | ${top.detail ?? ""}` : "";
};
const posted = () => asked.filter((a) => a === "POST /api/mount/set_park");
const SEL = '[data-testid="mount-set-park"]';

for (const which of ["sheet", "classic"] as const) {
  const tag = which === "sheet" ? "#/next sheet" : "classic MountView";

  // ---------------------------------------------------- 0. precondition
  seed();
  mount(which);
  await settle();
  test(`${tag}: mounted the real mount surface (not a blank page)`, () => {
    assert(q('[data-testid="mount-stop"]') != null, "no Stop control: nothing rendered");
  });

  // ------------------------------------------------------ 1. who sees it
  test(`${tag}: offered to a caller with both caps on a mount that can store a park`, () => {
    assert(q(SEL) != null, "no Set park here control for an admin on a capable mount");
  });
  test(`${tag}: the label says what it does`, () => {
    assert(/set park here/i.test(q(SEL).textContent || ""),
      `label: ${q(SEL).textContent}`);
  });

  seed({ can_set_park: false });
  mount(which);
  await settle();
  test(`${tag}: offered on a mount that cannot store a park`, () => {
    assert(q(SEL) == null, "offered on a mount that cannot store a park");
  });
  seed({ can_set_park: undefined });
  mount(which);
  await settle();
  test(`${tag}: absent flag (an older server) hides it`, () => {
    assert(q(SEL) == null, "offered when the server never said it could");
  });

  seed({}, OPERATOR);
  mount(which);
  await settle();
  test(`${tag}: an operator without config.safety is not offered the control`, () => {
    assert(q(SEL) == null,
      "an operator without config.safety is offered the control");
    assert(q('[data-testid="mount-stop"]') != null, "the surface itself vanished");
  });

  // ------------------------------------------------------ 2. it asks first
  seed();
  mount(which);
  await settle();
  asked.length = 0;
  await testAsync(`${tag}: pressing asks first, in words that carry information`, async () => {
    click(q(SEL));
    await settle();
    const req = confirmReq();
    assert(req != null, "one tap rewrote the mount's park position with no question");
    assert(req.title === SET_PARK_CONFIRM_TITLE, `title: ${req.title}`);
    assert(req.body === SET_PARK_CONFIRM_BODY, "body is not the shared copy");
    const body = String(req.body);
    for (const must of [/current position as its park position/,
      /dawn park/, /safety parks/, /Nothing moves now/, /Tracking is switched off/]) {
      assert(must.test(body), `the question does not say ${must}: ${body}`);
    }
    assert(posted().length === 0, "posted before the operator confirmed");
    answer(false);
    await settle();
    assert(posted().length === 0, "a cancelled question still posted");
  });

  // -------------------------------------------- 3. confirmed: the answer
  await testAsync(`${tag}: a confirmed press posts once and shows the mount's own answer`, async () => {
    seed();
    mount(which);
    await settle();
    asked.length = 0;
    click(q(SEL));
    await settle();
    answer(true);
    await settle();
    assert(posted().length === 1, `posts: ${JSON.stringify(asked)}`);
    const t = lastToast();
    assert(t.startsWith("Park position stored by the mount."), `toast: ${t}`);
    assert(/read-back is unverified/.test(t), `the unverified read-back is not said: ${t}`);
    assert(/Tracking was switched off/.test(t), `tracking is not mentioned: ${t}`);
    assert(toasts()[toasts().length - 1].level === "success", "not a success toast");
  });

  await testAsync(`${tag}: a refusal shows the server's reason verbatim`, async () => {
    seed();
    mount(which);
    await settle();
    planted = {
      match: "/api/mount/set_park", status: 409,
      body: { detail: { detail: "the mount has not been homed since it was "
        + "powered; press Home first", code: "set_park_refused" } },
    };
    click(q(SEL));
    await settle();
    answer(true);
    await settle();
    const t = lastToast();
    assert(/press Home first/.test(t), `the refusal reason did not reach the user: ${t}`);
    assert(!/stored/i.test(t), `a refusal read as stored: ${t}`);
    assert(toasts()[toasts().length - 1].level === "error", "not an error toast");
  });

  // ----------------------------------------------------------- 4. locks
  seed({ parked: true });
  mount(which);
  await settle();
  await testAsync(`${tag}: locked while parked, and says why`, async () => {
    const btn = q(SEL);
    assert(btn != null, "the control vanished while parked instead of explaining");
    asked.length = 0;
    click(btn);
    await settle();
    assert(confirmReq() == null, "a parked mount's press opened the question");
    assert(posted().length === 0, "posted while parked");
    const reasonShown = (btn.getAttribute("title") || "")
      + " " + (container.textContent || "") + " " + lastToast();
    assert(reasonShown.includes("already at its park pose"),
      `nothing says why: ${reasonShown}`);
    assert(SET_PARK_PARKED_REASON.includes("already at its park pose"), "copy drifted");
  });
  seed({ slewing: true });
  mount(which);
  await settle();
  await testAsync(`${tag}: locked while the mount is moving`, async () => {
    asked.length = 0;
    click(q(SEL));
    await settle();
    assert(confirmReq() == null, "a moving mount's press opened the question");
    assert(posted().length === 0, "posted while slewing");
  });
}

// ----------------------------------------------------------- the outcome copy
test("the outcome leads with the mount's answer, then the read-back, then tracking", () => {
  const o = setParkOutcome({
    ok: true, status: "stored", message: "Park position stored by the mount.",
    tracking_stopped: true,
    readback: { raw: null, parsed: null, verified: false,
      note: "the mount did not answer the read-back (:Gpa#); the park position was stored but is unverified" },
  });
  assert(o.title === "Park position stored by the mount.", o.title);
  assert(o.detail.startsWith("the mount did not answer the read-back"), o.detail);
  assert(o.detail.endsWith("Tracking was switched off."), o.detail);
});
test("an already-stored answer is passed through, not rewritten as a success", () => {
  const o = setParkOutcome({
    ok: true, status: "already_stored", message: "The mount already holds this "
      + "position as its park position; nothing changed.",
    tracking_stopped: false,
  });
  assert(/nothing changed/.test(o.title), o.title);
  assert(o.detail === "", `unexpected detail: ${o.detail}`);
});

if (rootRef) act(() => { rootRef!.unmount(); });

const total = passed + failed;
console.log(`setParkControl.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
export default { passed, failed, total };
export { passed, failed, total };
