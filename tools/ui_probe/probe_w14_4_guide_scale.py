# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_w14_4_guide_scale.py -- the guide camera pixel size field and the "no
guide scale" notice, seen in a real Chromium at a desktop and a phone width
(#1284, WP 14.4).

jsdom proves the elements exist, not that an operator can see and press them.
This probe starts a private simulator server (server_ctl.py, a port that is not
8800, its own config and capture directories, a made-up site), saves a flow whose
graph carries a CONDITION node set to "Guide RMS above", and at 1440 x 900 and
390 x 844 (touch) asserts, on the rendered page, in BOTH the classic UI and
`#/next`:

  * with no guide scale set, the Optics editor shows the new "Guide camera pixel
    size" field (visible, a real size, inside the viewport once scrolled to), the
    flow editor's rule shows the notice under its threshold, and the Imaging
    standards "Reject above" row shows the reject notice;
  * typing a guide focal length and a pixel size into the editor and saving it
    stores both (the server's own /api/config says so and says the scale is
    known), and the same notices are then gone.

One screenshot per surface and width is written to the scratch directory. Each
width starts from an optics block with no guide scale, put back through the
server's own route.

Run with the SYSTEM python (Playwright), from anywhere:

    python tools/ui_probe/probe_w14_4_guide_scale.py --ui-dir <built ui dir> \\
        --scratch <dir> --venv-python <server venv python> --port 8873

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
FLOW_ID = "probe-guide-scale"
FLOW_NAME = "probe guide scale"
RULE_NODE = "r"
MIN_W_PX = 40
MIN_H_PX = 8
#: A made-up site, nobody's observatory.
SITE = {"name": "probe fixture", "latitude": 12.3456789, "longitude": -45.6789012,
        "elevation_m": 0.0}
GRAPH = {
    "nodes": [
        {"id": "c", "type": "capture", "x": 40, "y": 40,
         "params": {"filter": "L", "exposure": 60.0, "gain": 100, "bin": "1",
                    "count": 5, "goal": 0}},
        {"id": RULE_NODE, "type": "condition", "x": 320, "y": 40,
         "params": {"when": "Guide RMS above", "threshold": 1.8,
                    "window": "3 frames", "once": "Every time"}}],
    "edges": []}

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


def set_optics(base: str, **guide) -> dict:
    """Write the global optics block through the server's own route, keeping
    every other field, and return the config the server answers."""
    cfg = http("GET", f"{base}/api/config")
    optics = {**cfg["optics"], "guide_focal_length_mm": None,
              "guide_pixel_size_um": None, **guide}
    return http("PUT", f"{base}/api/optics", {"optics": optics, "version": cfg["version"]})


def sized(page, selector: str, label: str) -> None:
    """Visible, a real size, and inside the viewport once scrolled to."""
    loc = page.locator(selector).first
    loc.wait_for(state="visible", timeout=20000)
    loc.scroll_into_view_if_needed()
    b = loc.bounding_box() or {"width": 0, "height": 0, "x": -1, "y": -1}
    vp = page.viewport_size
    print(f"      {label}: x={b['x']:.0f} y={b['y']:.0f} w={b['width']:.0f} h={b['height']:.0f}"
          f" viewport={vp['width']}x{vp['height']}", flush=True)
    check(loc.is_visible() and b["width"] > MIN_W_PX and b["height"] > MIN_H_PX,
          f"{label} is visible with a real size ({b['width']:.0f} x {b['height']:.0f})")
    check(0 <= b["x"] and b["x"] + b["width"] <= vp["width"] + 0.5,
          f"{label} fits the viewport width")


def absent(page, selector: str, label: str) -> None:
    page.wait_for_timeout(400)
    check(page.locator(selector).count() == 0, f"{label} is gone")


def fill_and_save(page, fl_sel: str, px_sel: str, save_sel: str, width: int, tag: str) -> None:
    fl = page.locator(fl_sel).first
    px = page.locator(px_sel).first
    fl.scroll_into_view_if_needed()
    fl.fill("240")
    px.scroll_into_view_if_needed()
    px.fill("3.75")
    page.locator(save_sel).first.scroll_into_view_if_needed()
    page.locator(save_sel).first.click()
    page.wait_for_timeout(1200)


NOTICE_RULE = '[data-testid="guide-scale-notice"][data-kind="rule"]'
NOTICE_REJECT = '[data-testid="guide-scale-notice"][data-kind="reject"]'


def classic_flow(page, base: str, phone: bool) -> None:
    page.goto(f"{base}/#/classic/flows")
    card = page.locator(f'[data-flow-id="{FLOW_ID}"]')
    card.wait_for(timeout=20000)
    (card.tap if phone else card.click)(timeout=20000)
    node = page.locator(f'[data-node-id="{RULE_NODE}"]')
    node.wait_for(timeout=20000)
    if phone:
        node.locator('[aria-label="Edit parameters"]').tap(timeout=20000)
    else:
        node.click(position={"x": 40, "y": 14}, timeout=20000)


def next_flow(page, base: str, phone: bool) -> None:
    """Open the rule's parameters. At desktop the flow canvas draws the stage and
    a click on its head selects it; on a phone the flow is the `flowStages` sheet
    (a list of stages) and a tap on the CONDITION row opens the `flowNode` sheet."""
    if phone:
        page.goto(f"{base}/#/session/flows/flowStages?open={FLOW_ID}")
        row = page.locator('[data-testid="flow-stage-row"]').filter(has_text="CONDITION")
        row.first.wait_for(timeout=20000)
        row.first.locator("button, [role=button]").first.tap(timeout=20000)
        return
    page.goto(f"{base}/#/session/flows?open={FLOW_ID}")
    node = page.locator(f'[data-node-id="{RULE_NODE}"]')
    node.wait_for(timeout=20000)
    node.locator(".nx-flow-node-head").first.click(timeout=20000)


WHEN_FIELD = '[data-testid="flow-field-when"]'
#: The least air between two neighbouring labels, measured on the page.
DIAL_GAP_MIN_PX = 8
#: The strip's snap is 160 ms (`--nx-snap`); wait for it before measuring.
DIAL_SETTLE_MS = 400
#: (name, keys, the label the keys must leave selected). The longest predicate is
#: the worst case: the selected font is larger.
DIAL_STEPS = [
    ("first", ["Home"], "HFR above (x focus)"),
    ("longest", ["ArrowRight"] * 10, "Sensor temp off setpoint"),
    ("guide-rms", ["Home"] + ["ArrowRight"] * 3, "Guide RMS above"),
]
RESTORED_WHEN = "Guide RMS above"
DIAL_MEASURE_JS = """(sel) => {
  const row = document.querySelector(sel);
  const box = (el) => { const r = el.getBoundingClientRect(); return {left: r.left, right: r.right}; };
  const stops = Array.from(row.querySelectorAll('.nx-dial-stop'));
  return {
    track: box(row.querySelector('.nx-dial-track')),
    labels: stops.map((s) => ({
      text: s.querySelector('.nx-dial-stop-label').textContent,
      selected: s.dataset.selected === 'true',
      ...box(s.querySelector('.nx-dial-stop-label'))})),
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth};
}"""


def dial_stops_clear(page, tag: str, scratch: Path, base: str) -> None:
    """The 'When' dial of the open CONDITION node, after each of three keyboard
    selections: no two neighbouring labels' boxes intersect, the selected label
    lies inside the track, the track fits the viewport and the page does not
    scroll sideways (#1400). Every key press commits and the flow autosaves, so
    the last selection puts "Guide RMS above" back and the probe waits for the
    server to say so: the next width starts from it."""
    row = page.locator(WHEN_FIELD).first
    row.wait_for(state="visible", timeout=20000)
    row.scroll_into_view_if_needed()
    slider = row.locator('[role="slider"]').first
    vp = page.viewport_size
    for name, keys, want in DIAL_STEPS:
        for key in keys:
            slider.focus()
            page.keyboard.press(key)
        page.wait_for_timeout(DIAL_SETTLE_MS)
        m = page.evaluate(DIAL_MEASURE_JS, WHEN_FIELD)
        labels = m["labels"]
        picked = [lb for lb in labels if lb["selected"]]
        label = f"[{tag}] When dial after {name}"
        check(len(picked) == 1 and picked[0]["text"] == want,
              f"{label}: the selected predicate is {want!r} "
              f"(got {[lb['text'] for lb in picked]})")
        offenders = []
        gaps = []
        for a, b in zip(labels, labels[1:]):
            gap = b["left"] - a["right"]
            gaps.append(gap)
            if gap < DIAL_GAP_MIN_PX:
                offenders.append(f'"{a["text"]}" overlaps "{b["text"]}" by {-gap:.0f} px')
        print(f"      {label}: {len(labels)} labels, smallest gap {min(gaps):.1f} px", flush=True)
        check(len(labels) == 15 and not offenders,
              f"{label}: neighbouring labels clear each other by {DIAL_GAP_MIN_PX} px "
              f"({offenders[:3]})")
        if picked:
            sel, track = picked[0], m["track"]
            check(sel["left"] >= track["left"] - 0.5 and sel["right"] <= track["right"] + 0.5,
                  f"{label}: the selected label is inside the track "
                  f"({sel['left']:.0f}..{sel['right']:.0f} in {track['left']:.0f}..{track['right']:.0f})")
        check(m["track"]["left"] >= 0 and m["track"]["right"] <= vp["width"] + 0.5,
              f"{label}: the track fits the viewport width")
        check(m["scrollWidth"] <= m["innerWidth"],
              f"{label}: the page does not scroll sideways "
              f"({m['scrollWidth']} <= {m['innerWidth']})")
        page.screenshot(path=str(scratch / f"next-when-dial-{name}-{tag}.png"))
    stored = None
    for _ in range(40):
        rec = http("GET", f"{base}/api/flows/{FLOW_ID}")
        stored = next(n for n in rec["graph"]["nodes"] if n["id"] == RULE_NODE)["params"]["when"]
        if stored == RESTORED_WHEN:
            break
        page.wait_for_timeout(250)
    check(stored == RESTORED_WHEN,
          f"[{tag}] the server's flow holds {RESTORED_WHEN!r} again after the dial steps "
          f"(holds {stored!r})")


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

    # ----------------------------------------------------- no guide scale set
    cfg = set_optics(base)
    check(cfg["guide_scale"] == {"known": False, "applies": True,
                                 "missing": ["guide_focal_length_mm", "guide_pixel_size_um"]},
          f"[{tag}] the server says no guide scale is set: {cfg['guide_scale']}")

    # classic Optics panel
    page.goto(f"{base}/#/classic/settings?panel=optics")
    sized(page, '[data-testid="optics-guide-px"]', f"[{tag}] classic Optics: the pixel size field")
    page.screenshot(path=str(scratch / f"classic-optics-{tag}.png"))
    # classic flow rule
    classic_flow(page, base, phone)
    sized(page, NOTICE_RULE, f"[{tag}] classic flow editor: the rule's notice")
    text = page.locator(NOTICE_RULE).first.inner_text().strip()
    check(text.startswith("No guide scale is set.") and "this rule never fires" in text,
          f"[{tag}] classic rule notice words: {text!r}")
    page.screenshot(path=str(scratch / f"classic-flow-{tag}.png"))
    # classic standards
    page.goto(f"{base}/#/classic/settings")
    page.locator('[aria-label="Settings section"]').get_by_text("Safety", exact=True).click(timeout=20000)
    sized(page, NOTICE_REJECT, f"[{tag}] classic Standards: the reject notice")
    rtext = page.locator(NOTICE_REJECT).first.inner_text().strip()
    check("runaway over 50 px" in rtext and "recorded as not judged in arcsec" in rtext,
          f"[{tag}] classic reject notice words: {rtext!r}")
    page.screenshot(path=str(scratch / f"classic-standards-{tag}.png"))

    # next Optics sheet, flow editor, standards
    page.goto(f"{base}/#/settings/general/optics")
    sized(page, '[data-testid="optics-guide-px"]', f"[{tag}] #/next Optics: the pixel size field")
    page.screenshot(path=str(scratch / f"next-optics-{tag}.png"))
    next_flow(page, base, phone)
    sized(page, NOTICE_RULE, f"[{tag}] #/next flow editor: the rule's notice")
    dial_stops_clear(page, tag, scratch, base)
    page.screenshot(path=str(scratch / f"next-flow-{tag}.png"))
    page.goto(f"{base}/#/settings/general/standards")
    sized(page, NOTICE_REJECT, f"[{tag}] #/next Standards: the reject notice")
    page.screenshot(path=str(scratch / f"next-standards-{tag}.png"))

    # ------------------------------------------- set the pair in the #/next sheet
    page.goto(f"{base}/#/settings/general/optics")
    page.locator('[data-testid="optics-guide-fl"]').wait_for(timeout=20000)
    fill_and_save(page, '[data-testid="optics-guide-fl"]', '[data-testid="optics-guide-px"]',
                  '[data-testid="optics-save"]', width, tag)
    cfg = http("GET", f"{base}/api/config")
    check(cfg["optics"]["guide_focal_length_mm"] == 240.0
          and cfg["optics"]["guide_pixel_size_um"] == 3.75,
          f"[{tag}] the #/next sheet stored both numbers: "
          f"{cfg['optics']['guide_focal_length_mm']}, {cfg['optics']['guide_pixel_size_um']}")
    check(cfg["guide_scale"]["known"] is True and cfg["guide_scale"]["missing"] == [],
          f"[{tag}] the server now says the guide scale is known")
    page.reload()
    page.wait_for_timeout(600)
    next_flow(page, base, phone)
    page.wait_for_timeout(800)
    absent(page, NOTICE_RULE, f"[{tag}] #/next rule notice with the pair set")
    page.goto(f"{base}/#/settings/general/standards")
    page.wait_for_timeout(600)
    absent(page, NOTICE_REJECT, f"[{tag}] #/next reject notice with the pair set")

    # ------------------------------------------------ and again in the classic panel
    set_optics(base)
    page.goto(f"{base}/#/classic/settings?panel=optics")
    page.locator('[data-testid="optics-guide-px"]').wait_for(timeout=20000)
    page.reload()
    page.locator('[data-testid="optics-guide-px"]').wait_for(timeout=20000)
    fill_and_save(page, 'input[placeholder="not set"] >> nth=0', '[data-testid="optics-guide-px"]',
                  'button:has-text("Save optics")', width, tag)
    cfg = http("GET", f"{base}/api/config")
    check(cfg["optics"]["guide_pixel_size_um"] == 3.75 and cfg["guide_scale"]["known"] is True,
          f"[{tag}] the classic panel stored the pixel size and the scale is known")
    page.screenshot(path=str(scratch / f"classic-optics-saved-{tag}.png"))
    classic_flow(page, base, phone)
    page.locator(f'[data-node-id="{RULE_NODE}"]').wait_for(timeout=20000)
    absent(page, NOTICE_RULE, f"[{tag}] classic rule notice with the pair set")
    check(not errors, f"[{tag}] no page errors: {errors[:2]}")
    ctx.close()
    browser.close()


def main() -> int:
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
        http("POST", f"{base}/api/flows",
             {"flow": {"id": FLOW_ID, "name": FLOW_NAME, "folder": "My flows", "graph": GRAPH}})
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
