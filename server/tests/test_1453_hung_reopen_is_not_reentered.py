# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A reopen that timed out is still inside the driver; no second open goes in
over it (#1453).

#1412 bounded one `Hub.reconnect_role` attempt, but a device's `connect` runs in
a worker thread that cannot be cancelled, so after the timeout the vendor call
is still running. With `reconnect_retries` above one the gate then made its next
attempt: a close and an open of the same handle over the open still in flight,
each holding another executor thread.

What these pin:

* a `connect` that is blocked in a thread is entered ONCE across three gate
  attempts; the later attempts answer False at once, with words of their own;
* a close is not sent over it either;
* once the blocked open returns, the next attempt goes through as before;
* a role whose device object was replaced (a profile activation) is not held;
* a reopen that fails fast is still retried every time (control).

The blocked open waits on a `threading.Event` the test sets, and every wait on
production code carries a ceiling, so a mutant that removes the guard fails and
never hangs the worker. The attempt bound is patched to 0.2 s.
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from _deadline import wait_until

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import (AppConfig, ConfigStore, EscalationConfig,
                              SafetyConfig, Site)
from astrodeck.events import bus
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target
from astrodeck.sequence.engine import SafetyAbort

pytestmark = pytest.mark.asyncio

CEILING_S = 10.0


@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="Test", latitude=45.0, longitude=-116.0,
                        is_default=False))
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "config_store", store)
    monkeypatch.setattr(engine_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(engine_mod, "RECONNECT_BACKOFF_S", 0.01)
    monkeypatch.setattr(hub_module, "RECONNECT_ATTEMPT_TIMEOUT_S", 0.2)
    return store


@pytest.fixture
async def sim_hub(temp_store, monkeypatch):
    monkeypatch.setattr(Hub, "_check_solar",
                        lambda self, ra, dec, *, force=False: None)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


class _BlockedOpen:
    """A device `connect` that sits in a worker thread until released, the
    shape of an SDK open that does not return."""

    def __init__(self, cam):
        self.cam = cam
        self.release = threading.Event()
        self.entered = 0
        self.disconnects = 0
        self._real_connect = cam.connect
        self._real_disconnect = cam.disconnect
        cam.connected = False
        cam.connect = self.connect
        cam.disconnect = self.disconnect

    def _blocking(self):
        self.entered += 1
        self.release.wait(timeout=CEILING_S)

    async def connect(self):
        await asyncio.to_thread(self._blocking)

    async def disconnect(self):
        self.disconnects += 1

    def finish(self):
        self.release.set()

    def restore(self):
        self.release.set()
        self.cam.connect = self._real_connect
        self.cam.disconnect = self._real_disconnect


@pytest.fixture
def bus_lines(monkeypatch):
    """Every log line the bus delivers while the test runs, from a list of this
    test's own. The 200-entry ring is not a place to look: once it is full its
    length stops growing, so an index taken from ``len(bus.log_history)`` points
    past every later line, and under load the ring is full."""
    lines: list[str] = []
    real_deliver = bus._deliver

    def deliver(ev):
        if ev.type == "log":
            lines.append(ev.data.get("message", ""))
        return real_deliver(ev)

    monkeypatch.setattr(bus, "_deliver", deliver)
    return lines


def _gate_engine(hub, *, retries: int) -> SequenceEngine:
    eng = SequenceEngine(hub)
    eng._cfg = AppConfig(
        escalation=EscalationConfig(reconnect_resume=True,
                                    reconnect_retries=retries),
        safety=SafetyConfig(enabled=False))
    eng.plan = SequencePlan(
        name="reconnect", guide=False, dither_every=0, autofocus_every=0,
        meridian_flip=False,
        targets=[Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
                        autofocus_first=False,
                        steps=[ExposureStep(exposure_s=0.05, count=2,
                                            frame_type="Dark")])])
    return eng


async def _settle(predicate, what: str) -> None:
    if not await wait_until(predicate, timeout_s=10.0):
        raise AssertionError(what)


async def test_the_gate_never_re_enters_an_open_that_is_still_blocked(sim_hub):
    cam = sim_hub.devices["camera"]
    blocked = _BlockedOpen(cam)
    eng = _gate_engine(sim_hub, retries=3)
    try:
        with pytest.raises(SafetyAbort,
                           match="did not come back after 3 reconnect attempts"):
            await asyncio.wait_for(eng._reconnect_gate(), CEILING_S)
        assert blocked.entered == 1, (
            f"connect was entered {blocked.entered} times while the first "
            "open was still inside the driver")
        assert blocked.disconnects == 1, (
            "a close was sent over the open that is still in flight")
    finally:
        blocked.restore()
        await _settle(lambda: not sim_hub._reopen_still_in_driver("camera"),
                      "the released open did not end")


async def test_a_later_attempt_answers_at_once_with_its_own_words(
        sim_hub, bus_lines):
    cam = sim_hub.devices["camera"]
    blocked = _BlockedOpen(cam)
    try:
        assert await asyncio.wait_for(
            sim_hub.reconnect_role("camera"), CEILING_S) is False
        mark = len(bus_lines)
        ok = await asyncio.wait_for(sim_hub.reconnect_role("camera"), 0.1)
        assert ok is False
        assert [m for m in bus_lines[mark:] if "still inside the driver" in m], (
            "the refusal has no words of its own in the log")
        assert "camera" not in sim_hub._reconnecting, (
            "the refused attempt took the status hold")
    finally:
        blocked.restore()
        await _settle(lambda: not sim_hub._reopen_still_in_driver("camera"),
                      "the released open did not end")


async def test_once_the_blocked_open_returns_the_next_attempt_goes_through(
        sim_hub):
    cam = sim_hub.devices["camera"]
    blocked = _BlockedOpen(cam)
    try:
        assert await sim_hub.reconnect_role("camera") is False
        blocked.finish()
        await _settle(lambda: not sim_hub._reopen_still_in_driver("camera"),
                      "the released open did not end")
        cam.connect = blocked._real_connect
        cam.connected = False
        assert await asyncio.wait_for(
            sim_hub.reconnect_role("camera"), CEILING_S) is True
        assert cam.connected is True
    finally:
        blocked.restore()


async def test_a_replaced_device_object_is_not_held(sim_hub):
    cam = sim_hub.devices["camera"]
    blocked = _BlockedOpen(cam)
    try:
        assert await sim_hub.reconnect_role("camera") is False
        assert sim_hub._reopen_still_in_driver("camera") is True
        # A profile activation puts a new object under the role.
        sim_hub.devices["camera"] = sim_hub.devices["guide_camera"]
        assert sim_hub._reopen_still_in_driver("camera") is False
    finally:
        sim_hub.devices["camera"] = cam
        blocked.restore()
        await _settle(lambda: not sim_hub._reopen_still_in_driver("camera"),
                      "the released open did not end")


async def test_a_reopen_that_fails_fast_is_still_retried_every_time(sim_hub):
    """Control: only a TIMED OUT attempt is remembered."""
    cam = sim_hub.devices["camera"]
    entered = []

    async def refuses():
        entered.append(1)
        raise RuntimeError("busy")

    cam.connected = False
    cam.connect = refuses
    eng = _gate_engine(sim_hub, retries=3)
    with pytest.raises(SafetyAbort):
        await asyncio.wait_for(eng._reconnect_gate(), CEILING_S)
    assert len(entered) == 3
