# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_pool_set_aside.py -- a POOL's set-aside candidates and their RETRY
control, seen in a real Chromium at a desktop and a phone width (#1245, WP 12.3).

jsdom proves the nodes exist, not that an operator can see and press them. This
probe starts a private simulator server (server_ctl.py, a port that is not 8800,
its own config and capture directories, a made-up site), saves a flow with a
POOL node and seeds a DORMANT session that holds a set-aside-tonight record for
one candidate and a for-now (timed centring) record for another, then in the
classic flow editor at 1440 x 900 and 390 x 844 (touch) selects the POOL node
and asserts, on the rendered page:

  * the heading, both candidate rows and the RETRY SET-ASIDE CANDIDATES button
    are visible with a bounding box of real size (the button wider and taller
    than 20 px, the rows with text height), and each is inside the viewport once
    scrolled into view, the way an operator reaches it;
  * the rows say "set aside tonight" and "set aside for now ..." in the pool's
    own order, and the button is enabled (this server is open on loopback: the
    principal is an admin).

At desktop width it then presses the button once and asserts the note reads
"Cleared ..." and the rows and the button are gone. One screenshot per width is
written before the press (pool-phone.png, pool-desktop.png) and one after it.

Run with the SYSTEM python (Playwright), from anywhere:

    python tools/ui_probe/probe_pool_set_aside.py --ui-dir <built ui dir> \\
        --scratch <dir> --venv-python <server venv python> --port 8872

The server runs from this checkout's `server/` (PYTHONPATH), whatever the venv's
own install is. It is stopped on the way out, however the probe ends. Prints one
line per check and exits 1 on any failure; refuses the rig's port like the rest
of this harness.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
RIG_PORT = 8800
FLOW_ID = "probe-pool"
FLOW_NAME = "probe pool"
POOL_NODE = "p"
MIN_BUTTON_PX = 20
#: A made-up site, nobody's observatory.
SITE = {"name": "probe fixture", "latitude": 12.3456789, "longitude": -45.6789012,
        "elevation_m": 0.0}
GRAPH = {
    "nodes": [
        {"id": POOL_NODE, "type": "pool", "x": 40, "y": 40,
         "params": {"members": "M42, M13", "minAlt": 0, "moonSep": 0, "maxHA": 0}},
        {"id": "c", "type": "capture", "x": 320, "y": 40,
         "params": {"filter": "L", "exposure": 60.0, "gain": 100, "bin": "1",
                    "count": 5, "goal": 0}}],
    "edges": [{"from": POOL_NODE, "fromPort": "target", "to": "c", "toPort": "run"}]}

failures: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {what}", flush=True)
    if not ok:
        failures.append(what)


# ------------------------------------------------------------------ seeding

def seed_session(config_dir: str, capture_dir: str) -> None:
    """Under the SERVER's venv python: write a dormant session of the saved
    flow with two set-aside records tonight, by the store's own code."""
    os.environ["ASTRODECK_CONFIG_DIR"] = config_dir
    os.environ["ASTRODECK_CAPTURE_DIR"] = capture_dir
    import time
    from astrodeck.events import night_key
    from astrodeck.flows.compile import compile_plan
    from astrodeck.flows.models import FlowGraph
    from astrodeck.flows.to_plan import to_sequence_plan
    from astrodeck.sequence.session import Session, session_store

    graph = FlowGraph.model_validate(GRAPH)
    compiled = compile_plan(graph, FLOW_NAME)
    plan, _ = to_sequence_plan(compiled, graph, flow_id=FLOW_ID)
    members = [t for t in plan.targets
               if any(g.id == t.mosaic_group and g.kind == "pool" for g in plan.groups)]
    if len(members) != 2:
        raise SystemExit(f"premise: the pool kept its group, got {len(members)} members")
    now = time.time()
    s = Session(name="probe pool session", status="dormant", plan=plan,
                nights=[night_key(now)], origin="flow", origin_id=FLOW_ID)
    s.note_set_aside(members[0].id, "probe", night=night_key(now),
                     kind="centring", ts=now - 300.0)
    s.note_set_aside(members[1].id, "probe", night=night_key(now),
                     kind="floor", ts=now - 300.0)
    session_store.save(s)
    print(json.dumps({"seeded": s.id, "members": [m.name for m in members]}))


# ------------------------------------------------------------------ server

def http(method: str, url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"null")


def ctl(*args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(HERE / "server_ctl.py"), *args],
                          capture_output=True, text=True, env=env)


