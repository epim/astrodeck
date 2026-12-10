# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""An alert when a home's tunnel closes mid-run and stays away (#125).

2026-12-09: a loose cable took the rig dark at 07:53Z in the middle of a run and
nobody knew for an hour. The relay sees the moment the tunnel closes, and it
already keeps the rig's last status beacon, so it can tell "a run was live" from
"an idle rig was switched off".

The rule under test (``relay.outage_alert``): a close with a fresh, active last
beacon starts a timer; a reconnect inside the grace cancels it; a timer that
runs out sends ONE alert. Idle, finished, unknown and unheard homes send none.

Time is held still: the watcher gets a ``sleep`` that waits on a gate the test
opens and a ``clock`` the test sets, so no case waits for real minutes.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from relay import protocol
from relay.config import load_alert_url
from relay.outage_alert import (ACTIVE_STATES, GRACE_S, STATUS_FRESH_S,
                                OutageWatcher, alert_text, make_poster)
from relay.protocol import CONTROL_STREAM_ID, Frame, FrameType
from relay.rig_status import parse_beacon

NOW = 1_800_000_000.0


def _entry(state="running", frames=42, at=NOW, level="none", boot="normal"):
    beacon = parse_beacon(
        f"v=1 state={state} frames={frames} level={level} up=3600 "
        f"log=1799999940 pending=no boot={boot}")
    return {**beacon, "at": at, "since": at}


class _Harness:
    """A watcher with held time and a recording channel."""

    def __init__(self, entries=None, *, send_ok=True, send=True):
        self.entries = {} if entries is None else entries
        self.sent: list[str] = []
        self.slept: list[float] = []
        self.gate = asyncio.Event()
        self.now = NOW
        self.send_ok = send_ok

        async def sleep(seconds):
            self.slept.append(seconds)
            await self.gate.wait()

        async def post(text):
            self.sent.append(text)
            return self.send_ok

        self.watcher = OutageWatcher(
            lambda home: list(self.entries.get(home, [])),
            post if send else None,
            clock=lambda: self.now, sleep=sleep)

    async def settle(self):
        for _ in range(20):
            await asyncio.sleep(0)

    async def grace_passes(self):
        self.gate.set()
        await self.settle()


# ------------------------------------------------------------- the rule


async def test_a_run_that_vanishes_and_stays_away_sends_exactly_one_alert():
    h = _Harness({"home-1": [_entry("running", frames=75)]})
    assert h.watcher.tunnel_closed("home-1") is True
    await h.settle()
    assert h.sent == [] and h.slept == [GRACE_S]   # nothing before the grace
    await h.grace_passes()
    assert len(h.sent) == 1
    text = h.sent[0]
    assert "home-1" in text and "state running" in text and "75 frames" in text
    assert "5 min" in text
    assert h.watcher.pending("home-1") is False


async def test_the_same_outage_is_never_alerted_twice():
    h = _Harness({"home-1": [_entry()]})
    assert h.watcher.tunnel_closed("home-1") is True
    assert h.watcher.tunnel_closed("home-1") is False   # already counting
    await h.grace_passes()
    assert len(h.sent) == 1


async def test_a_home_that_reconnects_inside_the_grace_sends_nothing():
    h = _Harness({"home-1": [_entry()]})
    h.watcher.tunnel_closed("home-1")
    await h.settle()
    assert h.watcher.home_connected("home-1") is True
    await h.grace_passes()
    assert h.sent == []
    assert h.watcher.pending("home-1") is False


async def test_a_second_outage_after_a_reconnect_is_its_own_alert():
    h = _Harness({"home-1": [_entry()]})
    h.watcher.tunnel_closed("home-1")
    await h.grace_passes()
    assert len(h.sent) == 1
    h.watcher.home_connected("home-1")
    h.gate.clear()
    assert h.watcher.tunnel_closed("home-1") is True
    await h.grace_passes()
    assert len(h.sent) == 2


@pytest.mark.parametrize("state", ["idle", "complete", "aborted", "error", "unknown"])
async def test_a_home_that_was_not_running_is_not_alerted(state):
    h = _Harness({"home-1": [_entry(state)]})
    assert h.watcher.tunnel_closed("home-1") is False
    await h.grace_passes()
    assert h.sent == [] and h.slept == []


@pytest.mark.parametrize("state", sorted(ACTIVE_STATES))
async def test_every_live_run_state_counts(state):
    h = _Harness({"home-1": [_entry(state)]})
    assert h.watcher.tunnel_closed("home-1") is True
    await h.grace_passes()
    assert len(h.sent) == 1


async def test_only_the_newest_status_counts():
    """It ran, then it finished: the last word was complete."""
    h = _Harness({"home-1": [_entry("running", at=NOW - 60),
                             _entry("complete", at=NOW - 5)]})
    assert h.watcher.tunnel_closed("home-1") is False


