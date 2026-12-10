# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 19 package C: four small defects the rig's night logs showed.

#1462  After ``POST /api/mount/goto`` answered 200 the status frame could read
       ``slewing`` false (and the old position) for seconds, because the driver
       says "slewing" only after the goto task's own first serial commands. The
       goto task's lifetime now rides ``mount.slewing``.
#1469  The status frame dropped the whole filter-wheel block with a
       ``DeviceError`` one second after a commanded wheel move. A wheel that
       refuses its position read while a move it was told to make is in flight
       is answered as ``moving`` at the slot the last poll read, and when a
       block is dropped the line carries the ``DeviceError``'s message.
#1446  The AM5's ``eN`` replies take the INDIGO driver's words, marked as that
       driver's reading, and an ``e12`` sync refusal says where the limit lies.
#1447  ``device_fingerprint.json`` is not rewritten when its content is
       unchanged.

Mutants (each shown KILLED by the tool, ``scratchpad/w19c/mutants_*.json``):

* M1 "the goto task is not remembered": ``plain_goto_in_flight`` answers False.
* M2 "the route does not note its goto": ``note_plain_goto`` is not called.
* M3 "the wheel block is still dropped": the ``DeviceError`` arm of the
  position read never catches.
* M4 "no message in the dropped-block line": ``detail`` is not passed.
* M5 "a move is not tracked": ``set_position`` does not count itself.
* M6 "a wheel nobody moved is called turning": ``move_in_progress`` is ignored.
* M7 "e12 keeps the generic words": the ``e12`` sync branch is skipped.
* M8 "e3 keeps the generic words": the table has no ``e3``.
* M9 "an unchanged file is rewritten": the comparison with the file is gone.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
from _simhub import sim_hub  # noqa: F401  (fixture import)
from astrodeck.devices import fingerprint
from astrodeck.devices.backends import zwo_am5 as am5
from astrodeck.devices.base import DeviceError, FilterWheel
from astrodeck.devices.sim import SimFilterWheel


# ------------------------------------------------------------------- #1462

async def test_the_status_says_slewing_while_an_accepted_goto_runs(sim_hub):
    """The driver reads idle (it has been sent nothing yet), a plain goto the
    route accepted is still running: ``mount.slewing`` is True, and goes back
    to the driver's answer the moment the task ends."""
    hub = sim_hub
    tel = hub.devices["telescope"]
    assert await tel.is_slewing() is False
    gate = asyncio.Event()

    async def goto_waiting_for_its_first_command():
        await gate.wait()

    task = asyncio.create_task(goto_waiting_for_its_first_command())
    try:
        hub.note_plain_goto(task)
        out = await hub.poll_status()
        assert out["mount"]["slewing"] is True

        gate.set()
        await task
        out = await hub.poll_status()
        assert out["mount"]["slewing"] is False
    finally:
        gate.set()
        hub.note_plain_goto(None)
        await asyncio.gather(task, return_exceptions=True)


async def test_a_goto_cancelled_before_it_ran_does_not_leave_slewing_set(
        sim_hub):
    """Park supersedes a goto by cancelling its task, which may not have taken
    its first step: nothing in it runs to clear a flag. The status reads the
    task, so it clears itself (a control: green with or without the fix)."""
    hub = sim_hub

    async def never_started():
        await asyncio.sleep(3600)

    task = asyncio.create_task(never_started())
    hub.note_plain_goto(task)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    out = await hub.poll_status()
    assert out["mount"]["slewing"] is False


