# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""An alert when a home's tunnel closes in the middle of a run (#125).

On 2026-12-09 a loose cable took the rig off the air at 07:53Z, mid-run, and
nobody knew until the owner asked how the night was going. The relay is the one
part of the system that is off the rig and sees the moment its tunnel closes, so
it is the part that can say so.

THE RULE, in full:

  * A home's tunnel closes. Its last status beacon (``rig_status``) is read. If
    that beacon says a run was live (``running``, ``paused``, ``holding`` or
    ``aborting``) and was heard within :data:`STATUS_FRESH_S` of the close, a
    timer of :data:`GRACE_S` starts. Any other last status (idle, complete,
    aborted, error, unknown, none at all, or one so old it describes a past
    connection) starts nothing: an idle rig that is switched off is not news.
  * The home reconnects before the timer ends: the timer is cancelled and
    nothing is sent. A rig restart, a Wi-Fi blip and a relay redeploy all end
    here.
  * The timer ends with the home still away: ONE alert is sent. The timer is the
    only thing that sends, and it runs once per close, so one outage is one
    alert however long it lasts. The next outage is a new close after a new
    connection, and it is its own alert.

THE CHANNEL. The relay had no alert path of its own before this. The rig's
dead-man (``astrodeck.alerting``) is the rig pinging a URL from the rig, and its
silence is what pages; it cannot report that the rig has gone, because the thing
that pings is the thing that is gone, and the relay does not know that URL. So
the relay takes its own: ``RELAY_ALERT_URL``, an https URL that gets one POST of
plain text per alert. A healthchecks-style monitor (its ``/fail`` URL), an ntfy
topic and any webhook that accepts a text body all work. Unset, the relay logs a
warning at the moment it would have sent and nothing else.

WHAT THE TEXT CARRIES. The home id (config, never from the home), the time the
home was last heard, and the beacon's own vocabulary: state, frame count, log
level and boot cause. No label, no coordinate, no path, no URL, no token. A
failure to deliver logs the exception's class and the HTTP status, never its
text, because an HTTP client's error text can carry the URL and the URL is the
secret.

WHAT IT DOES NOT COVER. The record lives in the relay's memory, like the ping
log beside it: a relay restart during an outage forgets it, and a rig that sends
no beacon (an older server) is never known to have been running.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

log = logging.getLogger("relay.outage_alert")

#: How long a home may stay away, after its tunnel closed mid-run, before the
#: alert goes out. Long enough for a rig restart or a Wi-Fi blip to be over
#: (the tunnel redials within seconds), short enough that a night is not lost.
GRACE_S = 300.0

#: The beacon states that mean a run is in progress. ``aborting`` is a run
#: winding down, and a rig that vanishes there is still a run cut short.
ACTIVE_STATES = frozenset({"running", "paused", "holding", "aborting"})

#: The last beacon must be at most this old when the tunnel closes, or it
#: describes an earlier connection. The relay pings every ten seconds and tears
#: a silent tunnel down after about thirty, so a live tunnel's newest beacon is
#: never older than a minute or so at its close.
STATUS_FRESH_S = 120.0

#: Delivery: how many times a failed POST is tried and how long each may take.
SEND_ATTEMPTS = 3
SEND_TIMEOUT_S = 10.0
SEND_RETRY_DELAYS_S = (5.0, 30.0)

Send = Callable[[str], Awaitable[bool]]


