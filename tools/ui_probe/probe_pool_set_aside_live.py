# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_pool_set_aside_live.py -- a RUNNING session's set-aside pool candidate
and its RETRY control, seen in a real Chromium in the classic editor and in
#/next, at a desktop and a phone width (#1336, WP 13.7).

jsdom proves the nodes exist, not that an operator can see and press them. This
probe starts a private simulator server (server_ctl.py, a port that is not 8800,
its own config and capture directories, a made-up polar site), saves a flow with
a POOL of three candidates and starts a REAL run on the simulator. The
simulator's staged solve failure (`--sim-solve-fault`) sits on the second
candidate, so the engine cannot centre it, sets it aside by its own rules and
publishes it in `state.group.set_aside`. No state is seeded.

With the run still live and the pool the active group, in each of

    classic at 1440 x 900, classic at 390 x 844 (touch),
    #/next at 1440 x 900, #/next at 390 x 844 (touch)

it selects the POOL stage and asserts, on the rendered page: the heading, the
candidate's row and the RETRY SET-ASIDE CANDIDATES button are visible with a
bounding box of real size (the button over 20 px each way) and inside the
viewport once scrolled to, the row says the candidate is set aside, and the
button is enabled (this server is open on loopback: an admin). A screenshot per
scene is written to the scratch directory. At the last scene it presses the
button once and asserts the note says the retry is queued for the run's next
selection.

Run with the SYSTEM python (Playwright), from anywhere:

    python tools/ui_probe/probe_pool_set_aside_live.py --ui-dir <built ui dir> \\
        --scratch <dir> --venv-python <server venv python> --port 8873

The server runs from this checkout's `server/` (PYTHONPATH). It is stopped on
the way out, however the probe ends. Prints one line per check and exits 1 on
any failure; refuses the rig's port like the rest of this harness.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
RIG_PORT = 8800
FLOW_ID = "probe-pool-live"
FLOW_NAME = "probe pool live"
POOL_NODE = "p"
MIN_BUTTON_PX = 20
#: The candidate the staged solve failure sits on, and the one the engine
#: therefore sets aside. M82 is 0.6 deg from M81, outside the fault's radius.
ASIDE_NAME = "M81"
#: RA hours, Dec degrees, radius degrees: M81, tight enough to spare M82.
SOLVE_FAULT = "9.926,69.065,0.3"
WAIT_ASIDE_S = 420
#: A made-up site, nobody's observatory: polar night in November, so the three
#: candidates (all circumpolar there) are up and the sun does not hold the run.
SITE = {"name": "probe fixture", "latitude": 70.1234567, "longitude": 20.7654321,
        "elevation_m": 0.0}
GRAPH = {
    "nodes": [
        {"id": POOL_NODE, "type": "pool", "x": 40, "y": 40,
         "params": {"members": "M82, M81, M101", "strategy": "Round robin", "quota": 1, "minAlt": 0, "moonSep": 0, "maxHA": 0}},
        {"id": "c", "type": "capture", "x": 320, "y": 40,
         "params": {"filter": "L", "exposure": 2.0, "gain": 100, "bin": "1",
                    "count": 30, "goal": 0}}],
    "edges": [{"from": POOL_NODE, "fromPort": "target", "to": "c", "toPort": "run"}]}

failures: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {what}", flush=True)
    if not ok:
        failures.append(what)


def http(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"null")


def ctl(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(HERE / "server_ctl.py"), *args],
                          capture_output=True, text=True, env=env)


def wait_for_aside(base: str) -> bool:
    """Poll the run's published state until it lists the staged candidate."""
    t0 = time.time()
    last = None
    while time.time() - t0 < WAIT_ASIDE_S:
        try:
            state = http("GET", f"{base}/api/sequence/state")
        except urllib.error.URLError:
            time.sleep(3)
            continue
        group = state.get("group") or {}
        names = [a.get("panel") for a in group.get("set_aside") or []]
        seen = (state.get("state"), group.get("panel"), tuple(names))
        if seen != last:
            print(f"      +{time.time() - t0:.0f}s run={seen[0]} on={seen[1]} set_aside={list(names)}",
                  flush=True)
            last = seen
        if ASIDE_NAME in names:
            return True
        time.sleep(3)
    return False


def listed_now(base: str) -> bool:
    group = http("GET", f"{base}/api/sequence/state").get("group") or {}
    return ASIDE_NAME in [a.get("panel") for a in group.get("set_aside") or []]


# ------------------------------------------------------------------ the page