def test_the_goto_route_notes_its_task_from_the_200(monkeypatch):
    """Through the route: after the 200, with the driver not yet slewing, the
    hub reports a goto in flight, and it ends with the task."""
    hub = app_module.hub
    release = asyncio.Event()
    state = {"slewing": False, "slew_seen": 0}

    class Tel:
        connected = True
        name = "fake mount"
        position_known = True

        async def is_parked(self):
            return False

        async def unpark(self):
            pass

        async def set_tracking(self, on):
            pass

        async def is_slewing(self):
            return state["slewing"]

        async def slew(self, ra, dec):
            state["slew_seen"] += 1
            await release.wait()

    tel = Tel()

    async def frame(_tel, ra, dec, jnow=None):
        return ra, dec

    monkeypatch.setattr(hub, "require", lambda role: tel)
    monkeypatch.setattr(hub, "to_mount_frame", frame)
    monkeypatch.setattr(hub, "_check_solar", lambda ra, dec, **kw: None,
                        raising=False)
    monkeypatch.setattr(hub, "_plain_goto_task", None)
    app = app_module.create_app()
    try:
        with TestClient(app) as client:
            r = client.post("/api/mount/goto",
                            json={"ra_hours": 10.0, "dec_deg": 40.0,
                                  "center": False, "force": True})
            assert r.status_code == 200, r.text
            assert state["slewing"] is False      # the driver has said nothing
            assert hub.plain_goto_in_flight() is True

            async def finish():
                release.set()
                await asyncio.wait_for(
                    asyncio.shield(hub._busy["goto"]), 5.0)

            client.portal.call(finish)
            assert state["slew_seen"] == 1
            assert hub.plain_goto_in_flight() is False
    finally:
        for name, task in list(hub._busy.items()):
            if task is not None and not task.done():
                task.cancel()
            hub._busy.pop(name, None)
        hub._plain_goto_task = None


# ------------------------------------------------------------------- #1469

class GatedWheel(SimFilterWheel):
    """A sim wheel whose move waits on a gate and whose position read can be
    made to refuse, as the rig's did one second after a commanded move."""

    def __init__(self, rig):
        super().__init__(rig)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.refuse: str | None = None

    async def get_position(self) -> int:
        if self.refuse is not None:
            raise DeviceError(self.refuse)
        return await super().get_position()

    async def set_position(self, slot: int) -> None:
        self.entered.set()
        await self.release.wait()
        self.rig.filter_slot = slot


def _wheel(hub) -> GatedWheel:
    wheel = GatedWheel(hub.devices["filterwheel"].rig)
    wheel.connected = True
    hub.devices["filterwheel"] = wheel
    return wheel


async def test_a_wheel_that_refuses_its_read_mid_move_is_answered_as_moving(
        sim_hub, bus_lines):
    hub = sim_hub
    wheel = _wheel(hub)
    first = await hub.poll_status()
    slot = first["filterwheel"]["position"]

    mover = asyncio.create_task(wheel.set_position((slot + 2) % 8))
    try:
        await wheel.entered.wait()
        wheel.refuse = "the wheel does not answer while it turns"
        out = await hub.poll_status()
    finally:
        wheel.release.set()
        await mover

    block = out["filterwheel"]
    assert block["moving"] is True
    assert block["position"] == slot
    assert block["names"] == first["filterwheel"]["names"]
    assert not [m for _, m, _ in bus_lines if "filter-wheel block" in m], (
        bus_lines)


async def test_a_wheel_nobody_moved_that_refuses_is_dropped_with_its_message(
        sim_hub, bus_lines):
    """No move was commanded, so the refusal is a fault: the block is off the
    frame, as before, and the line now says what the wheel said."""
    hub = sim_hub
    wheel = _wheel(hub)
    await hub.poll_status()
    wheel.refuse = "wheel reply timed out after 2 s"

    out = await hub.poll_status()

    assert "filterwheel" not in out
    said = [m for lvl, m, _ in bus_lines
            if lvl == "warning" and "filter-wheel block" in m]
    assert len(said) == 1, bus_lines
    assert "DeviceError" in said[0]
    assert "wheel reply timed out after 2 s" in said[0]


async def test_a_refusal_long_after_the_move_is_a_fault_not_a_turn(sim_hub):
    """The grace after a move is bounded: a wheel that still refuses well
    after its last move ended is not reported as turning (a control)."""
    hub = sim_hub
    wheel = _wheel(hub)
    await hub.poll_status()
    wheel.release.set()
    await wheel.set_position(3)
    wheel._last_move_end = time.monotonic() - 60.0
    wheel.refuse = "gone"

    out = await hub.poll_status()

    assert "filterwheel" not in out