def _utc(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def alert_text(home_id: str, grace_s: float, last: dict[str, Any]) -> str:
    """The alert's body: who, since when, and the beacon's words."""
    return (
        f"AstroDeck relay: home {home_id} lost its tunnel while a run was in "
        f"progress and has not reconnected in {int(grace_s // 60)} min. "
        f"Last heard {_utc(last['at'])}: state {last['state']}, "
        f"{last['frames']} frames, log level {last['level']}, "
        f"boot cause {last['boot']}.")


class OutageWatcher:
    """Starts, cancels and fires the per-home outage timers.

    ``entries`` is ``registry.ping_entries`` (oldest first), ``send`` posts one
    text and says whether it was accepted, ``clock`` and ``sleep`` are injected
    so a test holds time still."""

    def __init__(self, entries: Callable[[str], list[dict]],
                 send: Optional[Send], *, grace_s: float = GRACE_S,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep):
        self._entries = entries
        self._send = send
        self.grace_s = grace_s
        self._clock = clock
        self._sleep = sleep
        self._timers: dict[str, "asyncio.Task[None]"] = {}

    def pending(self, home_id: str) -> bool:
        """Is an outage timer running for ``home_id``?"""
        return home_id in self._timers

    def tunnel_closed(self, home_id: str) -> bool:
        """The live tunnel of ``home_id`` ended. Returns True when that started
        an outage timer. Call from a running event loop."""
        if home_id in self._timers:
            return False   # already counting this outage: one alert, not two
        entries = self._entries(home_id)
        if not entries:
            return False
        last = entries[-1]
        if last["state"] not in ACTIVE_STATES:
            return False
        if self._clock() - last["at"] > STATUS_FRESH_S:
            return False
        self._timers[home_id] = asyncio.get_running_loop().create_task(
            self._fire_after_grace(home_id, last))
        return True

    def home_connected(self, home_id: str) -> bool:
        """``home_id`` has a live tunnel again: the outage, if one was being
        timed, is over and nothing is sent. Returns True if a timer was
        cancelled."""
        timer = self._timers.pop(home_id, None)
        if timer is None:
            return False
        timer.cancel()
        return True

    async def close(self) -> None:
        """Cancel every timer (relay shutdown): an alert from a process that is
        going away is not an alert about the home."""
        timers = list(self._timers.values())
        self._timers.clear()
        for timer in timers:
            timer.cancel()
        for timer in timers:
            with contextlib.suppress(BaseException):
                await timer

    async def _fire_after_grace(self, home_id: str, last: dict[str, Any]) -> None:
        try:
            await self._sleep(self.grace_s)
        except asyncio.CancelledError:
            raise
        # Past the grace with nobody having cancelled us: the home is still
        # away. Drop the timer record first, so a failure below cannot leave a
        # stale entry that would swallow the next outage.
        self._timers.pop(home_id, None)
        if self._send is None:
            log.warning(
                "home %s has been away %d s since its tunnel closed mid-run "
                "(state %s); no alert sent because RELAY_ALERT_URL is not set",
                home_id, int(self.grace_s), last["state"])
            return
        try:
            accepted = await self._send(alert_text(home_id, self.grace_s, last))
        except Exception as exc:  # noqa: BLE001 - never let an alert crash the relay
            log.warning("outage alert for home %s failed (%s)",
                        home_id, type(exc).__name__)
            return
        if accepted:
            log.info("outage alert sent for home %s", home_id)
        else:
            log.warning("outage alert for home %s was not accepted", home_id)


# ------------------------------------------------------------- the channel


def _post_blocking(url: str, text: str, timeout_s: float) -> tuple[bool, str]:
    """One POST of ``text``. Returns (accepted, reason); the reason is a class
    name or a status code, never the library's text (it can carry the URL)."""
    request = urllib.request.Request(
        url, data=text.encode("utf-8"), method="POST",
        headers={"Content-Type": "text/plain; charset=utf-8",
                 "Title": "AstroDeck rig offline mid-run",
                 "Priority": "high",
                 "User-Agent": "astrodeck-relay"})
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            code = response.status
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - classified by name only
        return False, type(exc).__name__
    return 200 <= code < 300, f"HTTP {code}"


def make_poster(url: str, *, post: Callable[[str, str, float], tuple[bool, str]]
                = _post_blocking,
                sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
                attempts: int = SEND_ATTEMPTS,
                delays: tuple[float, ...] = SEND_RETRY_DELAYS_S) -> Send:
    """A :data:`Send` that POSTs to ``url`` off the event loop, retrying a
    refused or failed delivery. A 4xx other than 408 and 429 is the monitor
    saying the request itself is wrong, so it is not retried."""

    async def send(text: str) -> bool:
        reason = ""
        for attempt in range(attempts):
            accepted, reason = await asyncio.to_thread(
                post, url, text, SEND_TIMEOUT_S)
            if accepted:
                return True
            log.warning("outage alert delivery attempt %d of %d failed (%s)",
                        attempt + 1, attempts, reason)
            refused = (reason.startswith("HTTP 4")
                       and reason not in ("HTTP 408", "HTTP 429"))
            if refused or attempt + 1 >= attempts:
                break
            await sleep(delays[min(attempt, len(delays) - 1)])
        return False

    return send
