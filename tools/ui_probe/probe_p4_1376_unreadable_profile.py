# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_p4_1376_unreadable_profile.py -- a profile file the server cannot read,
seen in a real Chromium at a desktop and a phone width (#1376, package 17.6).

jsdom proves the line exists, not that a reason of a hundred characters wraps
inside a 390 px phone instead of running off it. This probe starts a private
simulator server (server_ctl.py, a port that is not 8800, its own config and
capture directories, a made-up site), writes two damaged profile files into the
probe's own profiles directory (one with an out-of-range optics value, one whose
name is a long unbroken string), asks the real `GET /api/profiles` for them, and
at 1440 x 900 and 390 x 844 (touch) opens, in `#/next` and in the classic UI:

  * `#/rig/devices/profiles` (the sheet that mounts `ProfilesEditor`);
  * `#/classic/settings`, Profiles section (which mounts `ProfileList`);

and asserts on every `[data-testid="profile-unreadable"]` line: visible, a real
size, its right edge inside the viewport, the page not scrolling sideways, the
text naming the field (`optics.focal_length_mm`) and never the value written in
the file, no control inside it, and the screen not saying "No profiles yet" while
these files are all there is.

One screenshot per screen and width is written to the scratch directory.

Run with the SYSTEM python (Playwright), from anywhere:

    python tools/ui_probe/probe_p4_1376_unreadable_profile.py --ui-dir <built ui dir> \\
        --scratch <dir> --venv-python <server venv python> --port 8906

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
MIN_W_PX = 40
MIN_H_PX = 8
#: A made-up site, nobody's observatory.
SITE = {"name": "probe fixture", "latitude": 12.3456789, "longitude": -45.6789012,
        "elevation_m": 0.0}
#: The value written into both files. It must never reach the page.
BAD_VALUE = "77777.7"
BAD_VALUE_DIGITS = "77777"
LONG_NAME = "Unbroken" + "x" * 100
#: id -> the name the file holds (the first one has a readable name too).
FILES = {"probe-bad": "Old reducer rig", "probe-long": LONG_NAME}
LINE = '[data-testid="profile-unreadable"]'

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


def write_damaged_files(cfg: Path) -> None:
    """Two profile files that fail one optional rule, written where the server
    reads its library (config.py PROFILES_DIR). The server lists the directory on
    every request, so writing after it started is the same as before."""
    profiles = cfg / "profiles"
    profiles.mkdir(parents=True, exist_ok=True)
    for pid, name in FILES.items():
        dump = {"id": pid, "name": name, "optics": {"focal_length_mm": float(BAD_VALUE)}}
        (profiles / f"{pid}.json").write_text(json.dumps(dump), encoding="utf-8")


def unreadable_line_sized(page, label: str, expect_count: int) -> None:
    """Every unreadable line is visible, a real size, inside the viewport, and the
    page does not scroll sideways because of it."""
    page.locator(LINE).first.wait_for(state="visible", timeout=20000)
    lines = page.locator(LINE)
    check(lines.count() == expect_count,
          f"{label}: {expect_count} unreadable lines on the screen (saw {lines.count()})")
    vp = page.viewport_size
    for i in range(lines.count()):
        loc = lines.nth(i)
        loc.scroll_into_view_if_needed()
        b = loc.bounding_box() or {"width": 0, "height": 0, "x": -1, "y": -1}
        text = loc.inner_text()
        print(f"      {label} line {i}: x={b['x']:.0f} y={b['y']:.0f} w={b['width']:.0f} "
              f"h={b['height']:.0f} viewport={vp['width']}x{vp['height']}", flush=True)
        check(loc.is_visible() and b["width"] > MIN_W_PX and b["height"] > MIN_H_PX,
              f"{label} line {i} is visible with a real size ({b['width']:.0f} x {b['height']:.0f})")
        check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5,
              f"{label} line {i} fits the viewport width (right edge {b['x'] + b['width']:.0f})")
        check("optics.focal_length_mm" in text,
              f"{label} line {i} names the field: {text[:90]!r}")
        check(BAD_VALUE_DIGITS not in text,
              f"{label} line {i} does not carry the value written in the file")
        check(loc.locator("button, a, input").count() == 0,
              f"{label} line {i} holds no control")
    scroll_w = page.evaluate("document.documentElement.scrollWidth")
    check(scroll_w <= vp["width"],
          f"{label}: the page does not scroll sideways (scrollWidth {scroll_w}, viewport {vp['width']})")
    check("No profiles yet" not in page.inner_text("body"),
          f"{label}: the screen does not say there are no profiles")


def open_next(page, base: str) -> None:
    page.goto(f"{base}/#/rig/devices/profiles")
    page.locator('[data-testid="sheet-profiles"]').wait_for(timeout=20000)


def open_classic(page, base: str) -> None:
    page.goto(f"{base}/#/classic/settings")
    page.locator('[aria-label="Settings section"]').get_by_text("Profiles", exact=True).click(timeout=20000)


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

    open_next(page, base)
    unreadable_line_sized(page, f"[{tag}] #/next Profiles sheet", len(FILES))
    page.screenshot(path=str(scratch / f"next-profiles-{tag}.png"))

    open_classic(page, base)
    unreadable_line_sized(page, f"[{tag}] classic Settings, Profiles", len(FILES))
    page.screenshot(path=str(scratch / f"classic-profiles-{tag}.png"))

    check(not errors, f"[{tag}] no page errors: {errors[:2]}")
    ctx.close()
    browser.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8906)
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
        write_damaged_files(cfg)
        rows = http("GET", f"{base}/api/profiles")
        by_id = {r["id"]: r for r in rows}
        check(all(pid in by_id for pid in FILES),
              f"the real GET /api/profiles lists both damaged files: {sorted(by_id)}")
        check(all(set(by_id[pid]) == {"id", "name", "unreadable"} for pid in FILES),
              "each damaged file is a row of exactly id, name and unreadable")
        check(all(r.get("unreadable") for r in rows),
              "the damaged files are the only profiles, so the empty state would be false")
        check(BAD_VALUE_DIGITS not in json.dumps(rows),
              "the server's own answer does not carry the value written in the file")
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
