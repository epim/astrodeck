# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Slow-request log (#858).

On 2026-10-07 the UI said "server not responding" (one request ran past its
15 s budget, ``ui/src/api.ts``) while the server logged nothing but two slow
device-fingerprint writes. Without a record of request duration the next
occurrence could not name its route. This middleware writes one log line for
every HTTP request whose FIRST BYTE takes ``SLOW_REQUEST_S`` or longer.

Why each design point:

* Pure ASGI, not ``@app.middleware("http")``. A ``BaseHTTPMiddleware`` wraps
  the response in its own stream, which changes when the first byte leaves and
  how cancellation travels. A plain ASGI callable sees the exact
  ``http.response.start`` message and lets a ``CancelledError`` through
  untouched. It is registered last in ``create_app`` so it is the OUTERMOST
  user middleware: it times the auth and header layers too, and a
  relay-tunnelled request (the relay client replays into this same app) is
  timed exactly as a LAN one.
* Time to the first byte, not to the end of the body. The UI's timeout and the
  relay's ``upstream_timeout_s`` both wait for the head. A long stream (MJPEG,
  an export) is not slow just for being long. The first-byte time is taken
  before ``send`` is awaited, so a slow client socket is not counted either.
  The request is SETTLED at its first byte: it leaves the in-flight count, its
  stall figure stops there, and its line is written then. An open stream is
  therefore not counted as in flight for its whole life and does not keep the
  probe ticking.
* A request still waiting at the UI's budget is named THEN, by the probe
  (``still waiting after N s``), not only when it ends. On the LAN nothing
  cancels an abandoned handler, so one that never answers (a deadlock, a
  worker thread stuck in I/O) would otherwise write no line at all. Such a
  request always gets its closing line too, past the cooldown its own first
  line started.
