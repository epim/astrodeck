# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A stall of the event loop over the threshold names its holder (#1297, part 1).

On 2026-11-10 the loop stopped for 27.9 s and the log said only that it had
("loop stall 27.9 s"): nothing named the call that held it. The watchdog now
runs on its OWN thread, asks the loop to answer a ping, and when the answer is
more than ``LOOP_STALL_DUMP_S`` overdue it writes the loop thread's stack to
the night log as one entry, once per stall, and one closing line when the loop
answers again.

No case sleeps or reads a wall clock. The watchdog's clock is a list the test
advances, the "has the loop run" signal is the test calling the ping callback
it was handed, and a stalled loop is a thread parked in a named function on an
Event the test controls (the Event wait is bounded so a regression fails rather
than hangs).

Mutants (each shown RED from a byte backup of ``slow_requests.py``):

* M1 "no stack dump": the entry carries the header only, no frames.
* M2 "no once-per-stall latch": the dump is written on every poll past the
  threshold.
* M3 "the stall latch never clears": a second, separate stall is not dumped.
* M4 "no frame cap": a 200-deep stack writes every frame.
* M5 "the cap keeps the outermost frames": the holder is the part cut off.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path

import pytest

from astrodeck import events, hub as hub_module
from astrodeck.api import slow_requests

#: A made-up site value held in the stalled frame; it must never be written.
MADE_UP_LATITUDE = 41.7654321

FRAME_LINE = re.compile(
    r"^  (?P<path>\S+):(?P<line>\d+) in (?P<func>\S+)(?P<repo> \(repo\))?$")


def hold_the_loop(release: threading.Event, site_latitude: float) -> None:
    """What the parked thread is 'doing': a named frame holding a local."""
    local_reading = site_latitude * 2.0
    release.wait(30.0)
    del local_reading


