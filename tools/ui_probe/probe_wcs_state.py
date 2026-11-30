# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_wcs_state.py -- the plate-solve stamp toggle says what the run uses, in
a real Chromium, in both Settings surfaces (#1311, WP 13.5).

Drives a private simulator server (server_ctl.py start --port <not 8800>). For
each surface (classic #/settings, next #/settings/general/wcs) and each width
(1440 x 900, 390 x 844) it:

  1. reads the state sentence under the toggle (data-testid wcs-follows-solver),
     checks it is visible and sized, and that it begins with --expect;
  2. checks the toggle is visible, at least 20 px each way and pressable
     (a real click moves the sentence to the "set by you" form, in the
     opposite on/off state);
  3. checks the follow-again control appears once the option is by hand and
     that pressing it returns to the followed sentence;
  4. saves a screenshot per state.

--expect names the state the server starts in: "On because" (a solver is
installed: start the server with ASTAP_PATH naming an existing file) or
"Off because" (no solver). Prints one line per check and exits 1 on any
failure. Refuses the rig's port, like the rest of this harness.

    python probe_wcs_state.py --base http://127.0.0.1:5871 \
        --expect "Off because" --shots <dir> --tag nosolver
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

RIG_PORT = 8800
MIN_PX = 20
SURFACES = {"classic": "", "next": "#/settings/general/wcs"}
WIDTHS = {"1440": (1440, 900), "390": (390, 844)}

failures: list[str] = []


def check(ok: bool, what: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {what}", flush=True)
    if not ok:
        failures.append(what)


def box(page, testid: str) -> dict | None:
    return page.evaluate(
        """(t) => {
            const el = document.querySelector(`[data-testid="${t}"]`);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return {w: r.width, h: r.height, x: r.x, y: r.y,
                    vw: window.innerWidth,
                    shown: s.visibility !== "hidden" && s.display !== "none"};
        }""", testid)


def sentence(page) -> str:
    loc = page.locator('[data-testid="wcs-follows-solver"]').first
    loc.wait_for(timeout=20000)
    return loc.inner_text().strip()


def toggle(page):
    # Classic: the panel's own switch, by name; next: data-testid.
    nxt = page.locator('[data-testid="wcs-enabled"]')
    if nxt.count():
        return nxt.first
    return page.get_by_role("switch", name="Record where each photo points").first


def open_classic_settings(page) -> None:
    """The classic root's Settings screen, the way a person gets there: the
    Settings tab when it is shown, else More and then Settings."""
    page.wait_for_load_state("networkidle")
    for step in (("More",), ()):
        for name in step:
            more = page.get_by_text(name, exact=True).locator("visible=true")
            if more.count():
                more.first.click()
        tab = page.get_by_text("Settings", exact=True).locator("visible=true")
        if tab.count():
            tab.first.click()
            return
    raise RuntimeError("no way to Settings on the classic root")


def run(pw, args, surface: str, width: str) -> None:
    w, h = WIDTHS[width]
    tag = f"{surface}-{width}-{args.tag}"
    browser = pw.chromium.launch()
    ctx = browser.new_context(viewport={"width": w, "height": h})
    page = ctx.new_page()
    page.goto(f"{args.base}/{SURFACES[surface]}")
    if surface == "classic":
        open_classic_settings(page)
    first = sentence(page)
    check(first.startswith(args.expect), f"{tag}: starts followed, says: {first!r}")
    b = box(page, "wcs-follows-solver")
    check(bool(b and b["shown"] and b["w"] > 100 and b["h"] > 10
               and b["x"] >= 0 and b["x"] + b["w"] <= b["vw"] + 1),
          f"{tag}: sentence visible, sized and inside the viewport: {b}")
    t = toggle(page)
    t.scroll_into_view_if_needed()
    tb = t.bounding_box()
    check(bool(tb and t.is_visible() and tb["width"] >= MIN_PX and tb["height"] >= MIN_PX),
          f"{tag}: toggle visible and sized at least {MIN_PX}px: {tb}")
    if surface == "classic" and width == "390":
        hit = t.evaluate("el => el.parentElement.getBoundingClientRect().height")
        check(hit >= 44, f"{tag}: toggle's touch box is at least 44px tall: {hit}")
    page.screenshot(path=str(Path(args.shots) / f"{tag}-followed.png"), full_page=True)
    t.click()
    page.wait_for_function(
        "() => /set by you/.test(document.querySelector('[data-testid=\"wcs-follows-solver\"]')?.innerText || '')",
        timeout=15000)
    hand = sentence(page)
    flipped = "Off, set by you" if args.expect.startswith("On") else "On, set by you"
    check(hand.startswith(flipped), f"{tag}: after the press says: {hand!r}")
    again = page.locator('[data-testid="wcs-follow-again"]')
    check(again.count() == 1 and again.first.is_visible(),
          f"{tag}: the way back is offered once set by hand")
    # The next UI's knob slides for 200 ms while its track changes at once: a
    # picture taken sooner shows the knob on the side it is leaving.
    page.wait_for_timeout(350)
    page.screenshot(path=str(Path(args.shots) / f"{tag}-byhand.png"), full_page=True)
    again.first.click()
    page.wait_for_function(
        "() => /because/.test(document.querySelector('[data-testid=\"wcs-follows-solver\"]')?.innerText || '')",
        timeout=15000)
    back = sentence(page)
    check(back.startswith(args.expect), f"{tag}: following again says: {back!r}")
    browser.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--expect", required=True, choices=["On because", "Off because"])
    ap.add_argument("--shots", required=True)
    ap.add_argument("--tag", required=True)
    args = ap.parse_args()
    if urlparse(args.base).port == RIG_PORT:
        print(f"refusing port {RIG_PORT}: that is the rig's server", file=sys.stderr)
        return 2
    Path(args.shots).mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        for surface in SURFACES:
            for width in WIDTHS:
                run(pw, args, surface, width)
    print("FAILURES: " + str(len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
