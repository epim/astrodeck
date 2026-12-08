# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_1319_polar_controls.py -- the classic Align screen's one set of solve
frame controls, seen in a real Chromium at a desktop and a phone width (#1319).

jsdom proves the elements exist, not that an operator can see and press them.
This probe starts a private simulator server (server_ctl.py, a port that is not
8800, its own config and capture directories, a made-up site) and, at 1440 x 900
and 390 x 844 (touch), asserts on the rendered page:

  * classic Align (`#/classic/polar`): the speed dial over the reticle is there
    and not locked, its disc is visible and pressable, the strip's second set of
    controls (the "solve frame settings" group, a listbox picker, the custom
    exposure box) is absent, the disc opens onto exposure, gain, binning and
    offset chips that are each visible and pressable, and the disc overlaps
    neither the Start Alignment button nor the "Total error" panel title;
  * `#/next` Polar sheet (`#/rig/devices/mount/polar`): the sheet has no dial, so
    the solve-frame pickers stay, and the EXP picker opens a listbox that sits
    inside the viewport width.

A live strip (a running alignment) needs a position gate and is not asserted
here; polarQuickBarDom.test.tsx covers it. One screenshot per surface and width
is written to the scratch directory.

Run with the SYSTEM python (Playwright), from anywhere:

    python tools/ui_probe/probe_1319_polar_controls.py --ui-dir <built ui dir> \\
        --scratch <dir> --venv-python <server venv python> --port 8925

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
MIN_PRESS_PX = 44
#: A made-up site, nobody's observatory.
SITE = {"name": "probe fixture", "latitude": 12.3456789, "longitude": -45.6789012,
        "elevation_m": 0.0}
GROUP = '[role="group"][aria-label="solve frame settings"]'
LISTBOX_BUTTON = 'button[aria-haspopup="listbox"]'
CUSTOM_EXPOSURE = 'input[aria-label="Custom exposure in seconds"]'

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


def rect(page, selector: str) -> dict:
    b = page.locator(selector).first.bounding_box()
    return b or {"width": 0, "height": 0, "x": -1, "y": -1}


def sized(page, selector: str, label: str, min_px: int = MIN_PRESS_PX) -> dict:
    """Visible, pressable (at least min_px each way) and inside the viewport."""
    loc = page.locator(selector).first
    loc.wait_for(state="visible", timeout=20000)
    b = rect(page, selector)
    vp = page.viewport_size
    print(f"      {label}: x={b['x']:.0f} y={b['y']:.0f} w={b['width']:.0f} "
          f"h={b['height']:.0f} viewport={vp['width']}x{vp['height']}", flush=True)
    check(loc.is_visible() and b["width"] >= min_px and b["height"] >= min_px,
          f"{label} is visible and at least {min_px}px each way "
          f"({b['width']:.0f} x {b['height']:.0f})")
    check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5
          and 0 <= b["y"] and b["y"] + b["height"] <= vp["height"] + 0.5,
          f"{label} sits inside the viewport")
    return b


def overlaps(a: dict, b: dict) -> bool:
    return not (a["x"] + a["width"] <= b["x"] or b["x"] + b["width"] <= a["x"]
                or a["y"] + a["height"] <= b["y"] or b["y"] + b["height"] <= a["y"])


def press(page, selector: str, phone: bool) -> None:
    loc = page.locator(selector).first
    (loc.tap if phone else loc.click)(timeout=20000)


