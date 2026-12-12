# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1495: ``POST /api/mount/set_park``, ``GET /api/mount/park_info`` and the
``can_set_park`` flag on the status frame.

Set park changes where EVERY park goes (the dawn park, the sun watchdog's park,
a roof close), so it takes BOTH ``control.mount`` and ``config.safety``: an
operator who may slew must not be able to move the pose the rig stows in. It is
refused (409, one warning line) while anything else owns the mount.

Named mutants (production edit that turns the named test red):

* M1 "operator may set park" -- the ``CAP_CONFIG_SAFETY`` dependency (and its
  ``@declare``) removed from the route:
  ``test_an_operator_who_may_slew_may_not_set_park`` and
  ``test_the_route_declares_both_capabilities_and_what_it_reaches``.
* M2 "route ignores a running sequence" -- the ``engine.running`` clause of
  ``_set_park_refusal_now`` removed: ``test_refused_while_anything_owns_the_mount[run]``.
* M3 "armed window ignored" -- the ``resume_expected_tonight`` clause removed:
  ``test_refused_while_anything_owns_the_mount[armed]``.
* M4 "a busy lane is fine" -- the ``lanes`` clause removed:
  ``test_refused_while_anything_owns_the_mount[autofocus]``.
* M5 "no refusal line" -- the ``bus.log("warning", ...)`` in ``_refuse``
  removed: ``test_a_refusal_writes_exactly_one_warning_and_touches_nothing`` and
  every case of ``test_refused_while_anything_owns_the_mount``.
* M6 "success line carries the table" -- the raw table interpolated into the
  info line: ``test_success_writes_one_info_line_without_the_pose``.
* M7 "viewer sees the table" -- the ``view.site_derived`` redaction removed:
  ``test_park_info_withholds_the_table_from_a_viewer``.
* M8 "status drops the flag" -- ``can_set_park`` removed from
  ``Hub.poll_status``: ``test_the_status_frame_carries_can_set_park``.
* M9 "no capability gate" -- the ``can_set_park`` check removed from the route:
  ``test_a_mount_that_cannot_store_a_park_is_a_400``.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
from astrodeck.auth import (CAP_CONFIG_SAFETY, CAP_CONTROL_MOUNT,
                            CAP_VIEW_STATUS, principal_for_role,
                            reset_active_provider, set_active_provider)
from astrodeck.auth.rbac import CAP_ATTR, REACHES_ATTR
from astrodeck.devices.base import DeviceError, SetParkRefused

from test_api_mount import FakeAuthProvider  # rootdir-relative

#: Fictional motor counts; must never reach a log line.
TABLE = "1:[0,default,0,-1920000]"


@pytest.fixture(autouse=True)
def _reset_provider_after():
    yield
    reset_active_provider()


@pytest.fixture
def client():
    app = app_module.create_app()
    with TestClient(app) as c:
        yield c


def _as(role: str) -> None:
    set_active_provider(FakeAuthProvider(principal_for_role(role)))


class _Tel:
    connected = True
    name = "Fictional Mount"
    can_set_park = True

    def __init__(self, *, result=None, raises=None):
        self.did: list[str] = []
        self._result = result or {
            "status": "stored", "code": "1",
            "message": "Park position stored by the mount.",
            "tracking_stopped": True,
            "readback": {"raw": TABLE, "parsed": None, "verified": False,
                         "note": "unverified"}}
        self._raises = raises

    async def set_park_here(self) -> dict:
        self.did.append("set_park_here")
        if self._raises:
            raise self._raises
        return self._result

    async def park_info(self) -> dict:
        self.did.append("park_info")
        return {"homed": True, "homed_raw": "1", "park_state": 0,
                "park_table_raw": TABLE,
                "park_table": {"count": 1, "records": [
                    {"id": 0, "name": "default", "ra_counts": 0,
                     "dec_counts": -1920000}]}}


def _use(monkeypatch, tel) -> None:
    monkeypatch.setattr(app_module.hub, "require", lambda role: tel)
    # Nothing armed, nothing running: the clean slate every test starts from.
    monkeypatch.setattr(app_module, "resume_expected_tonight",
                        lambda hub: None)


class _Live:
    """A task (or run) whose ``done()`` is False."""

    def done(self) -> bool:
        return False


def _warnings(bus_lines) -> list[str]:
    return [m for (lvl, m, _s) in bus_lines if lvl == "warning"]


