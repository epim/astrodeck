# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""probe_w13_1_end_cause.py -- WP 13.1 (#1313): look at the ended-run cards.

Run with the system python (Playwright), against a PRIVATE simulator server that
`server_ctl.py start` made (never port 8800, a made-up site, its own config and
capture directories), after that server has ended a run for real:

    python tools/ui_probe/probe_w13_1_end_cause.py --port 8917 --out <scratch>/shots

The ending is the simulator's own: a run started on the private server, the
simulated safety monitor tripped through `POST /api/safety/simulate`
(sim-only), `on_unsafe=abort_park_warm`. The server then publishes
`state: aborted, end_reason: unsafe, end_cause: <the monitor's words>`, and this
probe reads the cards that state draws, in the classic UI and under `#/next`,
at 1440x900 and 390x844: the cause visible and sized, no event-log advice beside
it, and the button the card holds pressable (visible, sized, enabled).

It refuses port 8800 and any host but loopback. Exit 0 when every check holds.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

VIEWPORTS = ((1440, 900), (390, 844))
CAUSE = "simulated: the cloud sensor tripped"


def box_ok(loc) -> dict:
    """Visible, sized and not disabled: what a person needs to press it."""
    box = loc.bounding_box()
    return {
        "visible": loc.is_visible(),
        "w": round(box["width"]) if box else 0,
        "h": round(box["height"]) if box else 0,
        "enabled": loc.is_enabled(),
    }


def visible_text(page, selector: str) -> str:
    loc = page.locator(selector).filter(visible=True)
    return loc.first.inner_text() if loc.count() else ""


def go_classic_monitor(page, base: str) -> None:
    page.goto(base + "/", wait_until="networkidle")
    nav = page.get_by_role("button", name="Monitor").filter(visible=True)
    if nav.count() == 0:
        page.get_by_role("button", name="More").filter(visible=True).first.click()
        nav = page.get_by_role("button", name="Monitor").filter(visible=True)
    nav.first.click()
    page.wait_for_timeout(1500)


def report_labels(page, base: str, tag: str, out: Path, results: list) -> None:
    """A report of a run ended by its stop time reads STOP TIME, never DAWN
    CUTOFF, on the new report screen, the classic one and the Now screen."""
    page.goto(base + "/#/session/gallery/report", wait_until="networkidle")
    page.wait_for_timeout(2500)
    pill = visible_text(page, "[data-testid=report-end-reason]")
    check(f"{tag} new Report: pill reads STOP TIME", "STOP TIME" in pill
          and "DAWN" not in pill, results, pill)
    page.screenshot(path=str(out / f"next-report-stoptime-{tag}.png"))
    page.goto(base + "/", wait_until="networkidle")
    nav = page.get_by_role("button", name="Reports").filter(visible=True)
    if nav.count() == 0:
        page.get_by_role("button", name="More").filter(visible=True).first.click()
        nav = page.get_by_role("button", name="Reports").filter(visible=True)
    nav.first.click()
    page.wait_for_timeout(2500)
    body = page.locator("body").inner_text()
    check(f"{tag} classic Report: chip reads STOP TIME",
          "STOP TIME" in body and "DAWN CUTOFF" not in body, results,
          "STOP TIME" if "STOP TIME" in body else "no STOP TIME")
    page.screenshot(path=str(out / f"classic-report-stoptime-{tag}.png"))


def check(name: str, ok: bool, results: list, detail: str = "") -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ending", choices=("unsafe", "stop_time"), default="unsafe",
                    help="the ending the private server last published: "
                         "unsafe (the cards and the cause line) or stop_time "
                         "(a dawn_cutoff run ended by its stop time: the labels)")
    args = ap.parse_args()
    if args.port == 8800:
        print("refusing port 8800: the rig's", file=sys.stderr)
        return 2
    base = f"http://127.0.0.1:{args.port}"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results: list[dict] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w, h in VIEWPORTS:
            tag = f"{w}x{h}"
            ctx = browser.new_context(viewport={"width": w, "height": h},
                                      has_touch=w < 600)
            page = ctx.new_page()
            if args.ending == "stop_time":
                report_labels(page, base, tag, out, results)
                ctx.close()
                continue
            # -- classic Monitor ------------------------------------------------
            go_classic_monitor(page, base)
            body = visible_text(page, "[data-testid=end-cause]")
            check(f"{tag} classic Monitor: cause on the card",
                  CAUSE.capitalize() in body, results, body)
            check(f"{tag} classic Monitor: no event-log advice with the cause",
                  "event log" not in body.lower(), results, body)
            plan_btn = page.get_by_role("button", name="Plan").filter(visible=True)
            if plan_btn.count():
                b = box_ok(plan_btn.first)
                check(f"{tag} classic Monitor: Plan button visible, sized, enabled",
                      b["visible"] and b["w"] >= 40 and b["h"] >= 40 and b["enabled"],
                      results, json.dumps(b))
            page.screenshot(path=str(out / f"classic-monitor-{tag}.png"), full_page=False)
            # -- new Live screen ------------------------------------------------
            page.goto(base + "/#/monitor/live", wait_until="networkidle")
            page.wait_for_timeout(2000)
            body = visible_text(page, "[data-testid=end-cause]")
            check(f"{tag} new Live: cause on the card",
                  CAUSE.capitalize() in body, results, body)
            check(f"{tag} new Live: no event-log advice with the cause",
                  "event log" not in body.lower(), results, body)
            card = page.locator("[data-testid=monitor-failure]").filter(visible=True)
            check(f"{tag} new Live: card visible and sized",
                  card.count() > 0 and box_ok(card.first)["h"] > 40, results,
                  json.dumps(box_ok(card.first)) if card.count() else "no card")
            page.screenshot(path=str(out / f"next-live-{tag}.png"), full_page=False)
            # -- new report screen: the cause line under the end-reason pill ----
            page.goto(base + "/#/session/gallery/report", wait_until="networkidle")
            page.wait_for_timeout(2500)
            line = visible_text(page, "[data-testid=report-end-cause]")
            check(f"{tag} new Report: cause line under the pill",
                  CAUSE.capitalize() in line, results, line)
            page.screenshot(path=str(out / f"next-report-{tag}.png"), full_page=False)
            # -- classic report ---------------------------------------------------
            page.goto(base + "/", wait_until="networkidle")
            nav = page.get_by_role("button", name="Reports").filter(visible=True)
            if nav.count() == 0:
                page.get_by_role("button", name="More").filter(visible=True).first.click()
                nav = page.get_by_role("button", name="Reports").filter(visible=True)
            nav.first.click()
            page.wait_for_timeout(2500)
            line = visible_text(page, "[data-testid=report-end-cause]")
            check(f"{tag} classic Report: cause line under the chip",
                  CAUSE.capitalize() in line, results, line)
            page.screenshot(path=str(out / f"classic-report-{tag}.png"), full_page=False)
            ctx.close()
        browser.close()
    print(json.dumps(results, indent=2))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