def classic_align(page, base: str, scratch: Path, tag: str, phone: bool) -> None:
    page.goto(f"{base}/#/classic/polar")
    page.locator("[data-camera-dial]").first.wait_for(timeout=20000)
    page.get_by_text("Total error", exact=True).first.wait_for(timeout=20000)
    page.wait_for_timeout(600)
    label = f"[{tag}] classic Align"

    check(page.locator("[data-dial-locked]").count() == 0,
          f"{label}: the dial is not locked (the stage is tall enough to open it)")
    disc = sized(page, "[data-dial-disc]", f"{label}: the dial's disc")
    check(page.locator(GROUP).count() == 0, f"{label}: no 'solve frame settings' group")
    check(page.locator(LISTBOX_BUTTON).count() == 0, f"{label}: no listbox picker on the page")
    check(page.locator(CUSTOM_EXPOSURE).count() == 0, f"{label}: no custom exposure box")

    total = page.get_by_text("Total error", exact=True).first.bounding_box()
    check(total is not None and not overlaps(disc, total),
          f"{label}: the disc does not overlap the 'Total error' title")
    start = page.get_by_role("button", name="Start Alignment")
    if start.count():
        check(not overlaps(disc, start.first.bounding_box()),
              f"{label}: the disc does not overlap the Start Alignment button")
    else:
        print(f"      {label}: no Start Alignment button (position gate); skipped", flush=True)
    page.screenshot(path=str(scratch / f"classic-align-closed-{tag}.png"))

    press(page, "[data-dial-disc]", phone)
    # The chips bloom out of the disc over about 300 ms; measure them settled.
    page.wait_for_timeout(900)
    for key in ("exposure", "gain", "binning", "offset"):
        sized(page, f'[data-dial-item="{key}"]', f"{label}: the {key} chip")
    page.screenshot(path=str(scratch / f"classic-align-open-{tag}.png"))
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    check(page.locator('[data-dial-item="exposure"]').count() == 0,
          f"{label}: Escape closes the dial")


def next_polar(page, base: str, scratch: Path, tag: str, phone: bool) -> None:
    page.goto(f"{base}/#/rig/devices/mount/polar")
    page.locator('[data-testid="rig-polar"]').wait_for(timeout=20000)
    page.wait_for_timeout(600)
    label = f"[{tag}] #/next Polar sheet"
    check(page.locator("[data-camera-dial]").count() == 0,
          f"{label}: no speed dial (the pickers are the only solve-frame control)")
    check(page.locator(GROUP).count() == 1, f"{label}: the solve-frame group is kept")
    exp = 'button[aria-haspopup="listbox"][aria-label^="EXP"]'
    sized(page, exp, f"{label}: the EXP picker", min_px=32)
    page.screenshot(path=str(scratch / f"next-polar-closed-{tag}.png"))
    press(page, exp, phone)
    page.locator('[role="listbox"]').first.wait_for(state="visible", timeout=20000)
    page.wait_for_timeout(300)
    lb = rect(page, '[role="listbox"]')
    vp = page.viewport_size
    print(f"      {label}: listbox x={lb['x']:.0f} w={lb['width']:.0f} viewport w={vp['width']}",
          flush=True)
    check(lb["width"] > 0 and lb["x"] >= 0 and lb["x"] + lb["width"] <= vp["width"] + 0.5,
          f"{label}: the EXP listbox sits inside the viewport width")
    page.screenshot(path=str(scratch / f"next-polar-open-{tag}.png"))
    page.keyboard.press("Escape")


def run_width(pw, base: str, scratch: Path, width: int, height: int, phone: bool) -> None:
    ctx_args = dict(viewport={"width": width, "height": height})
    if phone:
        ctx_args.update(is_mobile=True, has_touch=True)
    browser = pw.chromium.launch()
    ctx = browser.new_context(**ctx_args)
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    tag = f"{width}"
    classic_align(page, base, scratch, tag, phone)
    next_polar(page, base, scratch, tag, phone)
    check(not errors, f"[{tag}] no page errors: {errors[:2]}")
    ctx.close()
    browser.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8925)
    ap.add_argument("--ui-dir", required=True)
    ap.add_argument("--scratch", required=True)
    ap.add_argument("--venv-python", default=None)
    args = ap.parse_args()
    if args.port == RIG_PORT:
        print(f"refusing port {RIG_PORT}: that is the rig's server", file=sys.stderr)
        return 2
    scratch = Path(args.scratch).resolve()
    scratch.mkdir(parents=True, exist_ok=True)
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
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            run_width(pw, base, scratch, 390, 844, phone=True)
            run_width(pw, base, scratch, 1440, 900, phone=False)
    finally:
        stopped = ctl("stop", "--config-dir", str(cfg))
        print(stopped.stdout.strip()[-200:], flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