def _infos(bus_lines) -> list[str]:
    return [m for (lvl, m, _s) in bus_lines if lvl == "info"]


# ------------------------------------------------------- the capability wall


def test_the_route_declares_both_capabilities_and_what_it_reaches():
    app = app_module.create_app()
    route = next(r for r in app.routes
                 if getattr(r, "path", None) == "/api/mount/set_park")
    assert "POST" in route.methods
    assert getattr(route.endpoint, CAP_ATTR) == {CAP_CONTROL_MOUNT,
                                                 CAP_CONFIG_SAFETY}
    assert getattr(route.endpoint, REACHES_ATTR) == {
        "Telescope.set_park_here", "Telescope.set_tracking"}


def test_an_operator_who_may_slew_may_not_set_park(client, monkeypatch):
    tel = _Tel()
    _use(monkeypatch, tel)
    _as("operator")
    r = client.post("/api/mount/set_park")
    assert r.status_code == 403, r.text
    assert tel.did == []


def test_a_viewer_may_not_set_park(client, monkeypatch):
    tel = _Tel()
    _use(monkeypatch, tel)
    _as("viewer")
    assert client.post("/api/mount/set_park").status_code == 403
    assert tel.did == []


def test_an_admin_sets_the_park_and_gets_what_the_mount_said(
        client, monkeypatch, bus_lines):
    tel = _Tel()
    _use(monkeypatch, tel)
    _as("admin")
    r = client.post("/api/mount/set_park")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["status"] == "stored"
    assert body["message"] == "Park position stored by the mount."
    assert body["readback"]["raw"] == TABLE      # the caller gets the table
    assert tel.did == ["set_park_here"]


# ------------------------------------------------------------ the night log


def test_success_writes_one_info_line_without_the_pose(
        client, monkeypatch, bus_lines):
    _use(monkeypatch, _Tel())
    _as("admin")
    assert client.post("/api/mount/set_park").status_code == 200
    info = [m for m in _infos(bus_lines) if "park position" in m]
    assert info == ["mount park position set: the mount's stored park "
                    "position was replaced by its current pose"], bus_lines
    assert _warnings(bus_lines) == []
    for _l, m, _s in bus_lines:
        assert "1920000" not in m and TABLE not in m, m


def test_an_already_stored_pose_is_logged_as_unchanged(
        client, monkeypatch, bus_lines):
    _use(monkeypatch, _Tel(result={
        "status": "already_stored", "code": "2", "message": "m",
        "tracking_stopped": False,
        "readback": {"raw": None, "parsed": None, "verified": False,
                     "note": "n"}}))
    _as("admin")
    assert client.post("/api/mount/set_park").status_code == 200
    assert [m for m in _infos(bus_lines) if "park position" in m] == [
        "mount park position unchanged: the mount already held its current "
        "pose as its park position"]


@pytest.mark.parametrize("what", [
    "run", "paused_run", "recovering", "armed", "autofocus", "goto_lane",
    "looping", "polar", "plain_goto", "motion_lock", "roof"])
def test_refused_while_anything_owns_the_mount(
        client, monkeypatch, bus_lines, what):
    """409 with the reason in ``detail.detail``, one warning, and the driver is
    never asked."""
    tel = _Tel()
    _use(monkeypatch, tel)
    _as("admin")
    hub, eng = app_module.hub, app_module.engine
    if what in ("run", "paused_run"):
        monkeypatch.setattr(eng, "_task", _Live())
        if what == "paused_run":
            monkeypatch.setattr(eng, "_paused", asyncio.Event())
    elif what == "recovering":
        monkeypatch.setattr(type(app_module.resume_arm), "recovering",
                            property(lambda self: True))
    elif what == "armed":
        monkeypatch.setattr(app_module, "resume_expected_tonight",
                            lambda hub: object())
    elif what in ("autofocus", "goto_lane"):
        monkeypatch.setitem(hub._busy,
                            "autofocus" if what == "autofocus" else "goto",
                            _Live())
    elif what == "looping":
        monkeypatch.setattr(type(hub), "looping", property(lambda self: True))
    elif what == "polar":
        monkeypatch.setattr(type(hub.polar), "running",
                            property(lambda self: True))
    elif what == "plain_goto":
        monkeypatch.setattr(hub, "plain_goto_in_flight", lambda: True)
    elif what == "motion_lock":
        monkeypatch.setattr(hub, "_motion_lock", _LockedLock())
    elif what == "roof":
        monkeypatch.setitem(hub._busy, "dome", _Live())

    r = client.post("/api/mount/set_park")

    assert r.status_code == 409, (what, r.status_code, r.text)
    detail = r.json()["detail"]
    assert detail["code"] == "set_park_refused"
    assert detail["detail"], detail
    assert tel.did == [], "the driver is never asked"
    assert len(_warnings(bus_lines)) == 1, bus_lines
    assert _warnings(bus_lines)[0] == f"set park refused: {detail['detail']}"
    assert _infos(bus_lines) == []