# ------------------------------------------------------------------ the page

def box(page, selector: str) -> dict | None:
    return page.evaluate(
        """(sel) => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return {x: r.x, y: r.y, w: r.width, h: r.height,
                    vw: window.innerWidth, vh: window.innerHeight};
        }""", selector)


def inside(b: dict) -> bool:
    return (b["x"] >= 0 and b["y"] >= 0 and b["x"] + b["w"] <= b["vw"] + 0.5
            and b["y"] + b["h"] <= b["vh"] + 0.5)


def assert_control(page, width: int) -> None:
    """The section as an operator meets it: each part has a real size and, once
    scrolled to, sits inside the viewport."""
    sec = page.locator('[data-testid="pool-set-aside"]')
    sec.wait_for(state="visible", timeout=20000)
    check(sec.is_visible(), f"[{width}] the set-aside section is visible")
    heading = sec.get_by_text("SET ASIDE TONIGHT", exact=True)
    check(heading.count() == 1 and heading.is_visible(), f"[{width}] the heading is visible")
    rows = page.locator('[data-testid="pool-set-aside-row"]')
    texts = [t.strip() for t in rows.all_inner_texts()]
    print(f"      rows: {texts}", flush=True)
    check(len(texts) == 2, f"[{width}] two candidate rows ({len(texts)})")
    check(len(texts) == 2 and texts[0] == "M42: set aside for now; tried once more tonight"
          and texts[1] == "M13: set aside tonight",
          f"[{width}] the rows say for now and for tonight, in the pool's order")
    for i in range(rows.count()):
        row = rows.nth(i)
        row.scroll_into_view_if_needed()
        b = row.bounding_box() or {"width": 0, "height": 0}
        vp = page.viewport_size
        check(row.is_visible() and b["width"] > 20 and b["height"] > 5,
              f"[{width}] row {i + 1} has real size ({b['width']:.0f} x {b['height']:.0f})")
        check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5
              and 0 <= b["y"] and b["y"] + b["height"] <= vp["height"] + 0.5,
              f"[{width}] row {i + 1} is inside the viewport once scrolled to")
    btn = page.locator('[data-testid="pool-set-aside-retry"] button')
    check(btn.count() == 1 and btn.is_visible(), f"[{width}] the RETRY button is visible")
    btn.scroll_into_view_if_needed()
    b = btn.bounding_box() or {"width": 0, "height": 0, "x": -1, "y": -1}
    vp = page.viewport_size
    print(f"      button: x={b['x']:.0f} y={b['y']:.0f} w={b['width']:.0f} h={b['height']:.0f}"
          f" viewport={vp['width']}x{vp['height']}", flush=True)
    check(b["width"] > MIN_BUTTON_PX and b["height"] > MIN_BUTTON_PX,
          f"[{width}] the button is over {MIN_BUTTON_PX} px each way")
    check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5
          and 0 <= b["y"] and b["y"] + b["height"] <= vp["height"] + 0.5,
          f"[{width}] the button is inside the viewport once scrolled to")
    check(btn.inner_text().strip() == "RETRY SET-ASIDE CANDIDATES",
          f"[{width}] the button's words ({btn.inner_text().strip()!r})")
    check(btn.get_attribute("aria-disabled") is None, f"[{width}] the button is enabled for an admin")