def assert_control(page, scene: str) -> None:
    """The section as an operator meets it: each part has a real size and, once
    scrolled to, sits inside the viewport."""
    sec = page.locator('[data-testid="pool-set-aside"]')
    sec.wait_for(state="visible", timeout=20000)
    check(sec.is_visible(), f"[{scene}] the set-aside section is visible")
    heading = sec.get_by_text("SET ASIDE TONIGHT", exact=True)
    check(heading.count() == 1 and heading.is_visible(), f"[{scene}] the heading is visible")
    rows = page.locator('[data-testid="pool-set-aside-row"]')
    texts = [t.strip() for t in rows.all_inner_texts()]
    print(f"      rows: {texts}", flush=True)
    check(len(texts) == 1 and texts[0].startswith(f"{ASIDE_NAME}: set aside"),
          f"[{scene}] one row, {ASIDE_NAME} set aside ({texts})")
    vp = page.viewport_size
    for i in range(rows.count()):
        row = rows.nth(i)
        row.scroll_into_view_if_needed()
        b = row.bounding_box() or {"width": 0, "height": 0, "x": -1, "y": -1}
        check(row.is_visible() and b["width"] > 20 and b["height"] > 5,
              f"[{scene}] row {i + 1} has real size ({b['width']:.0f} x {b['height']:.0f})")
        check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5
              and 0 <= b["y"] and b["y"] + b["height"] <= vp["height"] + 0.5,
              f"[{scene}] row {i + 1} is inside the viewport once scrolled to")
    btn = page.locator('[data-testid="pool-set-aside-retry"] button')
    check(btn.count() == 1 and btn.is_visible(), f"[{scene}] the RETRY button is visible")
    btn.scroll_into_view_if_needed()
    b = btn.bounding_box() or {"width": 0, "height": 0, "x": -1, "y": -1}
    print(f"      button: x={b['x']:.0f} y={b['y']:.0f} w={b['width']:.0f} h={b['height']:.0f}"
          f" viewport={vp['width']}x{vp['height']}", flush=True)
    check(b["width"] > MIN_BUTTON_PX and b["height"] > MIN_BUTTON_PX,
          f"[{scene}] the button is over {MIN_BUTTON_PX} px each way")
    check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5
          and 0 <= b["y"] and b["y"] + b["height"] <= vp["height"] + 0.5,
          f"[{scene}] the button is inside the viewport once scrolled to")
    check(btn.inner_text().strip().upper() == "RETRY SET-ASIDE CANDIDATES",
          f"[{scene}] the button's words ({btn.inner_text().strip()!r})")
    check(btn.get_attribute("aria-disabled") in (None, "false"),
          f"[{scene}] the button is enabled for an admin")


def open_classic(page, phone: bool) -> None:
    page.goto(f"{BASE}/#/classic/flows")
    flow = page.locator(f'[data-flow-id="{FLOW_ID}"]')
    flow.tap(timeout=20000) if phone else flow.click(timeout=20000)
    node = page.locator(f'[data-node-id="{POOL_NODE}"]')
    if phone:
        node.wait_for(timeout=20000)
        node.locator('[aria-label="Edit parameters"]').tap(timeout=20000)
    else:
        node.click(position={"x": 40, "y": 14}, timeout=20000)


def open_next(page, phone: bool) -> None:
    if phone:
        page.goto(f"{BASE}/#/session/flows")
        page.locator(f'[data-testid="flow-open-{FLOW_ID}"]').tap(timeout=20000)
        row = page.locator('[data-testid="flow-stage-row"]').filter(has_text="TARGET POOL").first
        row.wait_for(timeout=20000)
        row.locator("button, [role=button]").first.tap()
        page.locator('[data-testid="session-flow-node"]').wait_for(timeout=10000)
    else:
        page.goto(f"{BASE}/#/session/flows?open={FLOW_ID}")
        page.locator(f'[data-testid="flow-node"][data-node-id="{POOL_NODE}"]').click(timeout=20000)


BASE = ""


