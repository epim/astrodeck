# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The device fingerprint write is off the event loop, and says so (#1297, part 2).

The 2026-11-10 night log held eight "device fingerprint write took N s"
warnings (up to 10.2 s) and nobody could say whether the write had run on the
event loop. It had not: ``record_nowait`` stages the write and one background
writer thread does it (#884), and the status poll reaches ``record_nowait``
through ``asyncio.to_thread`` (#97). What was missing was the answer in the log
itself, so the warning now ends ``off the event loop`` or ``on the event
loop``, by whether the thread that ran the write was running an event loop.

The slow write is an Event the test holds, never a sleep. The loop's progress
is counted in ``await asyncio.sleep(0)`` turns, not seconds.

Mutants (each shown RED from a byte backup of ``fingerprint.py``):

* M1 "the write put back on the loop": ``record_nowait`` writes the file
  itself (``_write(*staged)``) instead of handing it to the writer thread.
* M2 "the thread is not named": the warning carries no thread clause.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from astrodeck.devices import fingerprint

#: Bound on every park, so a regression fails the case instead of hanging it.
PARK_S = 5.0

FIELDS = dict(focuser_position=1234, filter_slot=2, dec_deg=10.0,
              parked=False, tracking=True)


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "state" / "device_fingerprint.json"
    monkeypatch.setattr(fingerprint, "_PATH", path)
    monkeypatch.setattr(fingerprint, "FINGERPRINT_WRITE_INTERVAL_S", 0.0)
    fingerprint.reset_for_tests()
    yield path
    fingerprint.wait_idle(10.0)
    fingerprint.reset_for_tests()


@pytest.fixture
def stuck_write(state_file, monkeypatch):
    """A writer that parks on ``release`` before it writes, and says when it
    has entered and when it has finished."""
    entered, release, finished = (threading.Event() for _ in range(3))
    real_write = fingerprint.write_json_atomic

    def parked_write(target, payload, **kwargs):
        entered.set()
        release.wait(PARK_S)
        result = real_write(target, payload, **kwargs)
        finished.set()
        return result

    monkeypatch.setattr(fingerprint, "write_json_atomic", parked_write)
    try:
        yield entered, release, finished
    finally:
        release.set()


async def test_the_loop_keeps_running_while_the_write_is_in_flight(
        stuck_write):
    entered, release, finished = stuck_write
    ticks = 0

    async def other_work() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0)
            ticks += 1

    task = asyncio.create_task(other_work())
    try:
        fingerprint.record_nowait(ra_hours=1.0, **FIELDS)
        assert not finished.is_set(), (
            "record_nowait waited for the disk write: the write ran on the "
            "caller's thread, which here is the event loop")
        assert await asyncio.to_thread(entered.wait, PARK_S), (
            "premise: the writer thread started the write")
        before = ticks
        for _ in range(50):
            await asyncio.sleep(0)
        assert ticks >= before + 50, "the loop did not run other tasks"
        assert not finished.is_set(), "premise: the write is still stuck"
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert await asyncio.to_thread(fingerprint.wait_idle, PARK_S)


def test_two_writes_in_order_leave_the_second_on_disk(state_file, stuck_write):
    entered, release, finished = stuck_write
    fingerprint.record_nowait(ra_hours=1.0, **FIELDS)
    assert entered.wait(PARK_S), "premise: the first write is in flight"
    fingerprint.record_nowait(ra_hours=2.0, **FIELDS)
    release.set()
    assert fingerprint.wait_idle(PARK_S)
    assert json.loads(state_file.read_text(encoding="utf-8"))["ra_hours"] == 2.0


async def test_a_slow_write_on_the_writer_thread_says_it_was_off_the_loop(
        state_file, monkeypatch):
    monkeypatch.setattr(fingerprint, "FINGERPRINT_SLOW_WRITE_S", 0.0)
    fingerprint.record_nowait(ra_hours=1.0, **FIELDS)
    assert await asyncio.to_thread(fingerprint.wait_idle, PARK_S)
    notice = fingerprint.take_slow_write_notice()
    assert notice is not None
    assert notice.startswith("device fingerprint write took ")
    assert notice.endswith("(device_fingerprint.json), off the event loop"), notice


async def test_a_write_in_a_worker_thread_says_it_was_off_the_loop(
        state_file, monkeypatch):
    monkeypatch.setattr(fingerprint, "FINGERPRINT_SLOW_WRITE_S", 0.0)
    await asyncio.to_thread(fingerprint.record, ra_hours=1.0, **FIELDS)
    notice = fingerprint.take_slow_write_notice()
    assert notice is not None and notice.endswith(", off the event loop"), notice


async def test_a_write_made_on_the_loop_says_so(state_file, monkeypatch):
    """The loop thread calling the waiting ``record`` is the case the
    issue feared; the warning must be able to say it."""
    monkeypatch.setattr(fingerprint, "FINGERPRINT_SLOW_WRITE_S", 0.0)
    fingerprint.record(ra_hours=1.0, **FIELDS)
    notice = fingerprint.take_slow_write_notice()
    assert notice is not None
    assert notice.endswith("(device_fingerprint.json), on the event loop"), notice


async def test_a_failed_write_says_which_thread_too(state_file, monkeypatch):
    monkeypatch.setattr(fingerprint, "FINGERPRINT_SLOW_WRITE_S", 0.0)

    def failing_write(target, payload, **kwargs):
        raise OSError("disk gone")

    monkeypatch.setattr(fingerprint, "write_json_atomic", failing_write)
    fingerprint.record_nowait(ra_hours=1.0, **FIELDS)
    assert await asyncio.to_thread(fingerprint.wait_idle, PARK_S)
    notice = fingerprint.take_slow_write_notice()
    assert notice is not None
    assert notice.startswith("device fingerprint write failed after ")
    assert notice.endswith(", off the event loop"), notice
