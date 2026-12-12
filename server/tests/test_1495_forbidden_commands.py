# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1495 item 4: the AM5 transport refuses to write the commands that erase or
rewrite the mount's flash, WHOEVER asks.

``:NC#`` erases the mount's flash (site, limits, home offsets, park points);
``:SOa#`` / ``:SOf#`` write / clear its persisted home offsets; ``:hS#`` /
``:hF#`` are Meade's search-home-and-save pair. The check is at the lowest
write function (``SerialLink._raw_exchange``), so every door passes it: the
async exchange, ``request_sync`` (the pulse watchdog thread's door) and the
driver's own ``_request``.

Nothing in ``server/astrodeck`` sends any of the five (grep, 2026-12-12: the
2026-07-19 sweep that sent ``:hS#`` and ``:hF#`` was a one-off bench probe, not
code), so nothing legitimate is broken by this.

Named mutants (production edit that turns the named test red):

* M1 "guard removed" -- the ``lx200.check_sendable(cmd)`` line in
  ``SerialLink._raw_exchange`` deleted:
  ``test_no_door_writes_a_forbidden_command`` and
  ``test_the_driver_cannot_send_a_forbidden_command``.
* M2 "one command dropped" -- ``"SOa"`` removed from ``FORBIDDEN_COMMANDS``:
  ``test_no_door_writes_a_forbidden_command[SOa]`` and the list-pinning test.
* M3 "guard is exact-match only" -- ``startswith`` made ``==`` in
  ``check_sendable``: ``test_a_parameter_or_a_case_change_does_not_walk_past``.
* M4 "guard swallows a good command" -- ``"NC"`` widened to ``"N"`` in
  ``FORBIDDEN_COMMANDS``: ``test_ordinary_commands_still_go_out[NSC]`` (and the
  list-pinning test).
"""
from __future__ import annotations

import pytest

from astrodeck.devices import lx200
from astrodeck.devices.serial_link import SerialLink

from test_serial_link_sync import FakeSerial  # rootdir-relative

FORBIDDEN = ["NC", "SOa", "SOf", "hS", "hF"]


def _link() -> tuple[SerialLink, FakeSerial]:
    ser = FakeSerial()
    link = SerialLink("COM-TEST")
    link._ser = ser
    return link, ser


def test_the_forbidden_list_is_exactly_the_five_named_in_the_issue():
    assert sorted(lx200.FORBIDDEN_COMMANDS) == sorted(FORBIDDEN)


@pytest.mark.parametrize("cmd", FORBIDDEN)
async def test_no_door_writes_a_forbidden_command(cmd):
    """Every reply mode, the async door and the thread door: nothing is
    written, and the handle is never even touched."""
    link, ser = _link()
    for mode in ("hash", "ack", "none"):
        with pytest.raises(lx200.ForbiddenCommand) as ei:
            await link.request(cmd, reply=mode)
        assert f":{cmd}#" in str(ei.value)
        with pytest.raises(lx200.ForbiddenCommand):
            link.request_sync(cmd, reply=mode)
    assert ser.writes == [], ser.writes
    assert ser.resets == 0
    assert link.is_open, "a refusal is not a dead link"


@pytest.mark.parametrize("cmd", ["NC", "SOa", "SOf", "hS", "hF"])
def test_a_parameter_or_a_case_change_does_not_walk_past(cmd):
    for variant in (cmd + "1", cmd.lower(), cmd.upper(), f":{cmd}#",
                    " " + cmd):
        with pytest.raises(lx200.ForbiddenCommand):
            lx200.check_sendable(variant)


@pytest.mark.parametrize("cmd", [
    "GR", "GD", "GU", "GAT", "Gps", "Gh", "Gpa", "GVP", "Q", "Qn", "hP", "hC",
    "Spu", "Sp01", "Td", "Te", "MS", "CM", "NSC", "Mgn100", "R5", "SG+00:00"])
async def test_ordinary_commands_still_go_out(cmd):
    """The commands the driver really sends (and ``:NSC#``, which is a
    different command from ``:NC#``) are untouched."""
    link, ser = _link()
    ser.arm(b"1#")
    await link.request(cmd, reply="none")
    assert ser.writes == [f":{cmd}#".encode("ascii")]


async def test_the_driver_cannot_send_a_forbidden_command():
    """Through the driver's own ``_request`` (with its relink retry): the
    refusal is raised as it is, not treated as a link fault and retried."""
    import astrodeck.devices.backends.zwo_am5 as am5
    link, ser = _link()
    tel = am5.ZwoAm5Telescope(link)
    tel._connected = True
    for cmd in FORBIDDEN:
        with pytest.raises(lx200.ForbiddenCommand):
            await tel._request(cmd, reply="none")
    assert ser.writes == []


def test_nothing_in_the_driver_source_names_a_forbidden_command():
    """The sweep that sent ``:hS#``/``:hF#`` was a bench probe. If a future
    change adds a send site, this names it before the transport refuses it."""
    import pathlib
    import re
    root = pathlib.Path(am5_dir()).resolve()
    hits = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for bad in FORBIDDEN:
            if re.search(rf"""(_request|_get|_cmd_ack|request_sync|request)"""
                         rf"""\(\s*f?["']{bad}["']""", text):
                hits.append((path.name, bad))
    assert hits == [], hits


def am5_dir() -> str:
    import astrodeck
    import os
    return os.path.join(os.path.dirname(astrodeck.__file__), "devices")