def run_browser(scratch: Path) -> None:
    # Imported here: nothing else in this file needs it.
    from playwright.sync_api import sync_playwright
    scenes = [
        ("classic-1440", open_classic, False, {"width": 1440, "height": 900}),
        ("classic-390", open_classic, True, {"width": 390, "height": 844}),
        ("next-390", open_next, True, {"width": 390, "height": 844}),
        ("next-1440", open_next, False, {"width": 1440, "height": 900}),
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for i, (scene, opener, phone, viewport) in enumerate(scenes):
            if not listed_now(BASE):
                check(False, f"[{scene}] the run still lists {ASIDE_NAME} set aside")
                break
            ctx = browser.new_context(viewport=viewport, is_mobile=phone, has_touch=phone)
            page = ctx.new_page()
            opener(page, phone)
            assert_control(page, scene)
            page.screenshot(path=str(scratch / f"live-{scene}.png"))
            if i == len(scenes) - 1:
                press_once(page, scene, scratch)
            ctx.close()
        browser.close()


def press_once(page, scene: str, scratch: Path) -> None:
    page.locator('[data-testid="pool-set-aside-retry"] button').click()
    note = page.locator('[data-testid="pool-set-aside-note"]')
    note.wait_for(state="visible", timeout=20000)
    text = note.inner_text().strip()
    print(f"      note: {text!r}", flush=True)
    check(text.startswith(f"Retry queued for {ASIDE_NAME}") and "next selection" in text,
          f"[{scene}] the note says the retry is queued for the run's next selection")
    rows = [t.strip() for t in page.locator('[data-testid="pool-set-aside-row"]').all_inner_texts()]
    print(f"      rows after: {rows}", flush=True)
    # The engine may already have taken it up (and set it aside again, the
    # staged fault is still there): then the row is fresh and the button live.
    # While it is queued the button is locked, and the note is the one sentence
    # that says so: the lock sentence is not drawn beside it.
    if rows and rows[0].endswith("retry queued"):
        btn = page.locator('[data-testid="pool-set-aside-retry"] button')
        check(btn.get_attribute("aria-disabled") == "true",
              f"[{scene}] a queued row locks the button")
        check(page.locator('[data-testid="pool-set-aside-why"]').count() == 0,
              f"[{scene}] no lock sentence is drawn beside the note")
        said = page.evaluate(
            """() => [...document.querySelectorAll('[data-testid^="pool-set-aside-"]')]
                .filter(e => /retry queued/i.test(e.textContent)
                    && e.getAttribute('data-testid') !== 'pool-set-aside-row'
                    && !e.querySelector('[data-testid^="pool-set-aside-"]')).length""")
        check(said == 1, f"[{scene}] besides the row, one element says the retry is queued ({said})")
    page.screenshot(path=str(scratch / f"live-{scene}-after.png"))


def main() -> int:
    global BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8873)
    ap.add_argument("--ui-dir", required=True)
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--venv-python", default=None)
    args = ap.parse_args()
    if args.port == RIG_PORT:
        print(f"refusing port {RIG_PORT}: that is the rig's server", file=sys.stderr)
        return 2
    scratch = Path(args.scratch).resolve()
    cfg, cap = scratch / "cfg", scratch / "cap"
    venv = args.venv_python or str(REPO / "server" / ".venv" / "Scripts" / "python.exe")
    env = dict(os.environ, PYTHONPATH=str(REPO / "server"))
    BASE = f"http://127.0.0.1:{args.port}"

    started = ctl("start", "--fresh", "--port", str(args.port), "--config-dir", str(cfg),
                  "--capture-dir", str(cap), "--ui-dir", args.ui_dir,
                  "--venv-python", venv, "--sim-solve-fault", SOLVE_FAULT, env=env)
    print(started.stdout[-200:], started.stderr[-300:], flush=True)
    if started.returncode != 0:
        return 3
    try:
        http("PUT", f"{BASE}/api/site", {"site": SITE})
        http("POST", f"{BASE}/api/flows",
             {"flow": {"id": FLOW_ID, "name": FLOW_NAME, "folder": "My flows", "graph": GRAPH}})
        http("POST", f"{BASE}/api/flows/{FLOW_ID}/run", {})
        got = wait_for_aside(BASE)
        check(got, f"the simulator's run sets {ASIDE_NAME} aside by its own rules "
                   f"and publishes it in state.group.set_aside")
        if got:
            prog = http("GET", f"{BASE}/api/flows/{FLOW_ID}/progress")
            pool = next(b for b in prog["blocks"] if b["kind"] == "pool")
            group = (http("GET", f"{BASE}/api/sequence/state").get("group") or {})
            check(bool(pool.get("group_id")) and pool.get("group_id") == group.get("id"),
                  "the progress answer's pool group_id is the run's published group id")
            run_browser(scratch)
    finally:
        try:
            http("POST", f"{BASE}/api/sequence/abort", {})
        except (urllib.error.URLError, OSError):
            pass
        stopped = ctl("stop", "--config-dir", str(cfg))
        print(stopped.stdout.strip()[-200:], flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