* The route TEMPLATE (``/api/flows/{flow_id}``), never the raw path and never
  the query string. ``?token=`` carries ``ASTRODECK_TOKEN`` (#550), and a raw
  path is whatever a client typed. An unrouted request gets a fixed label.
* A cooldown per (method, route, level). A screen polling one route through a
  stall would otherwise write a line every poll; each line is itself a disk
  append on the event loop (#858 N2), and the bus's alert dedupe never merges
  two of these lines because each carries its own duration. The next line for
  a key carries the count of the lines it stood for (``+N earlier``).
* A loop-lateness probe that runs only while at least one HTTP request is
  waiting for its first byte (a ``call_later`` chain every ``LOOP_TICK_S``).
  An idle server pays this probe nothing (the watchdog below does not share
  that, see "What the watchdog costs"). A stall figure counts only lateness after the
  request entered: lateness from a stall that began earlier is left out. A ``TimerHandle`` left pending on a loop that has closed is dropped
  silently, where a pending Task would warn, which is why it is not a Task.
* The bookkeeping is guarded. Telemetry must never replace a handler's answer
  or its exception, so a failure in ``_enter``, ``_leave`` or the report is
  swallowed, and ``_leave`` releases the in-flight count and the probe in its
  own ``finally``.

How to read a line. ``loop stall N s`` present: something blocked the event
loop itself (sync disk I/O on the loop, for example), and every request in
flight waited for it. ``loop stall`` absent: the loop ran. The request waited
on its own work, OR on a worker thread queued behind a lock or a busy default
executor (#858 N6: ``/api/status`` used to wait for the fingerprint write, #884;
a route that parks a thread on a lock reads the same way). "No loop
stall" does not mean the route's own code is slow.

Who held the loop (#1297). The probe above can say THAT the loop stalled, not
what held it: it runs on the loop, so it learns of a stall only after it has
ended, and it runs only while a request waits. On 2026-11-10 a 27.9 s stall
was logged as "loop stall 27.9 s" and the blocking call was never named.
``LoopStallWatchdog`` runs on a thread of its own. Once a second it asks the
loop to answer a ping (``call_soon_threadsafe``); a ping still unanswered
after ``LOOP_STALL_DUMP_S`` is a stall in progress, and the watchdog writes the
loop thread's stack (``sys._current_frames``) as ONE log entry, once per
stall, then one line when the loop answers saying how long it was away. All of
it runs on the watchdog thread: the loop being diagnosed is never waited on,
and ``bus.log`` queues the night-file line for the bus's own writer thread.
The stack names file, line and function only (a repository path is relative to
the install root, a library path to its package root, nothing else is
absolute), never a local or an argument value. The entry keeps the
``LOOP_STALL_DUMP_FRAMES`` INNERMOST frames, the holder being the innermost,
and one line above them counts the outer frames it leaves out, so a loop stuck
in deep recursion cannot put a thousand lines into the ring, the WebSocket and
the night file in one entry. 60 is about twice the 27 frames a request handler
sits under (measured on the app under a TestClient; uvicorn's own loop frames
are of the same order), which leaves a third of the frames to the app's own
call chain below the handler.

What the watchdog costs. Unlike the probe, it costs the loop something while
the server is idle: once per ``LOOP_WATCHDOG_POLL_S`` its thread wakes the loop
with ``call_soon_threadsafe`` to run one callback that assigns a tuple,
whether or not a request is in flight. That is the price of seeing a stall
that no request is waiting through. Its own thread sleeps between polls and
does nothing else.

When it starts and ends. ``ensure_loop_watchdog`` starts one daemon thread per
loop, from the first request the middleware sees on that loop (not at server
start; a stall before the first request is not dumped). The thread ends when
that loop is closed, or when ``stop_loop_watchdogs`` is called at tear-down. A
loop that is stopped but not closed keeps its idle thread, which asks nothing
of it until it runs again.

The line is a log line only (drawer and night file). It carries no figures in
any fixed-words field, names no operator action and no movement, and never
contains a raw path, a query string, a client address or any coordinate.

The route in the line has the UI humanizer keys that can still pair broken by
a hyphen (``/api/connect/ni-na``). ``humanizeLog`` (ui/src/lib/humanize.ts)
replaces a whole line holding "nina" beside an HTTP 5xx status, "http" or
"error", or "camera" beside "disconnect", "timeout" or "not responding". It
used to do so for "nina" beside any "5", so a NINA connect that answered 200
after 15.2 s was shown as "NINA reported an error" (int-review finding 6); the
figures no longer trip it, but a NINA route that answered 500 still would. Its
plate-solve and guiding rules now read a whole failure report, which a route
label never is, so "plate" and "guid" are left whole (#961). The figures are
this module's to print; the route name is what gets broken.
"""
from __future__ import annotations

import asyncio
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import events
from ..remote.relay_client import scope_is_remote

#: A request whose first byte takes this long is logged. Measured right after
#: the #858 incident: /api/status, /api/flows and /api/sessions all answered in
#: under 0.25 s (relay included); 3.0 s = 12 x 0.25 s, and a fifth of the UI's
#: 15 s budget, so a stall building toward the timeout is logged long before
#: the UI gives up.
SLOW_REQUEST_S = 3.0
#: One line per (method, route, level) per this many seconds; repeats in
#: between are counted. A 2 s poller through a stall: 30 lines a minute -> 1.
SLOW_REQUEST_REPEAT_S = 60.0
#: The UI's own budget. Keep in step with ``timeoutFor`` in ui/src/api.ts. At
#: or past it the UI has already shown "server not responding", so the line is
#: a warning; below it, info.
UI_REQUEST_BUDGET_S = 15.0
#: The longer UI budgets, copied from ui/src/api.ts ``timeoutFor``.
_UI_LONG_BUDGETS: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"/api/connect/(nina|alpaca|phd2)"), 130.0),
    (re.compile(r"/api/discover"), 30.0),
)
#: Event-loop lateness probe period, run only while a request is in flight.
LOOP_TICK_S = 0.25
#: Loop lateness at or above this is named in the line: 4 tick periods, 64 x
#: the 15.6 ms Windows timer resolution, a third of SLOW_REQUEST_S.
LOOP_STALL_REPORT_S = 1.0
#: A loop that has not answered the watchdog's ping for this long has its stack
#: written to the night log (#1297). Past the 1.2 s and 2.3 s stalls of
#: 2026-11-10 that the rig rode out, and a fifth of the 27.9 s that dropped the
#: relay.
LOOP_STALL_DUMP_S = 5.0
#: Real seconds between the watchdog thread's looks at the loop.
LOOP_WATCHDOG_POLL_S = 1.0
LOOP_WATCHDOG_THREAD = "loop-stall-watchdog"
#: Frames one dump may carry (the innermost). A request handler sits under 27
#: frames (measured through the app's middleware under a TestClient), so 60
#: shows the whole path to the holder and leaves room for its own call chain.
LOOP_STALL_DUMP_FRAMES = 60
SLOW_REQUEST_SOURCE = "http"
UNROUTED_LABEL = "(unrouted)"
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})


def ui_budget_s(path: str) -> float:
    """The UI's timeout for a request to ``path``, in seconds."""
    for pattern, budget in _UI_LONG_BUDGETS:
        if pattern.search(path):
            return budget
    return UI_REQUEST_BUDGET_S


def route_label(scope: dict) -> str:
    """The route TEMPLATE the request matched, or a fixed label.

    FastAPI's ``APIRoute.matches`` writes ``scope["route"]``; the StaticFiles
    mount writes none, so its requests get ``/assets/*``. Never the raw path
    and never the query string."""
    route = scope.get("route")
    p = getattr(route, "path", None)
    if isinstance(p, str) and p:
        return p
    if str(scope.get("path", "")).startswith("/assets/"):
        return "/assets/*"
    return UNROUTED_LABEL


#: The UI humanizer's keys that are still bare words (ui/src/lib/humanize.ts
#: ``humanizeLog``): "nina" beside an HTTP 5xx status, "http" or "error", and
#: "camera" beside "not responding", "timeout" or "disconnect". A line with no
#: whole key in it cannot trip either. Its plate-solve and guiding rules need a
#: whole failure or loss report (#792), which a route label is not, so "plate"
#: and "guid" are left alone and ``/api/guide/start`` reads as written (#961).
#: The same rule as ``sequence.resume_arm._unpaired``, kept here so the HTTP
#: layer does not import the sequence package.
_HUMANIZER_KEYS = re.compile(r"nina|camera", re.IGNORECASE)


def unpaired_label(label: str) -> str:
    """``label`` with every humanizer key broken by a hyphen after its second
    letter (``/api/nina/health`` -> ``/api/ni-na/health``), which a developer
    still reads and the UI never rewrites."""
    return _HUMANIZER_KEYS.sub(lambda m: m.group(0)[:2] + "-" + m.group(0)[2:],
                               label)


def format_slow_line(*, method: str, label: str, outcome: str, elapsed_s: float,
                     stall_s: float, remote: bool, others: int,
                     earlier: int) -> str:
    """One slow-request log line. The route is the only text this module
    does not choose, so it is the part made pair-free (``unpaired_label``)."""
    head = (f"slow request {method} {unpaired_label(label)}: {outcome} "
            f"after {elapsed_s:.1f} s")
    tail: list[str] = []
    if stall_s >= LOOP_STALL_REPORT_S:
        tail.append(f"loop stall {stall_s:.1f} s")
    if remote:
        tail.append("relay")
    if others > 0:
        tail.append(f"{others} in flight")
    if earlier > 0:
        tail.append(f"+{earlier} earlier")
    return head + (f" ({', '.join(tail)})" if tail else "")


class _Waiting:
    """A request still waiting for its first byte, as the probe sees it."""

    __slots__ = ("scope", "started", "checked", "warned")

    def __init__(self, scope: dict, started: float) -> None:
        self.scope = scope
        self.started = started
        # True once the probe has dealt with this request's budget crossing.
        self.checked = False
        # True once this request's "still waiting" line was written.
        self.warned = False


class SlowRequestLog:
    """Pure-ASGI middleware: log every HTTP request slower than SLOW_REQUEST_S
    to its first byte (#858). See the module docstring."""

    def __init__(self, app: Any, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.app = app
        self._clock = clock
        self._in_flight = 0
        # Key: (method, label, level). Bounded by the code: 8 method values x
        # the route templates plus 2 fixed labels, x 2 levels.
        self._last: dict[tuple[str, str, str], float] = {}
        self._held: dict[tuple[str, str, str], int] = {}
        # token -> [loop time at entry, worst lateness seen]
        self._watch: dict[int, list[float]] = {}
        # token -> the request, until its first byte (or its end)
        self._waiting: dict[int, _Waiting] = {}
        self._next_token = 0
        self._tick_handle: asyncio.TimerHandle | None = None
        self._tick_due = 0.0
        self._tick_loop: asyncio.AbstractEventLoop | None = None

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        started = self._clock()
        first_byte: float | None = None
        waiting: _Waiting | None = None
        # [stall, others] once the request has left the probe, else None.
        figures: list[Any] | None = None
        reported = False

        def leave() -> None:
            # Runs ONCE per request: at the first byte, or at the end when no
            # byte was ever sent. The request leaves the in-flight count here,
            # so an open stream (MJPEG, an export) is not counted as in flight
            # for its whole life and does not keep the probe ticking.
            nonlocal figures
            if figures is not None:
                return
            figures = [0.0, 0]
            if token is not None:
                try:
                    figures[:] = self._leave(token)
                except Exception:
                    pass

        def report(outcome: str) -> None:
            nonlocal reported
            if reported:
                return
            reported = True
            leave()
            stall, others = figures if figures is not None else (0.0, 0)
            end = first_byte if first_byte is not None else self._clock()
            try:
                # A request whose "still waiting" line was written always gets
                # its closing line, so the route's outcome is never held
                # behind the cooldown its own first line started.
                self._maybe_report(scope, outcome, end - started, stall, others,
                                   force=waiting is not None and waiting.warned)
            except Exception:
                pass

        async def timed_send(message):
            nonlocal first_byte
            if first_byte is None and message.get("type") == "http.response.start":
                # Stamped BEFORE the send is awaited: a slow client socket is
                # not the server being slow. The line is written AFTER the
                # head has gone, so its own disk append (#858 N2) never delays
                # the answer it describes.
                first_byte = self._clock()
                leave()
                try:
                    await send(message)
                finally:
                    report(str(message.get("status")))
                return
            await send(message)

        try:
            token: int | None = self._enter()
        except Exception:
            token = None
        if token is not None:
            waiting = _Waiting(scope, started)
            self._waiting[token] = waiting
        outcome = "failed"
        try:
            await self.app(scope, receive, timed_send)
            outcome = "no answer"
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            report(outcome)

    # ------------------------------------------------------------ loop probe

    def _enter(self) -> int:
        loop = asyncio.get_running_loop()
        ensure_loop_watchdog(loop)
        token = self._next_token
        self._next_token += 1
        self._watch[token] = [loop.time(), 0.0]
        try:
            if self._tick_handle is None or self._tick_loop is not loop:
                # A handle on another loop is dropped without cancelling: that
                # loop has already stopped (a finished TestClient portal).
                self._tick_loop = loop
                self._tick_due = loop.time() + LOOP_TICK_S
                self._tick_handle = loop.call_later(LOOP_TICK_S, self._tick)
            self._in_flight += 1
        except BaseException:
            self._watch.pop(token, None)
            raise
        return token

    def _tick(self) -> None:
        loop = self._tick_loop
        if loop is None:
            return
        try:
            late = loop.time() - self._tick_due
            for entry in self._watch.values():
                entry[1] = max(entry[1], late)
        except Exception:
            pass
        try:
            self._report_waiting()
        except Exception:
            pass
        finally:
            self._tick_due = loop.time() + LOOP_TICK_S
            self._tick_handle = loop.call_later(LOOP_TICK_S, self._tick)

    def _report_waiting(self) -> None:
        """A request that has waited past the UI's budget is named NOW, from
        the probe's own clock, not when it ends: on the LAN nothing cancels
        an abandoned handler, so one that never answers (a deadlock, a worker
        thread stuck in I/O) would otherwise never write a line at all."""
        now = self._clock()
        for token, w in list(self._waiting.items()):
            if w.checked:
                continue
            elapsed = now - w.started
            if elapsed < ui_budget_s(str(w.scope.get("path", ""))):
                continue
            entry = self._watch.get(token)
            stall = entry[1] if isinstance(entry, list) else 0.0
            # Checked first: a line the cooldown holds (or that cannot be
            # written) is not tried again at 4 Hz for the rest of the request,
            # which would also inflate the next line's "+N earlier".
            w.checked = True
            w.warned = self._maybe_report(
                w.scope, "still waiting", elapsed, stall,
                max(0, self._in_flight - 1))

    def _leave(self, token: int) -> tuple[float, int]:
        try:
            self._waiting.pop(token, None)
            entry = self._watch.pop(token, None)
            if entry is None:
                return 0.0, max(0, self._in_flight - 1)
            entry_t, worst = entry
            loop = asyncio.get_running_loop()
            if loop is self._tick_loop and self._tick_handle is not None:
                # A stall that ended just before this request finished, before
                # the overdue tick had a turn to run. The min keeps lateness
                # from before this request entered out of the figure.
                now = loop.time()
                pending = min(now - self._tick_due, now - entry_t)
                worst = max(worst, pending, 0.0)
            return worst, self._in_flight - 1
        finally:
            self._in_flight = max(0, self._in_flight - 1)
            if self._in_flight == 0 and self._tick_handle is not None:
                self._tick_handle.cancel()
                self._tick_handle = None

    # ---------------------------------------------------------------- report

    def _maybe_report(self, scope, outcome: str, elapsed: float, stall: float,
                      others: int, *, force: bool = False) -> bool:
        """Write the line unless it is fast or the cooldown holds it; True
        when a line was written. `force` skips the cooldown (and leaves its
        bookkeeping alone): the closing line of a request whose "still
        waiting" line was written."""
        if elapsed < SLOW_REQUEST_S:
            return False
        method = str(scope.get("method", "")).upper()
        if method not in _METHODS:
            method = "OTHER"
        label = route_label(scope)
        # The budget match reads the raw path but never logs it.
        level = ("warning" if elapsed >= ui_budget_s(str(scope.get("path", "")))
                 else "info")
        key = (method, label, level)
        earlier = 0
        if not force:
            now = self._clock()
            if key in self._last and now - self._last[key] < SLOW_REQUEST_REPEAT_S:
                self._held[key] = self._held.get(key, 0) + 1
                return False
            earlier = self._held.pop(key, 0)
            self._last[key] = now
        events.bus.log(level, format_slow_line(
            method=method, label=label, outcome=outcome, elapsed_s=elapsed,
            stall_s=stall, remote=scope_is_remote(scope), others=others,
            earlier=earlier), SLOW_REQUEST_SOURCE)
        return True


# ------------------------------------------------------- loop stall watchdog

#: Where the repository's own frames sit: the directory holding ``astrodeck``.
_INSTALL_ROOT = Path(__file__).resolve().parents[2]
_REPO_MARK = " (repo)"


def _display_path(filename: str) -> tuple[str, bool]:
    """``filename`` as the stack writes it, and whether it is the repository's
    own. Never absolute: a library path starts at its ``site-packages`` (or at
    the Python install), the repository's at the install root, and a path
    under neither is reduced to its file name."""
    path = Path(filename)
    if "site-packages" in path.parts:
        return "/".join(path.parts[path.parts.index("site-packages"):]), False
    for root, own in ((_INSTALL_ROOT, True), (Path(sys.base_prefix), False),
                      (Path(sys.prefix), False)):
        try:
            return path.relative_to(root).as_posix(), own
        except ValueError:
            continue
    return path.name, False


def _stack_lines(thread_id: int) -> list[str]:
    """The thread's stack, outermost first: file, line and function only. The
    frame's locals and the call's arguments are never read."""
    frame = sys._current_frames().get(thread_id)
    lines: list[str] = []
    left_out = 0
    while frame is not None:
        # Innermost first, so the cap keeps the holder and drops the outer end.
        if len(lines) < LOOP_STALL_DUMP_FRAMES:
            code = frame.f_code
            shown, own = _display_path(code.co_filename)
            lines.append(f"  {shown}:{frame.f_lineno} in {code.co_name}"
                         f"{_REPO_MARK if own else ''}")
        else:
            left_out += 1
        frame = frame.f_back
    lines.reverse()
    if left_out:
        lines.insert(0, f"  ... {left_out} outer frames not shown")
    return lines


def _say_on_bus(level: str, message: str) -> None:
    """Callable from any thread: the ring and the night-file queue take the
    line on the caller's thread, and the bus hands the subscribers' copies to
    their own loops."""
    events.bus.log(level, unpaired_label(message), SLOW_REQUEST_SOURCE)


class LoopStallWatchdog:
    """Names what holds the event loop (#1297). See the module docstring.

    ``check`` is called from the watchdog thread, and nothing else is: it asks
    the loop to answer a ping (``ping`` is handed a callback to run on the
    loop) and, when the answer is ``threshold_s`` overdue, says the loop
    thread's stack once. The loop's only part is ``_pong``, one assignment."""

    def __init__(self, loop_thread_id: int, ping: Callable[[Callable[[], None]], Any],
                 *, clock: Callable[[], float] = time.monotonic,
                 say: Callable[[str, str], None] = _say_on_bus,
                 threshold_s: float = LOOP_STALL_DUMP_S) -> None:
        self._thread_id = loop_thread_id
        self._ping = ping
        self._clock = clock
        self._say = say
        self._threshold_s = threshold_s
        self._seq = 0
        #: when the outstanding ping went out, None when none is outstanding
        self._sent_at: float | None = None
        #: (seq, loop time) of the last ping the loop ran; written by the loop
        self._answer: tuple[int, float] | None = None
        #: whether this stall has been dumped already
        self._dumped = False

    def check(self) -> None:
        now = self._clock()
        if self._sent_at is not None:
            if not self._answered():
                self._dump_if_overdue(now - self._sent_at)
                return
            self._end_stall()
        self._send(now)

    def rearm(self) -> None:
        """The loop is not running (stopped between runs): that is not a stall,
        so drop the outstanding ping and start fresh when it runs again."""
        self._sent_at = None
        self._dumped = False

    def _answered(self) -> bool:
        answer = self._answer
        return answer is not None and answer[0] == self._seq

    def _send(self, now: float) -> None:
        self._seq += 1
        self._sent_at = now
        seq = self._seq
        self._ping(lambda: self._pong(seq))

    def _pong(self, seq: int) -> None:
        # Runs on the loop.
        self._answer = (seq, self._clock())

    def _dump_if_overdue(self, stalled_s: float) -> None:
        if self._dumped or stalled_s < self._threshold_s:
            return
        self._dumped = True
        frames = _stack_lines(self._thread_id)
        head = (f"event loop stalled {stalled_s:.1f} s; stack of the loop "
                f"thread, innermost last:" if frames else
                f"event loop stalled {stalled_s:.1f} s; the loop thread has "
                f"no stack to read")
        self._say("warning", "\n".join([head, *frames]))

    def _end_stall(self) -> None:
        if self._dumped and self._answer is not None and self._sent_at is not None:
            lasted = self._answer[1] - self._sent_at
            self._say("info", f"event loop stall over: the loop was away "
                              f"{lasted:.1f} s")
        self._dumped = False
        self._sent_at = None


def loop_pinger(loop: asyncio.AbstractEventLoop) -> Callable[[Callable[[], None]], Any]:
    """The ping for ``loop``: runs the callback on the loop's next turn."""
    return loop.call_soon_threadsafe


def watch_loop(dog: Any, loop: Any, stopped: Callable[[], bool]) -> None:
    """The watchdog thread's body. ``stopped()`` waits one poll period and says
    whether the watch has been told to end; the watch also ends with the loop."""
    while not stopped():
        if loop.is_closed():
            return
        if not loop.is_running():
            dog.rearm()
            continue
        try:
            dog.check()
        except RuntimeError:
            return      # the loop closed between the look and the ping
        except Exception:
            # A failed look must not end the watch; the next poll looks again.
            pass


_WATCH_LOCK = threading.Lock()
#: loop -> (its watchdog thread, the Event that stops it)
_WATCHES: dict[Any, tuple[threading.Thread, threading.Event]] = {}


def ensure_loop_watchdog(loop: asyncio.AbstractEventLoop) -> None:
    """Start the watchdog for ``loop`` unless one is running. Called ON the
    loop's thread, which is the thread whose stack a stall dumps."""
    with _WATCH_LOCK:
        for gone in [k for k, (t, _) in _WATCHES.items() if not t.is_alive()]:
            del _WATCHES[gone]
        if loop in _WATCHES:
            return
        stop = threading.Event()
        dog = LoopStallWatchdog(threading.get_ident(), loop_pinger(loop))
        thread = threading.Thread(
            target=watch_loop,
            args=(dog, loop, lambda: stop.wait(LOOP_WATCHDOG_POLL_S)),
            name=LOOP_WATCHDOG_THREAD, daemon=True)
        try:
            thread.start()
        except RuntimeError:
            return      # no thread to spare; the next request tries again
        _WATCHES[loop] = (thread, stop)


def stop_loop_watchdogs() -> None:
    """End every watchdog thread and wait for it. For tests and tear-down."""
    with _WATCH_LOCK:
        running = list(_WATCHES.values())
        _WATCHES.clear()
    for _, stop in running:
        stop.set()
    for thread, _ in running:
        thread.join(5.0)
