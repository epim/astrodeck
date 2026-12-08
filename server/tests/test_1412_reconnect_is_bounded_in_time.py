# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A device reopen that never returns is a failed attempt (#1412).

The reconnect gate bounds how many times it tries, not how long a try takes.
`Hub.reconnect_role` awaited a device's `disconnect()` and `connect()` with no
limit, so a native SDK open on a USB device that is re-enumerating, or an
Alpaca server that accepts and stalls, held the run at the gate with the mount
tracking, no frame and no abort.

What these pin:

* `reconnect_role` gives up on a connect, or a disconnect, that never returns
  and answers False, with its own words in the log, and lets the status poll
  back onto the role;
* the gate counts that as one of its attempts and ends the run through its own
  abort (which parks), exactly as a drop that cannot be healed ends it;
* a reopen that returns in time is unchanged;
* the bound is its own number, not an alias of the status hold.

Every wait on production code is wrapped in a ceiling of ten seconds, so a
mutant that removes the bound fails with a TimeoutError and never hangs the
worker. The bound itself is patched to 0.2 s. Every time assertion is a
ceiling, never an equality or a count of ticks.
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

import pytest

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
RUN_CEILING_S = 20.0     # a whole simulated run, as test_w14_2's helper waits
SHORT_BOUND_S = 0.2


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
    # raising=False: before the constant exists this still patches, so the
    # red run of the tests below fails for the missing bound and not for the
    # missing name.
    monkeypatch.setattr(hub_module, "RECONNECT_ATTEMPT_TIMEOUT_S",
                        SHORT_BOUND_S, raising=False)
    return store


@pytest.fixture
async def sim_hub(temp_store, monkeypatch):
    monkeypatch.setattr(Hub, "_check_solar",
                        lambda self, ra, dec, *, force=False: None)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


@pytest.fixture
def resume_on(temp_store, monkeypatch):
    esc = temp_store.cfg().escalation
    monkeypatch.setattr(esc, "reconnect_resume", True)
    monkeypatch.setattr(esc, "reconnect_retries", 2)
    monkeypatch.setattr(temp_store.cfg().safety, "solar_avoidance", False)
    return temp_store


async def _never() -> None:
    """A device call that never returns. It does not swallow cancellation."""
    await asyncio.Event().wait()


def _hang_connect(cam) -> None:
    cam.connected = False
    cam.connect = _never


def _lines_since(t0: float, fragment: str) -> list[str]:
    """The log lines the bus has kept since wall time `t0` that contain
    `fragment`. By timestamp and not by count: the ring is bounded and outlives
    a test."""
    return [e["data"]["message"] for e in bus.log_history
            if e.get("type") == "log" and e["ts"] >= t0
            and fragment in e["data"]["message"]]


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


def _light_plan(count: int = 6) -> SequencePlan:
    t = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=count)])
    return SequencePlan(name="strand", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[t])


async def test_a_reopen_that_never_returns_is_a_failed_attempt(sim_hub):
    cam = sim_hub.devices["camera"]
    _hang_connect(cam)
    t0 = time.time()

    ok = await asyncio.wait_for(sim_hub.reconnect_role("camera"), CEILING_S)

    assert ok is False
    assert _lines_since(t0, "reconnect camera timed out"), (
        "the timeout has no words of its own in the log")
    assert sim_hub._status_read_held_off("camera") is False, (
        "the status hold was not released")
    assert "camera" not in sim_hub._reconnecting


async def test_a_disconnect_that_never_returns_is_bounded_too(sim_hub):
    cam = sim_hub.devices["camera"]
    cam.connected = False
    cam.disconnect = _never

    try:
        ok = await asyncio.wait_for(sim_hub.reconnect_role("camera"), CEILING_S)
    finally:
        del cam.disconnect      # the hub's teardown disconnects it again
    assert ok is False
    assert cam.connected is False, (
        "the replay went on to connect after the disconnect timed out")


async def test_the_gate_gives_up_within_its_attempts_when_the_reopen_hangs(
        sim_hub, monkeypatch):
    cam = sim_hub.devices["camera"]
    _hang_connect(cam)
    entered = []
    real = sim_hub.reconnect_role

    async def spy(role):
        entered.append(role)
        return await real(role)

    monkeypatch.setattr(sim_hub, "reconnect_role", spy)
    eng = _gate_engine(sim_hub, retries=2)
    started = time.monotonic()

    with pytest.raises(SafetyAbort,
                       match="camera dropped out and did not come back "
                             "after 2 reconnect attempts"):
        await asyncio.wait_for(eng._reconnect_gate(), CEILING_S)

    assert entered == ["camera", "camera"]
    assert time.monotonic() - started < 5.0