async def test_every_filter_wheel_class_tracks_its_moves():
    """The tracking is installed on the class as it is defined, so a backend
    written later is covered without its call sites knowing."""

    class Another(FilterWheel):
        async def connect(self): ...
        async def disconnect(self): ...
        async def get_position(self) -> int:
            return 0

        async def set_position(self, slot: int) -> None:
            await asyncio.sleep(0)

    wheel = Another("another")
    assert wheel.move_in_progress() is False
    await wheel.set_position(1)
    assert wheel.move_in_progress() is True       # inside the grace


# ------------------------------------------------------------------- #1446

def test_e3_takes_the_indigo_words_and_says_where_it_was_seen():
    reason = am5._goto_refusal_reason("e3")
    assert "INDIGO" in reason
    assert "not initialized" in reason
    assert reason != am5.GOTO_UNKNOWN_REFUSAL_REASON
    assert not any(ch.isdigit() for ch in reason), reason
    assert "INDIGO" in am5._goto_refusal_words("e3")


@pytest.mark.parametrize("code", [f"e{n}" for n in range(1, 14)])
def test_every_code_of_the_indigo_table_has_words(code):
    assert am5._goto_refusal_reason(code) != am5.GOTO_UNKNOWN_REFUSAL_REASON
    assert not any(ch.isdigit() for ch in am5._goto_refusal_reason(code))


def test_a_code_outside_the_table_keeps_the_generic_words():
    assert (am5._goto_refusal_reason("e99")
            == am5.GOTO_UNKNOWN_REFUSAL_REASON)


async def test_an_e12_sync_refusal_names_the_limit_and_the_cure():
    tel = am5.ZwoAm5Telescope.__new__(am5.ZwoAm5Telescope)
    tel.name = "Mount"

    refused = await tel._sync_refused("e12", 6.8)

    assert refused.code == "e12"
    assert refused.reason == am5.SYNC_E12_REASON
    assert "between 3.9 and 6.7 degrees" in refused.reason
    assert "INDIGO" in refused.reason
    assert "polar alignment" in refused.reason
    assert "no meaning is known" not in str(refused)


async def test_an_unknown_sync_code_still_says_no_meaning_is_known():
    tel = am5.ZwoAm5Telescope.__new__(am5.ZwoAm5Telescope)
    tel.name = "Mount"

    refused = await tel._sync_refused("e99", None)

    assert "no meaning is known" in refused.reason


# ------------------------------------------------------------------- #1447

FIELDS = dict(focuser_position=1234, filter_slot=2, ra_hours=5.5, dec_deg=10.0,
              parked=True, tracking=False)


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
def writes(monkeypatch):
    """The payloads that reached the atomic writer."""
    seen: list[dict] = []
    real = fingerprint.write_json_atomic

    def spy(target, payload, **kwargs):
        seen.append(dict(payload))
        return real(target, payload, **kwargs)

    monkeypatch.setattr(fingerprint, "write_json_atomic", spy)
    return seen


def test_an_unchanged_fingerprint_is_not_rewritten(state_file, writes):
    for _ in range(5):
        fingerprint.record(**FIELDS)

    assert len(writes) == 1, writes
    assert json.loads(state_file.read_text(encoding="utf-8"))[
        "focuser_position"] == 1234


def test_a_changed_field_is_written(state_file, writes):
    fingerprint.record(**FIELDS)
    fingerprint.record(**{**FIELDS, "tracking": True})
    fingerprint.record(**{**FIELDS, "tracking": True})

    assert [w["tracking"] for w in writes] == [False, True]


def test_a_deleted_or_replaced_file_is_written_again(state_file, writes):
    fingerprint.record(**FIELDS)
    state_file.unlink()
    fingerprint.record(**FIELDS)
    state_file.write_text("{\"focuser_position\": 1}", encoding="utf-8")
    fingerprint.record(**FIELDS)

    assert len(writes) == 3, writes
    assert json.loads(state_file.read_text(encoding="utf-8"))[
        "focuser_position"] == 1234


def test_a_restart_that_finds_the_same_content_does_not_rewrite(
        state_file, writes):
    fingerprint.record(**FIELDS)
    fingerprint.reset_for_tests()           # a new process: the file survives
    fingerprint.record(**FIELDS)

    assert len(writes) == 1, writes

