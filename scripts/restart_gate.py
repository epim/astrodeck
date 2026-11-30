# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Gate a server restart that is MEANT to land mid-run (deploy 0.3.35).

rig_precheck.py refuses to restart under any running sequence, which is right
for an ordinary deploy. The 0.3.35 deploy restarts mid-run on purpose, to prove
the run auto-resumes, so this gate allows exactly one thing precheck refuses: a
running sequence whose session is armed for auto-resume. It still refuses what
a restart must never interrupt, and it waits for the next saved frame so the
restart lands at a frame boundary and loses the least exposure.

Exit 0: restart now. Exit 3: refused, with the reason printed. Mount state is
printed as booleans only (a parked or reset mount's alt/az is the latitude).

A read that times out is retried, with a pause, until the same deadline (#1297:
the server's event loop stalled for 27.9 s and the gate died with a traceback,
exit 1, instead of waiting). A deadline that passes with no answer REFUSES, exit
3: no answer is never read as "nothing is exposing". A refused or reset
connection (the server is down or restarting) is not a slow server: it is not
retried, it refuses at once with one line naming the path and the error's class
(never its text, which can carry a host), exit 3. Any other error still raises,
so a bug in the gate stays loud.

Run with the rig's venv, from C:\\Users\\James\\AstroDeck.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
BASE = "http://127.0.0.1:8800"
WAIT_FOR_FRAME_S = 420.0
#: Pause between polls, and between tries of a read that timed out.
POLL_PAUSE_S = 2.0


class NoAnswer(Exception):
    """A read kept timing out until the gate's deadline."""


class Unreachable(Exception):
    """The server refused or reset the connection: it is down or restarting."""

    def __init__(self, path: str, error_class: str) -> None:
        super().__init__(path, error_class)
        self.path = path
        self.error_class = error_class


def _cause(exc: Exception) -> BaseException:
    """What a ``URLError`` wraps; ``urlopen`` hides the real error in it."""
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, BaseException):
        return exc.reason
    return exc


def _is_timeout(exc: Exception) -> bool:
    return isinstance(_cause(exc), TimeoutError)


def _is_connection_failure(exc: Exception) -> bool:
    return isinstance(_cause(exc), ConnectionError)


def _cookie() -> str:
    cfg = json.load(open(os.path.join(ROOT, "config", "astrodeck.json"), encoding="utf-8"))
    req = urllib.request.Request(
        BASE + "/auth/token",
        data=json.dumps({"token": cfg["auth"]["admin_token"]}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    for name, value in urllib.request.urlopen(req, timeout=15).getheaders():
        if name.lower() == "set-cookie" and value.startswith("ad_session="):
            return value.split(";", 1)[0]
    raise RuntimeError("no session cookie")


def _get(cookie: str, path: str):
    req = urllib.request.Request(BASE + path, headers={"Cookie": cookie})
    return json.loads(urllib.request.urlopen(req, timeout=20).read())


def _refusals(status: dict, polar: dict) -> list[str]:
    mount = status.get("mount") or {}
    out = []
    if mount.get("slewing"):
        out.append("the mount is slewing")
    if polar.get("running") or polar.get("state") not in (None, "idle", "done", "stopped"):
        out.append(f"a polar alignment is {polar.get('state')}")
    for flag in ("looping", "bahtinov_active", "live_stack_active"):
        if status.get(flag):
            out.append(f"{flag} is on")
    return out


def _answered(read, what: str, clock, sleep, deadline: float):
    """``read()``, retried while it times out, until ``deadline``. Past it, no
    answer is a refusal (``NoAnswer``), never an empty answer. A refused or
    reset connection is a refusal at once (``Unreachable``): that server is not
    slow, it is not there. Any other error is the caller's."""
    while True:
        try:
            return read()
        except Exception as exc:
            if _is_connection_failure(exc):
                raise Unreachable(what, type(_cause(exc)).__name__) from None
            if not _is_timeout(exc):
                raise
            if clock() > deadline:
                raise NoAnswer(what) from exc
            sleep(POLL_PAUSE_S)


def main(*, fetch=None, clock=time.monotonic, sleep=time.sleep) -> int:
    """``fetch(path)`` answers a GET as parsed JSON; by default it is the rig's
    own session. ``clock`` and ``sleep`` are the gate's, replaceable for tests."""
    deadline = clock() + WAIT_FOR_FRAME_S
    try:
        return _gate(fetch, clock, sleep, deadline)
    except NoAnswer as gone:
        print(f"REFUSED: could not read {gone} from the server before the deadline")
        return 3
    except Unreachable as down:
        print(f"REFUSED: the server did not answer on {down.path} ({down.error_class})")
        return 3


def _gate(fetch, clock, sleep, deadline: float) -> int:
    if fetch is None:
        cookie = _answered(_cookie, "/auth/token", clock, sleep, deadline)
        fetch = lambda path: _get(cookie, path)

    def read(path: str):
        return _answered(lambda: fetch(path), path, clock, sleep, deadline)

    seq = read("/api/sequence/state")
    rows = read("/api/sessions")
    rows = rows if isinstance(rows, list) else rows.get("sessions", [])
    active = [r for r in rows if r.get("status") == "active"]
    armed = [r for r in active if r.get("auto_resume")]
    print(f"sequence: {seq.get('state')} | active sessions: {len(active)}, armed: {len(armed)}")
    for r in armed:
        print(f"   armed: {str(r.get('id'))[:8]} {r.get('name')}")
    if seq.get("state") in ("running", "holding", "paused") and not armed:
        print("REFUSED: a run is in flight but its session is not armed to resume - "
              "a restart would end it for good")
        return 3
    start_done = (seq.get("progress") or {}).get("frames_done")
    while True:
        status = read("/api/status")
        polar = read("/api/polar/state")
        seq = read("/api/sequence/state")
        bad = _refusals(status, polar)
        done = (seq.get("progress") or {}).get("frames_done")
        at_boundary = start_done is None or (done is not None and done != start_done)
        if not bad and (at_boundary or seq.get("state") not in ("running",)):
            m = status.get("mount") or {}
            print(f"GO: frames_done {start_done} -> {done}; mount slewing={bool(m.get('slewing'))} "
                  f"tracking={bool(m.get('tracking'))} parked={bool(m.get('parked'))}")
            return 0
        if clock() > deadline:
            if bad:
                print("REFUSED: " + "; ".join(bad))
                return 3
            print(f"GO (no frame boundary within {WAIT_FOR_FRAME_S:.0f} s): nothing unsafe in flight")
            return 0
        sleep(POLL_PAUSE_S)


if __name__ == "__main__":
    raise SystemExit(main())