async def test_a_hung_reopen_in_a_run_ends_as_an_unhealable_drop_does(
        sim_hub, resume_on, monkeypatch):
    """The camera drops at the third frame boundary and its reopen never
    returns: the run ends `aborted` / `unsafe` with two frames, and the abort's
    wind-down parks the mount, the same as a drop whose reopen raises."""
    cam = sim_hub.devices["camera"]
    eng = SequenceEngine(sim_hub)
    real_tick = eng._frame_alerts_tick
    ticks = {"n": 0}

    async def drop_at_the_third_boundary():
        ticks["n"] += 1
        if ticks["n"] == 3:
            _hang_connect(cam)
        return await real_tick()

    monkeypatch.setattr(eng, "_frame_alerts_tick", drop_at_the_third_boundary)

    eng.start(_light_plan())
    task = eng._task
    try:
        finished, _pending = await asyncio.wait({task}, timeout=RUN_CEILING_S)
    finally:
        if not task.done():
            await eng.abort()
            await asyncio.wait({task}, timeout=RUN_CEILING_S)
    assert finished, f"the run did not end: {eng.state}"

    assert (eng.state.get("state"), eng.state.get("end_reason"),
            eng._frames_done) == ("aborted", "unsafe", 2), eng.state
    assert await sim_hub.devices["telescope"].is_parked() is True


async def test_a_reopen_that_returns_in_time_is_unchanged(sim_hub, monkeypatch):
    # The control is about a healthy reopen being reported True, not about how
    # fast a loaded runner is: the bound is far above the 0.05 s connect.
    monkeypatch.setattr(hub_module, "RECONNECT_ATTEMPT_TIMEOUT_S", 5.0,
                        raising=False)
    cam = sim_hub.devices["camera"]
    real_connect = cam.connect
    cam.connected = False

    async def slow_but_takes():
        await asyncio.sleep(0.05)
        await real_connect()

    cam.connect = slow_but_takes

    ok = await asyncio.wait_for(sim_hub.reconnect_role("camera"), CEILING_S)

    assert ok is True
    assert cam.connected is True


async def test_a_stop_during_a_hung_reopen_is_not_a_failed_attempt(
        sim_hub, monkeypatch):
    """An operator stop cancels the task that awaits the reopen. That is not a
    timeout: the cancellation passes through `reconnect_role`, which does not
    answer False for it, and the status hold is released on the way out."""
    monkeypatch.setattr(hub_module, "RECONNECT_ATTEMPT_TIMEOUT_S", 60.0,
                        raising=False)
    cam = sim_hub.devices["camera"]
    cam.connected = False
    entered = asyncio.Event()

    async def connect_that_never_returns():
        entered.set()
        await asyncio.Event().wait()

    cam.connect = connect_that_never_returns
    task = asyncio.create_task(sim_hub.reconnect_role("camera"))
    try:
        await asyncio.wait_for(entered.wait(), CEILING_S)
        task.cancel()
        done, _pending = await asyncio.wait({task}, timeout=CEILING_S)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=CEILING_S)

    assert done, "the cancelled reopen did not end"
    assert task.cancelled(), (
        "the stop was turned into an answer: "
        f"{task.result() if not task.cancelled() else None!r}")
    assert sim_hub._status_read_held_off("camera") is False
    assert "camera" not in sim_hub._reconnecting


async def test_the_bound_is_its_own_constant():
    """Test 967 patches the status hold to 0.2 s and leaves a reconnect hung on
    purpose; an attempt bound that borrowed the hold's number would change what
    it means. An alias to the hold and the literal 30.0 are the same value at
    run time, so the declaration itself is read."""
    assert hub_module.RECONNECT_ATTEMPT_TIMEOUT_S == 30.0
    text = Path(hub_module.__file__).read_text(encoding="utf-8")
    declaration = r"^RECONNECT_ATTEMPT_TIMEOUT_S\s*(:[^=\n]+)?=\s*30\.0(?![\w.])"
    assert re.search(declaration, text, re.M), (
        "the attempt bound must be declared as its own number, not an alias")