class _ParkedThread:
    """A thread that stands in for the loop thread, parked in hold_the_loop."""

    def __enter__(self) -> "_ParkedThread":
        self.release = threading.Event()
        self.thread = threading.Thread(
            target=hold_the_loop, args=(self.release, MADE_UP_LATITUDE),
            name="stand-in-for-the-loop", daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.release.set()
        self.thread.join(10.0)
        assert not self.thread.is_alive()


class _Rig:
    """A watchdog on a fake clock whose pings the test answers or does not."""

    def __init__(self, thread_id: int) -> None:
        self.now = [100.0]
        self.pings: list = []
        self.said: list[tuple[str, str]] = []
        self.dog = slow_requests.LoopStallWatchdog(
            thread_id, self.pings.append, clock=lambda: self.now[0],
            say=lambda level, message: self.said.append((level, message)))

    def at(self, t: float) -> None:
        self.now[0] = 100.0 + t
        self.dog.check()

    def loop_runs(self, t: float) -> None:
        """The loop gets a turn at ``t`` and answers the outstanding ping."""
        self.now[0] = 100.0 + t
        self.pings[-1]()


def test_no_dump_below_the_threshold():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(2.0)
        rig.at(4.9)
        assert rig.said == []


def test_one_dump_at_the_threshold_names_the_holder():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(5.0)
        assert len(rig.said) == 1, rig.said
        level, message = rig.said[0]
        assert level == "warning"
        header, *frames = message.split("\n")
        assert header.startswith("event loop stalled 5.0 s"), header
        funcs = [FRAME_LINE.match(ln).group("func") for ln in frames]
        # Innermost LAST: the thread's entry point comes before the holder.
        assert "hold_the_loop" in funcs, frames
        assert funcs.index("run") < funcs.index("hold_the_loop")
        holder = frames[funcs.index("hold_the_loop")]
        assert holder.endswith("(repo)"), holder
        assert FRAME_LINE.match(holder).group("path").endswith(
            "test_w14_7_loop_stall_stack.py")


def test_the_dump_is_not_repeated_while_the_stall_goes_on():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        for t in (5.0, 6.0, 9.0, 15.0, 27.9):
            rig.at(t)
        assert len(rig.said) == 1, [m for _, m in rig.said]


def test_the_end_of_the_stall_says_how_long_it_lasted():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(5.0)
        rig.loop_runs(28.0)
        rig.at(28.5)
        assert len(rig.said) == 2, rig.said
        assert rig.said[1][1] == "event loop stall over: the loop was away 28.0 s"


def test_a_short_stall_that_never_dumped_says_nothing_when_it_ends():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(3.0)
        rig.loop_runs(3.5)
        rig.at(4.0)
        assert rig.said == []


def test_a_second_separate_stall_dumps_again():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(5.0)
        rig.loop_runs(28.0)
        rig.at(28.5)                      # closing line; a new ping goes out
        rig.at(30.0)
        rig.loop_runs(30.5)               # the loop answered in time
        rig.at(31.0)
        assert len(rig.said) == 2
        rig.at(35.9)                      # the loop is away again, not yet 5 s
        assert len(rig.said) == 2
        rig.at(31.0 + slow_requests.LOOP_STALL_DUMP_S)
        assert len(rig.said) == 3, [m for _, m in rig.said]
        assert "hold_the_loop" in rig.said[2][1]
        assert rig.said[2][1].startswith("event loop stalled 5.0 s")


def test_the_dump_carries_no_local_and_no_absolute_path():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(5.0)
        message = rig.said[0][1]
        assert str(MADE_UP_LATITUDE) not in message
        assert "41.76" not in message
        assert str(MADE_UP_LATITUDE * 2.0) not in message
        assert "site_latitude" not in message and "local_reading" not in message
        for line in message.split("\n")[1:]:
            m = FRAME_LINE.match(line)
            assert m, line
            assert not os.path.isabs(m.group("path")), line
            assert not re.match(r"^[A-Za-z]:", m.group("path")), line
        assert str(Path.home()) not in message
        assert str(Path(__file__).resolve().parent) not in message


def park_deep(depth: int, reached: threading.Event,
              release: threading.Event) -> None:
    """Recurse ``depth`` frames, then park: the holder is the innermost named
    frame, below 200 outer frames."""
    if depth:
        park_deep(depth - 1, reached, release)
        return
    hold_at_the_bottom(reached, release)


def hold_at_the_bottom(reached: threading.Event,
                       release: threading.Event) -> None:
    """The one frame that is the holder, innermost below the recursion."""
    reached.set()
    release.wait(30.0)


def _depth_of(thread_id: int) -> int:
    frame = sys._current_frames().get(thread_id)
    depth = 0
    while frame is not None:
        depth += 1
        frame = frame.f_back
    return depth


def test_a_very_deep_stack_keeps_the_innermost_frames_and_counts_the_rest():
    reached, release = threading.Event(), threading.Event()
    thread = threading.Thread(target=park_deep, args=(200, reached, release),
                              name="stand-in-for-a-deep-loop", daemon=True)
    thread.start()
    try:
        assert reached.wait(10.0), "premise: the recursion reached the bottom"
        full = _depth_of(thread.ident)
        assert full > 200, "premise: the stack is deeper than any cap"
        cap = slow_requests.LOOP_STALL_DUMP_FRAMES
        rig = _Rig(thread.ident)
        rig.at(0.0)
        rig.at(5.0)
        _, message = rig.said[0]
    finally:
        release.set()
        thread.join(10.0)
    header, notice, *frames = message.split("\n")
    assert len(frames) == cap, (len(frames), cap)
    assert notice == f"  ... {full - cap} outer frames not shown", notice
    parsed = [FRAME_LINE.match(ln) for ln in frames]
    assert all(parsed), frames
    own = [m for m in parsed if "threading.py" not in m.group("path")]
    # Innermost LAST, and the holder is the innermost frame that is not the
    # Event wait: the cap must never be the thing that cuts it.
    assert own[-1].group("func") == "hold_at_the_bottom", own[-1].group(0)
    assert all(m.group("func") == "park_deep" for m in own[:-1])
    assert not any("threading.py" in m.group("path") and
                   m.group("func") == "_bootstrap" for m in parsed), (
        "the thread's outermost frames are the ones the cap hides")


def test_a_stack_under_the_cap_has_no_notice_line():
    with _ParkedThread() as parked:
        rig = _Rig(parked.thread.ident)
        rig.at(0.0)
        rig.at(5.0)
        assert "not shown" not in rig.said[0][1]


def test_no_frame_is_written_for_a_thread_that_is_gone():
    rig = _Rig(-1)
    rig.at(0.0)
    rig.at(6.0)
    assert len(rig.said) == 1
    assert rig.said[0][1].startswith("event loop stalled 6.0 s")
    assert "\n  " not in rig.said[0][1]


def test_the_entry_reaches_the_night_log_from_a_thread_that_is_not_the_loop(
        tmp_path, monkeypatch):
    """The default sink: the bus, whose night file is written by its own
    writer thread. Nothing here runs a loop at all."""
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    bus = events.EventBus()
    monkeypatch.setattr(events, "bus", bus)
    now = [0.0]
    pings: list = []
    with _ParkedThread() as parked:
        dog = slow_requests.LoopStallWatchdog(
            parked.thread.ident, pings.append, clock=lambda: now[0])
        dog.check()
        now[0] = 5.0
        dog.check()
        now[0] = 9.0
        dog.check()
    assert events.flush_night_logs(10.0)
    rows = [json.loads(ln)["data"] for f in (tmp_path / "logs").glob("*.jsonl")
            for ln in f.read_text(encoding="utf-8").splitlines()]
    dumps = [r for r in rows
             if "event loop stalled" in r.get("message", "")]
    assert len(dumps) == 1, rows
    assert "hold_the_loop" in dumps[0]["message"]
    assert dumps[0]["level"] == "warning"


# -------------------------------------------------------------- the wiring


async def test_the_loop_answers_a_ping_so_a_live_loop_is_never_dumped():
    """The real ping: the callback the watchdog hands the loop runs on the
    loop's next turn, and the next check then finds the stall cleared."""
    import asyncio
    loop = asyncio.get_running_loop()
    now = [0.0]
    said: list = []
    dog = slow_requests.LoopStallWatchdog(
        threading.get_ident(), slow_requests.loop_pinger(loop),
        clock=lambda: now[0], say=lambda lv, m: said.append(m))
    dog.check()
    await asyncio.sleep(0)               # the loop runs the ping
    now[0] = 50.0
    dog.check()
    assert said == []


async def test_the_middleware_puts_the_running_loop_under_watch(monkeypatch):
    import asyncio
    seen: list = []
    monkeypatch.setattr(slow_requests, "ensure_loop_watchdog", seen.append)

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        return None

    mw = slow_requests.SlowRequestLog(inner)
    await mw({"type": "http", "method": "GET", "path": "/x",
              "query_string": b"", "headers": []}, receive, send)
    assert seen == [asyncio.get_running_loop()]


async def test_one_watchdog_thread_per_loop_and_it_can_be_stopped():
    import asyncio
    loop = asyncio.get_running_loop()
    before = {t.ident for t in threading.enumerate()}
    try:
        slow_requests.ensure_loop_watchdog(loop)
        slow_requests.ensure_loop_watchdog(loop)
        started = [t for t in threading.enumerate()
                   if t.name == "loop-stall-watchdog" and t.ident not in before]
        assert len(started) == 1, started
    finally:
        slow_requests.stop_loop_watchdogs()
    assert not any(t.is_alive() for t in started)


def test_a_loop_that_stopped_or_closed_is_not_a_stall():
    class Loop:
        def __init__(self, running: bool, closed: bool) -> None:
            self.running, self.closed = running, closed

        def is_running(self) -> bool:
            return self.running

        def is_closed(self) -> bool:
            return self.closed

    class Dog:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def check(self) -> None:
            self.calls.append("check")

        def rearm(self) -> None:
            self.calls.append("rearm")

    dog = Dog()
    polls = iter([False, False, True])
    slow_requests.watch_loop(dog, Loop(False, False), lambda: next(polls))
    assert dog.calls == ["rearm", "rearm"]
    dog = Dog()
    polls = iter([False, False, False, True])
    slow_requests.watch_loop(dog, Loop(True, False), lambda: next(polls))
    assert dog.calls == ["check", "check", "check"]
    dog = Dog()
    slow_requests.watch_loop(dog, Loop(True, True), lambda: False)
    assert dog.calls == []