async def test_a_home_never_heard_from_is_not_alerted():
    h = _Harness({})
    assert h.watcher.tunnel_closed("home-1") is False
    await h.grace_passes()
    assert h.sent == []


async def test_a_status_from_an_earlier_connection_is_not_a_run_in_progress():
    h = _Harness({"home-1": [_entry("running", at=NOW - STATUS_FRESH_S - 1)]})
    assert h.watcher.tunnel_closed("home-1") is False
    h2 = _Harness({"home-1": [_entry("running", at=NOW - STATUS_FRESH_S + 1)]})
    assert h2.watcher.tunnel_closed("home-1") is True
    await h2.grace_passes()


async def test_homes_are_timed_separately():
    h = _Harness({"a": [_entry()], "b": [_entry()]})
    h.watcher.tunnel_closed("a")
    h.watcher.tunnel_closed("b")
    h.watcher.home_connected("a")
    await h.grace_passes()
    assert len(h.sent) == 1 and "home b" in h.sent[0]


async def test_shutdown_cancels_timers_without_an_alert():
    h = _Harness({"home-1": [_entry()]})
    h.watcher.tunnel_closed("home-1")
    await h.settle()
    await h.watcher.close()
    await h.grace_passes()
    assert h.sent == []


# ----------------------------------------------------- the words it carries


def test_the_alert_carries_the_ids_and_the_beacons_words_and_no_more():
    text = alert_text("home-1", 300.0, _entry("holding", frames=3, level="warning",
                                              boot="unexpected"))
    assert text == (
        "AstroDeck relay: home home-1 lost its tunnel while a run was in "
        "progress and has not reconnected in 5 min. Last heard 2027-01-15 "
        "08:00:00 UTC: state holding, 3 frames, log level warning, "
        "boot cause unexpected.")


# ------------------------------------------------------- failure is visible


async def test_without_a_channel_the_relay_says_so_in_its_log(caplog):
    h = _Harness({"home-1": [_entry()]}, send=False)
    with caplog.at_level(logging.WARNING, logger="relay.outage_alert"):
        h.watcher.tunnel_closed("home-1")
        await h.grace_passes()
    assert "RELAY_ALERT_URL is not set" in caplog.text


async def test_a_channel_that_raises_is_logged_by_class_and_never_crashes(caplog):
    h = _Harness({"home-1": [_entry()]})
    secret = "https://monitor.test/ping/SECRETSECRET"

    async def boom(text):
        raise ConnectionError(secret)

    h.watcher._send = boom
    with caplog.at_level(logging.WARNING, logger="relay.outage_alert"):
        h.watcher.tunnel_closed("home-1")
        await h.grace_passes()
    assert "ConnectionError" in caplog.text
    assert "SECRETSECRET" not in caplog.text


async def test_a_refused_alert_is_logged_not_swallowed(caplog):
    h = _Harness({"home-1": [_entry()]}, send_ok=False)
    with caplog.at_level(logging.WARNING, logger="relay.outage_alert"):
        h.watcher.tunnel_closed("home-1")
        await h.grace_passes()
    assert "was not accepted" in caplog.text


# ------------------------------------------------------------- the channel


def _poster(results, **kw):
    posts: list[tuple[str, str]] = []
    slept: list[float] = []

    def post(url, text, timeout_s):
        posts.append((url, text))
        return results[min(len(posts) - 1, len(results) - 1)]

    async def sleep(seconds):
        slept.append(seconds)

    return make_poster("https://monitor.test/ping/SECRETSECRET", post=post,
                       sleep=sleep, **kw), posts, slept


async def test_the_poster_sends_once_when_the_monitor_accepts():
    send, posts, slept = _poster([(True, "HTTP 200")])
    assert await send("hello") is True
    assert posts == [("https://monitor.test/ping/SECRETSECRET", "hello")]
    assert slept == []


async def test_the_poster_retries_a_server_error_then_succeeds():
    send, posts, slept = _poster([(False, "HTTP 503"), (True, "HTTP 200")])
    assert await send("hello") is True
    assert len(posts) == 2 and len(slept) == 1


async def test_the_poster_gives_up_after_three_attempts():
    send, posts, slept = _poster([(False, "TimeoutError")])
    assert await send("hello") is False
    assert len(posts) == 3 and len(slept) == 2


async def test_the_poster_does_not_retry_a_request_the_monitor_calls_wrong(caplog):
    send, posts, _ = _poster([(False, "HTTP 404")])
    with caplog.at_level(logging.WARNING, logger="relay.outage_alert"):
        assert await send("hello") is False
    assert len(posts) == 1
    assert "SECRETSECRET" not in caplog.text


async def test_the_poster_retries_a_429():
    send, posts, _ = _poster([(False, "HTTP 429"), (True, "HTTP 200")])
    assert await send("hello") is True
    assert len(posts) == 2


# ------------------------------------------------------------------ config