def open_pool(page, base: str, phone: bool) -> None:
    page.goto(f"{base}/#/classic/flows")
    page.locator(f'[data-flow-id="{FLOW_ID}"]').click(timeout=20000) if not phone \
        else page.locator(f'[data-flow-id="{FLOW_ID}"]').tap(timeout=20000)
    if not phone:
        page.locator(f'[data-node-id="{POOL_NODE}"]').click(position={"x": 40, "y": 14},
                                                            timeout=20000)
        return
    page.locator(f'[data-node-id="{POOL_NODE}"]').wait_for(timeout=20000)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8872)
    ap.add_argument("--ui-dir", required=False)
    ap.add_argument("--scratch", required=False)
    ap.add_argument("--venv-python", default=None)
    ap.add_argument("--seed-session", nargs=2, metavar=("CONFIG_DIR", "CAPTURE_DIR"),
                    help="internal: run under the server venv to seed the session")
    args = ap.parse_args()
    if args.seed_session:
        seed_session(*args.seed_session)
        return 0
    if args.port == RIG_PORT:
        print(f"refusing port {RIG_PORT}: that is the rig's server", file=sys.stderr)
        return 2
    scratch = Path(args.scratch).resolve()
    cfg, cap = scratch / "cfg", scratch / "cap"
    venv = args.venv_python or str(REPO / "server" / ".venv" / "Scripts" / "python.exe")
    env = dict(os.environ, PYTHONPATH=str(REPO / "server"))
    base = f"http://127.0.0.1:{args.port}"

    started = ctl("start", "--fresh", "--port", str(args.port), "--config-dir", str(cfg),
                  "--capture-dir", str(cap), "--ui-dir", args.ui_dir,
                  "--venv-python", venv, env=env)
    print(started.stdout[-400:], started.stderr[-400:], flush=True)
    if started.returncode != 0:
        return 3
    try:
        http("PUT", f"{base}/api/site", {"site": SITE})
        http("POST", f"{base}/api/flows",
             {"flow": {"id": FLOW_ID, "name": FLOW_NAME, "folder": "My flows", "graph": GRAPH}})
        seeded = subprocess.run(
            [venv, str(Path(__file__).resolve()), "--seed-session", str(cfg), str(cap)],
            capture_output=True, text=True, env=env)
        print(seeded.stdout.strip(), seeded.stderr.strip()[-400:], flush=True)
        check(seeded.returncode == 0, "a dormant session with two set-aside candidates is seeded")
        prog = http("GET", f"{base}/api/flows/{FLOW_ID}/progress")
        pool = next(b for b in prog["blocks"] if b["kind"] == "pool")
        check(len(pool.get("set_aside", [])) == 2 and bool(pool.get("group_id")),
              "the server's own progress answer lists both candidates and the pool's group")
        run_browser(base, scratch)
    finally:
        stopped = ctl("stop", "--config-dir", str(cfg))
        print(stopped.stdout.strip()[-200:], flush=True)
    return 1 if failures else 0


def run_browser(base: str, scratch: Path) -> None:
    # Imported here: --seed-session runs under the server's venv, which has none.
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        # PHONE FIRST: the press at desktop width clears the session's records.
        ctx = browser.new_context(viewport={"width": 390, "height": 844},
                                  is_mobile=True, has_touch=True)
        page = ctx.new_page()
        open_pool(page, base, phone=True)
        phone_open(page)
        assert_control(page, 390)
        page.screenshot(path=str(scratch / "pool-phone.png"))
        ctx.close()

        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        open_pool(page, base, phone=False)
        assert_control(page, 1440)
        page.screenshot(path=str(scratch / "pool-desktop.png"))
        page.locator('[data-testid="pool-set-aside-retry"] button').click()
        note = page.locator('[data-testid="pool-set-aside-note"]')
        note.wait_for(state="visible", timeout=20000)
        page.wait_for_timeout(500)
        text = note.inner_text().strip()
        print(f"      note: {text!r}", flush=True)
        check(text.startswith("Cleared "), "[1440] the note reads Cleared ...")
        check(page.locator('[data-testid="pool-set-aside-row"]').count() == 0,
              "[1440] the rows are gone after the press")
        check(page.locator('[data-testid="pool-set-aside-retry"]').count() == 0,
              "[1440] the button is gone after the press")
        page.screenshot(path=str(scratch / "pool-desktop-after.png"))
        browser.close()


def phone_open(page) -> None:
    """The phone's graph draws each stage with a pencil (aria-label "Edit
    parameters"); tapping the POOL's opens the edit sheet, which holds the
    same inspector."""
    page.locator(f'[data-node-id="{POOL_NODE}"] [aria-label="Edit parameters"]').tap(timeout=20000)


if __name__ == "__main__":
    sys.exit(main())
