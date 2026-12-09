# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""POST /api/mount/home writes "mount homed" only when the position is known
AFTER the home (#725, #133's second finding; wave 15 integration of WP-103;
reworked by #1464).

After an AM5 reset the mount reports its home position, pointing at the pole,
wherever the tube really is. The route's success line used to follow the
driver's warning unconditionally (a night log that said the mount was homed
beside a line saying it may not have moved), then #886 refused to SEND a home
while the position was unknown, because the AM5's ``:hP#`` is a goto to the
MODEL's home.

#1464 (the owner's decision of 2026-12-09) reverses that: the AM5's Home is its own
``:hC#`` and its home sensor, so Home IS the recovery for an unknown position
and the route no longer refuses it, here or under the motion lock. What keeps
the line honest is now read AFTER the home: a driver whose home proved the
position (the AM5 saw ``H``) reads known and the line is written; a home that
returned without proving it (no ``H``) writes none. park and goto keep their
gates (test_886_one_position_gate.py, test_1464_am5_home_sensor.py).

A real ``create_app()`` and TestClient over a fake telescope, as
test_mount_routes_retire_solved_pointing.py does for the same routes.

Named mutants, each run from a byte backup of ``api/app.py`` and restored
byte-identically (sha256 compared, the mutant text grepped absent). The failing
assertion is quoted:

* "never logs" -- the ``bus.log("info", "mount homed", "mount")`` line deleted:
  ``test_a_mount_whose_position_is_known_is_logged_as_homed``,
  ``AssertionError: a known-position home wrote no 'mount homed' line: []``.
* "always logs" -- the ``if position_known_for_motion(hub, t):`` guard on the
  line removed (#1464): ``test_a_mount_whose_position_is_unknown_is_homed_
  but_not_logged_as_homed``.
"""
from __future__ import annotations

import time

import pytest
from starlette.testclient import TestClient

import astrodeck.api.app as app_module
from astrodeck.auth import (principal_for_role, reset_active_provider,
                            set_active_provider)

from test_api_mount import FakeAuthProvider  # rootdir-relative


@pytest.fixture
def client():
    app = app_module.create_app()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _operator():
    set_active_provider(FakeAuthProvider(principal_for_role("operator")))
    yield
    reset_active_provider()


class _Tel:
    connected = True
    can_find_home = True

    def __init__(self, **flags):
        self.did: list[str] = []
        for k, v in flags.items():
            setattr(self, k, v)

    async def find_home(self) -> None:
        self.did.append("home")


def _home(client, monkeypatch, tel) -> None:
    """POST the route, then wait (against a wall-clock deadline, #669) for the
    spawned task to finish, so the line that follows the device call has either
    been written or never will be."""
    hub = app_module.hub
    monkeypatch.setattr(hub, "require", lambda role: tel)
    r = client.post("/api/mount/home")
    assert r.status_code == 200, r.text
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        task = hub._busy.get("goto")
        if tel.did and (task is None or task.done()):
            return
        time.sleep(0.01)
    raise AssertionError(f"the home never finished: {tel.did}")


def _homed(bus_lines) -> list[tuple[str, str, str]]:
    return [ln for ln in bus_lines if ln[1] == "mount homed"]


def test_a_mount_whose_position_is_known_is_logged_as_homed(
        client, monkeypatch, bus_lines):
    """CONTROL. A driver that says its position is known, and one that says
    nothing at all (every backend but the AM5 has no such flag), keep the line
    the night log has always had."""
    for tel in (_Tel(position_known=True), _Tel()):
        bus_lines.clear()
        _home(client, monkeypatch, tel)
        assert len(_homed(bus_lines)) == 1, (
            f"a known-position home wrote no 'mount homed' line: {bus_lines}")


def test_a_mount_whose_position_is_unknown_is_homed_but_not_logged_as_homed(
        client, monkeypatch, bus_lines):
    """#1464. Was #886's 409 ``position_unknown``. The home is SENT from an
    unknown position (it is the recovery), and a driver that returns with the
    position still unknown (the AM5 saw no ``H``) gets no "mount homed"."""
    tel = _Tel(position_known=False)

    _home(client, monkeypatch, tel)
    time.sleep(0.2)     # the line, had there been one, has been written

    assert tel.did == ["home"], tel.did
    assert _homed(bus_lines) == [], _homed(bus_lines)


def test_a_home_that_proves_the_position_is_logged_as_homed(
        client, monkeypatch, bus_lines):
    """#1464. The other half: a driver whose home cleared the latch (the AM5
    saw ``H``) reads known afterwards and the line is written."""
    class _Proves(_Tel):
        async def find_home(self) -> None:
            self.did.append("home")
            self.position_known = True

    tel = _Proves(position_known=False)

    _home(client, monkeypatch, tel)
    time.sleep(0.2)

    assert len(_homed(bus_lines)) == 1, bus_lines


class _LostWhileQueued(_Tel):
    """A driver whose position turns unknown after the route's gate answered
    and before the spawned home runs (an AM5 link reopen that reads the home
    pole while the home waits for the motion lock)."""

    position_known = True


def test_a_position_lost_while_the_home_waits_still_sends_the_home(
        client, monkeypatch, bus_lines):
    """#1464. Was #886's gate at the seam. The latch was set before the home's
    turn at the motion lock: the home is still sent (it is the recovery), no
    "homed" line (the position is unknown afterwards), and no "Nothing was
    moved" warning."""
    hub = app_module.hub
    tel = _LostWhileQueued()
    calls = {"n": 0}

    def require(role):
        calls["n"] += 1
        if calls["n"] >= 2:          # the spawned task's own require
            tel.position_known = False
        return tel
    monkeypatch.setattr(hub, "require", require)

    r = client.post("/api/mount/home")
    assert r.status_code == 200, r.text
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        task = hub._busy.get("goto")
        if calls["n"] >= 2 and (task is None or task.done()):
            break
        time.sleep(0.01)
    else:
        raise AssertionError("the home task never ran")

    assert tel.did == ["home"], f"the home was not sent: {tel.did}"
    assert _homed(bus_lines) == [], _homed(bus_lines)
    assert [m for _l, m, _s in bus_lines
            if m.endswith("Nothing was moved (home)")] == [], bus_lines