class _LockedLock:
    def locked(self) -> bool:
        return True


def test_a_refusal_writes_exactly_one_warning_and_touches_nothing(
        client, monkeypatch, bus_lines):
    tel = _Tel(raises=SetParkRefused(
        "ZWO AM5: park position not set: the mount has not been homed since "
        "it was powered; press Home first",
        reason="the mount has not been homed since it was powered; press "
               "Home first"))
    _use(monkeypatch, tel)
    _as("admin")
    r = client.post("/api/mount/set_park")
    assert r.status_code == 409
    assert r.json()["detail"] == {
        "detail": "the mount has not been homed since it was powered; press "
                  "Home first", "code": "set_park_refused"}
    assert _warnings(bus_lines) == [
        "set park refused: the mount has not been homed since it was "
        "powered; press Home first"]
    assert _infos(bus_lines) == []


def test_a_dead_link_is_a_409_with_one_warning_and_no_success_line(
        client, monkeypatch, bus_lines):
    _use(monkeypatch, _Tel(raises=DeviceError(
        "ZWO AM5: the mount did not answer :Sp01#, so it is NOT known "
        "whether the park position was stored")))
    _as("admin")
    r = client.post("/api/mount/set_park")
    assert r.status_code == 409
    assert "NOT known whether" in r.json()["detail"]
    assert len(_warnings(bus_lines)) == 1
    assert _infos(bus_lines) == []


def test_a_mount_that_cannot_store_a_park_is_a_400(client, monkeypatch):
    tel = _Tel()
    tel.can_set_park = False
    _use(monkeypatch, tel)
    _as("admin")
    r = client.post("/api/mount/set_park")
    assert r.status_code == 400, r.text
    assert tel.did == []


# --------------------------------------------------------------- park_info


def test_park_info_needs_only_view_status_and_moves_nothing(
        client, monkeypatch):
    tel = _Tel()
    _use(monkeypatch, tel)
    _as("viewer")
    r = client.get("/api/mount/park_info")
    assert r.status_code == 200, r.text
    assert tel.did == ["park_info"]
    app = app_module.create_app()
    route = next(r for r in app.routes
                 if getattr(r, "path", None) == "/api/mount/park_info")
    assert getattr(route.endpoint, CAP_ATTR) == {CAP_VIEW_STATUS}


def test_park_info_withholds_the_table_from_a_viewer(client, monkeypatch):
    _use(monkeypatch, _Tel())
    _as("viewer")
    body = client.get("/api/mount/park_info").json()
    assert body["can_set_park"] is True
    assert body["homed"] is True and body["park_state"] == 0
    assert body["park_table_raw"] is None
    assert body["park_table"] == {"count": 1, "records": None}
    assert body["redacted"] is True
    assert "1920000" not in str(body)


def test_park_info_gives_an_operator_the_table(client, monkeypatch):
    _use(monkeypatch, _Tel())
    _as("operator")
    body = client.get("/api/mount/park_info").json()
    assert body["park_table_raw"] == TABLE
    assert body["park_table"]["records"][0]["name"] == "default"
    assert "redacted" not in body


def test_park_info_for_a_mount_that_cannot_is_just_the_flag(
        client, monkeypatch):
    tel = _Tel()
    tel.can_set_park = False
    _use(monkeypatch, tel)
    _as("admin")
    assert client.get("/api/mount/park_info").json() == {"can_set_park": False}
    assert tel.did == []


# ------------------------------------------------------------------- status


async def test_the_status_frame_carries_can_set_park():
    from astrodeck.devices.sim import SimRig, SimTelescope
    from astrodeck.hub import Hub

    hub = Hub()
    tel = SimTelescope(SimRig())
    await tel.connect()
    hub.devices["telescope"] = tel
    assert (await hub.poll_status())["mount"]["can_set_park"] is False
    tel.can_set_park = True
    assert (await hub.poll_status())["mount"]["can_set_park"] is True
    await hub.disconnect_all()
