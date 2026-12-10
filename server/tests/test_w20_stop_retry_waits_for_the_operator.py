# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The engine's tracking-stop retries wait out an operator's alignment or slew
(#1474).

`_idle_stop_asks_again` (the idle stop's retries) and `_quiet_stop_retry` (the
position-unknown stop's) ask the mount ``set_tracking(False)`` once a minute on
a task of their own. Nothing told them an operator's polar alignment or goto
was on the mount, so a retry could land between two points of the alignment and
on the AM5 a second command on the wire has produced e3 (#1446). Now an ask is
skipped while the hub's ``polar`` or ``goto`` lane is live, said once, and made
once the lane clears. A skipped ask is not a given-up one, and not a counted
one.

No real-time bound and no count that depends on speed: "nothing asked" over
many retry periods, then "asked" once the lane is gone.

Coordinates are made up; none is printed.
"""
from __future__ import annotations

import asyncio

import pytest

import astrodeck.sequence.engine as engine_mod
from astrodeck.config import SafetyConfig
from astrodeck.sequence.engine import SequenceEngine

from test_engine_safety import sim_hub, temp_store, wait_for  # noqa: F401


class _Stuck:
    """The simulator mount's tracking calls replaced: a stop that never takes,
    every ask recorded."""

    def __init__(self, tel, monkeypatch):
        self.asks = 0

        async def set_tracking(on):
            if not on:
                self.asks += 1

        async def get_tracking():
            return True

        monkeypatch.setattr(tel, "set_tracking", set_tracking)
        monkeypatch.setattr(tel, "get_tracking", get_tracking)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(engine_mod, "IDLE_STOP_RETRY_S", 0.01)
    monkeypatch.setattr(engine_mod, "TRACKING_CONFIRM_S", 0.0)


def _lanes(hub, monkeypatch) -> list[str]:
    live: list[str] = []
    monkeypatch.setattr(hub, "busy_lanes", lambda: list(live))
    return live


async def _quiet(n: float = 0.15) -> None:
    await asyncio.sleep(n)


@pytest.mark.parametrize("lane", ["polar", "goto"])
async def test_the_idle_stop_retry_waits_while_an_operator_has_the_mount(
        sim_hub, temp_store, monkeypatch, quick, lane):
    """MUTANT S1 "the retry ignores the operator" (the
    ``if self._operator_holds_the_mount():`` branch in `_idle_stop_asks_again`
    made ``if False:``): RED -
        AssertionError: the stop was sent during the operator's alignment
    """
    temp_store.set_safety(SafetyConfig(enabled=False))
    stuck = _Stuck(sim_hub.devices["telescope"], monkeypatch)
    live = _lanes(sim_hub, monkeypatch)
    live.append(lane)
    e = SequenceEngine(sim_hub)
    task = asyncio.create_task(e._idle_stop_asks_again(e._idle_stop_epoch))
    try:
        await _quiet()
        assert stuck.asks == 0, "the stop was sent during the operator's alignment"
        live.clear()
        assert await wait_for(lambda: stuck.asks >= 1, timeout=5), (
            "the stop was never asked once the operator was done")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_another_lane_does_not_hold_the_retry(
        sim_hub, temp_store, monkeypatch, quick):
    """CONTROL: only the operator's mount lanes hold the retry. A solve or an
    autofocus on the hub does not.

    MUTANT S2 "any lane holds it" (``n in OPERATOR_MOUNT_LANES`` in
    `_operator_holds_the_mount` made ``True``): RED -
        AssertionError: a lane that is not the operator's mount work held the stop
    """
    temp_store.set_safety(SafetyConfig(enabled=False))
    stuck = _Stuck(sim_hub.devices["telescope"], monkeypatch)
    live = _lanes(sim_hub, monkeypatch)
    live.extend(["solve", "autofocus"])
    e = SequenceEngine(sim_hub)
    task = asyncio.create_task(e._idle_stop_asks_again(e._idle_stop_epoch))
    try:
        assert await wait_for(lambda: stuck.asks >= 1, timeout=5), (
            "a lane that is not the operator's mount work held the stop")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_position_unknown_retry_waits_and_does_not_spend_its_bound(
        sim_hub, temp_store, monkeypatch, quick):
    """`_quiet_stop_retry` is bounded (``POSITION_UNKNOWN_STOP_ASKS``): a skipped
    ask is not one of them, or an alignment longer than the bound would use the
    retries up without sending one.

    MUTANT S3 "a skipped ask is spent" (``while asks < POSITION_UNKNOWN_STOP_ASKS:``
    in `_quiet_stop_retry` made ``for _ in range(POSITION_UNKNOWN_STOP_ASKS):``): RED -
        AssertionError: the bound was spent while the operator held the mount
    """
    monkeypatch.setattr(engine_mod, "POSITION_UNKNOWN_STOP_ASKS", 2)
    temp_store.set_safety(SafetyConfig(enabled=False))
    tel = sim_hub.devices["telescope"]
    stuck = _Stuck(tel, monkeypatch)
    tel.mark_position_unknown("test")
    live = _lanes(sim_hub, monkeypatch)
    live.append("polar")
    e = SequenceEngine(sim_hub)
    task = asyncio.create_task(e._quiet_stop_retry(e._idle_stop_epoch))
    try:
        await _quiet(0.3)
        assert stuck.asks == 0, "the stop was sent during the operator's alignment"
        assert not task.done(), "the bound was spent while the operator held the mount"
        live.clear()
        assert await wait_for(task.done, timeout=5), "the retries never ended"
        assert stuck.asks == 2, stuck.asks
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