def test_the_alert_url_is_off_unless_set(monkeypatch):
    monkeypatch.delenv("RELAY_ALERT_URL", raising=False)
    assert load_alert_url() == ""


def test_an_https_alert_url_is_taken(monkeypatch):
    monkeypatch.setenv("RELAY_ALERT_URL", "https://monitor.test/ping/abc/fail")
    assert load_alert_url() == "https://monitor.test/ping/abc/fail"


@pytest.mark.parametrize("bad", ["http://monitor.test/ping/SECRETSECRET",
                                 "https:///SECRETSECRET", "monitor.test/x", "ftp://monitor.test/x"])
def test_a_bad_alert_url_refuses_to_start_and_never_echoes_the_value(monkeypatch, bad):
    monkeypatch.setenv("RELAY_ALERT_URL", bad)
    with pytest.raises(ValueError) as err:
        load_alert_url()
    assert "RELAY_ALERT_URL" in str(err.value)
    assert "SECRETSECRET" not in str(err.value) and bad not in str(err.value)


# --------------------------------------- through the real /scope endpoint

pytest.importorskip("starlette")

from test_server_security import _ScopeWebSocket, _state   # noqa: E402

from relay.server import _scope_endpoint   # noqa: E402

TOKEN = "device-token"


def _pong(beacon: str) -> bytes:
    return Frame(FrameType.PONG, CONTROL_STREAM_ID,
                 {"ts": 0.0, "beacon": beacon}).encode()


def _beacon_text(state: str, frames: int = 7) -> str:
    return (f"v=1 state={state} frames={frames} level=none up=60 "
            f"log=1799999940 pending=no boot=normal")


class _Wired:
    """A relay state whose outage watcher has held time and a recording channel."""

    def __init__(self, monkeypatch):
        self.state = _state(monkeypatch)
        self.state.registry.provision(TOKEN, "home-1")
        self.sent: list[str] = []
        self.gate = asyncio.Event()

        async def sleep(seconds):
            await self.gate.wait()

        async def post(text):
            self.sent.append(text)
            return True

        self.state.outage = OutageWatcher(
            self.state.registry.ping_entries, post, sleep=sleep)

    async def connect(self, generation=1):
        ws = _ScopeWebSocket(protocol.hello(TOKEN, "home-1", generation),
                             "192.0.2.20")
        task = asyncio.create_task(_scope_endpoint(self.state, ws))
        for _ in range(200):
            conn = self.state.connections.get("home-1")
            if conn is not None and conn.reg.generation == generation:
                break
            await asyncio.sleep(0)
        return ws, task

    @staticmethod
    async def pong(ws, beacon):
        ws._incoming.put_nowait(_pong(beacon))
        for _ in range(20):
            await asyncio.sleep(0)

    @staticmethod
    async def drop(ws, task):
        await ws.close(1006)
        await asyncio.wait_for(task, timeout=2.0)

    async def settle(self):
        for _ in range(40):
            await asyncio.sleep(0)


async def test_a_tunnel_that_drops_mid_run_alerts_once_after_the_grace(monkeypatch):
    w = _Wired(monkeypatch)
    ws, task = await w.connect()
    await w.pong(ws, _beacon_text("running", frames=75))
    await w.drop(ws, task)
    assert w.state.outage.pending("home-1") is True
    assert w.sent == []
    w.gate.set()
    await w.settle()
    assert len(w.sent) == 1 and "home-1" in w.sent[0] and "75 frames" in w.sent[0]
    await w.state.outage.close()


async def test_a_run_that_ended_before_the_drop_sends_nothing(monkeypatch):
    w = _Wired(monkeypatch)
    ws, task = await w.connect()
    await w.pong(ws, _beacon_text("running"))
    await w.pong(ws, _beacon_text("complete"))
    await w.drop(ws, task)
    assert w.state.outage.pending("home-1") is False
    w.gate.set()
    await w.settle()
    assert w.sent == []


async def test_the_home_dialling_back_in_cancels_the_alert(monkeypatch):
    w = _Wired(monkeypatch)
    ws, task = await w.connect(generation=1)
    await w.pong(ws, _beacon_text("running"))
    await w.drop(ws, task)
    assert w.state.outage.pending("home-1") is True
    ws2, task2 = await w.connect(generation=2)
    assert w.state.outage.pending("home-1") is False
    w.gate.set()
    await w.settle()
    assert w.sent == []
    await w.drop(ws2, task2)


async def test_a_newer_generation_replacing_the_tunnel_is_not_an_outage(monkeypatch):
    w = _Wired(monkeypatch)
    ws, task = await w.connect(generation=1)
    await w.pong(ws, _beacon_text("running"))
    ws2, task2 = await w.connect(generation=2)
    await asyncio.wait_for(task, timeout=2.0)   # the old socket was fenced off
    assert w.state.outage.pending("home-1") is False
    w.gate.set()
    await w.settle()
    assert w.sent == []
    await w.drop(ws2, task2)
