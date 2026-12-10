# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 18, package 18.4: a live run owns the mount and the camera.

* #1445: polar alignment, Home, goto and nudge were accepted while a run was
  live and guiding (the hub's lanes do not see a run between exposures, in a
  hold or waiting on the guider). They are refused with a coded 409 while a run
  is driving the mount or auto-resume's recovery ladder is working; a paused
  run is handed over on purpose; `override_run` is the operator's explicit
  word.
* #1460: `POST /api/sequence/refocus` asks the live run to refocus at its next
  frame boundary (served by the run's own `_autofocus`), whether it is imaging
  or paused; the bare autofocus route keeps refusing.
* #1438 lives in `test_1388_what_guards_a_paused_run.py`
  (`test_a_paused_run_does_not_veto_the_sun_watch`).

NAMED MUTANTS (see the run in the package report):
 * RUN-GUARD-OFF: `_refuse_while_run_owns_mount` returns at once.
 * PAUSED-IS-LIVE: it reads `engine.running` alone.
 * OVERRIDE-IGNORED: the `if override:` return is dropped.
 * LADDER-IGNORED: `recovering` is not read.
 * REFOCUS-NOT-SERVED: the frame loop's `elif self._refocus_requested:` never
   fires.
 * REFOCUS-NOT-CLEARED: the loop does not clear the request, so the sweep
   repeats at every frame.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from astrodeck.sequence import SequencePlan

from _deadline import wait_until
from _group_harness import Night, group_hub, group_store, single  # noqa: F401


def _plan(count: int = 6, name: str = "n1460") -> SequencePlan:
    return SequencePlan(
        name=name, targets=[single("Alpha", count=count)], guide=False,
        dither_every=0, autofocus_every=0, meridian_flip=False,
        park_when_done=False, warm_cooler_when_done=False)


# ----------------------------------------------------------- route fixtures

@pytest.fixture()
def client(tmp_path, monkeypatch):
    from astrodeck.config import config_store
    monkeypatch.setattr(config_store, "_path", tmp_path / "astrodeck.json")
    monkeypatch.setattr(config_store, "_cfg", None)
    import astrodeck.drivers as drv
    drv.invalidate()
    from astrodeck.api import app as app_module
    app = app_module.create_app()
    with TestClient(app) as c:
        yield c


class _LiveRunTask:
    """What ``SequenceEngine._task`` holds while a run is going: anything whose
    ``done()`` is False, so the REAL ``engine.running`` predicate answers."""

    def done(self) -> bool:
        return False


@pytest.fixture()
def run_is_live(monkeypatch):
    """A run is live and NOT paused (guiding, holding or between frames)."""
    from astrodeck.api import app as app_module
    eng = app_module.engine
    monkeypatch.setattr(eng, "_task", _LiveRunTask())
    monkeypatch.setattr(eng, "plan", _plan(name="Alpha Test Plan"))
    assert eng.running and not eng.paused
    return eng


@pytest.fixture()
def run_is_paused(run_is_live, monkeypatch):
    """The same run, paused (the real predicate: the event is not set)."""
    monkeypatch.setattr(run_is_live, "_paused", asyncio.Event())
    assert run_is_live.running and run_is_live.paused
    return run_is_live


def _detail(r) -> dict:
    d = r.json()["detail"]
    return d if isinstance(d, dict) else {"detail": d}


def _refused_as_run_owned(r) -> bool:
    return r.status_code == 409 and _detail(r).get("code") == "run_owns_mount"


def _guard_passed_sentinel(monkeypatch):
    """Make the polar route's NEXT gate answer a sentinel 409, so 'the run
    guard let it through' is observable without starting an alignment."""
    from astrodeck.api import app as app_module

    def boom(tel, detail=None):
        raise HTTPException(409, detail={"detail": "sentinel",
                                         "code": "sentinel"})
    monkeypatch.setattr(app_module, "_refuse_if_position_unknown", boom)


# ------------------------------------------------------------------- #1445

def test_polar_start_is_refused_while_a_run_drives_the_mount(client,
                                                             run_is_live):
    r = client.post("/api/polar/start")
    assert _refused_as_run_owned(r), r.text
    d = _detail(r)
    assert d["lane"] == "polar" and d["blocked_by"] == "sequence", d
    assert "Alpha Test Plan" in d["detail"], d
    assert "override_run" in d["detail"], d


def test_home_is_refused_while_a_run_drives_the_mount(client, run_is_live):
    r = client.post("/api/mount/home")
    assert _refused_as_run_owned(r), r.text
    assert _detail(r)["lane"] == "goto"


def test_goto_is_refused_while_a_run_drives_the_mount(client, run_is_live):
    r = client.post("/api/mount/goto",
                    json={"ra_hours": 1.0, "dec_deg": 10.0, "center": True})
    assert _refused_as_run_owned(r), r.text


def test_nudge_is_refused_while_a_run_drives_the_mount(client, run_is_live):
    r = client.post("/api/mount/nudge", json={"axis": "ra", "arcmin": 5.0})
    assert _refused_as_run_owned(r), r.text


def test_the_horizon_force_does_not_waive_the_run_guard(client, run_is_live):
    """`GotoBody.force` is the horizon override. A client that sends it for a
    below-horizon target must not move the mount under a run by accident."""
    r = client.post("/api/mount/goto",
                    json={"ra_hours": 1.0, "dec_deg": 10.0, "force": True})
    assert _refused_as_run_owned(r), r.text


def test_the_resume_ladder_counts_as_a_run(client, monkeypatch):
    """After a restart the ladder solves and syncs with the engine idle
    (the 2026-12-07 night's second actor): refused, and named as such."""
    from astrodeck.api import app as app_module
    monkeypatch.setattr(type(app_module.resume_arm), "recovering",
                        property(lambda self: True))
    assert not app_module.engine.running
    r = client.post("/api/polar/start")
    assert _refused_as_run_owned(r), r.text
    assert _detail(r)["blocked_by"] == "auto_resume"
    r = client.post("/api/mount/home")
    assert _refused_as_run_owned(r), r.text


def test_a_paused_run_is_handed_over(client, run_is_paused, monkeypatch):
    """Pausing is the operator's way to put hands on the rig: nothing is
    refused on the run's account (the sentinel proves the polar route got past
    the run guard; goto, home and nudge fail later for want of a mount)."""
    _guard_passed_sentinel(monkeypatch)
    r = client.post("/api/polar/start")
    assert _detail(r).get("code") == "sentinel", r.text
    for path, body in (("/api/mount/home", None),
                       ("/api/mount/goto",
                        {"ra_hours": 1.0, "dec_deg": 10.0}),
                       ("/api/mount/nudge", {"axis": "ra", "arcmin": 5.0})):
        r = client.post(path, json=body) if body else client.post(path)
        assert not _refused_as_run_owned(r), (path, r.text)


def test_override_run_lets_the_operator_move_the_mount_under_a_run(
        client, run_is_live, monkeypatch):
    _guard_passed_sentinel(monkeypatch)
    r = client.post("/api/polar/start?override_run=true")
    assert _detail(r).get("code") == "sentinel", r.text
    r = client.post("/api/mount/home?override_run=true")
    assert not _refused_as_run_owned(r), r.text
    r = client.post("/api/mount/goto",
                    json={"ra_hours": 1.0, "dec_deg": 10.0,
                          "override_run": True})
    assert not _refused_as_run_owned(r), r.text
    r = client.post("/api/mount/nudge",
                    json={"axis": "ra", "arcmin": 5.0, "override_run": True})
    assert not _refused_as_run_owned(r), r.text


def test_nothing_is_refused_when_no_run_is_live(client, monkeypatch):
    """Control: green before and after."""
    from astrodeck.api import app as app_module
    assert not app_module.engine.running
    _guard_passed_sentinel(monkeypatch)
    r = client.post("/api/polar/start")
    assert _detail(r).get("code") == "sentinel", r.text
    r = client.post("/api/mount/home")
    assert not _refused_as_run_owned(r), r.text


# ------------------------------------------------------------------- #1460

@pytest.fixture()
def focuser_on_rig(monkeypatch):
    from astrodeck.api import app as app_module
    monkeypatch.setitem(app_module.hub.devices, "focuser",
                        SimpleNamespace(connected=True))


def test_refocus_route_is_refused_with_no_run(client, focuser_on_rig):
    r = client.post("/api/sequence/refocus")
    assert r.status_code == 409, r.text
    assert _detail(r)["code"] == "refocus_refused"
    assert "no sequence is running" in _detail(r)["detail"]


def test_refocus_route_is_refused_with_no_focuser(client, run_is_live,
                                                  monkeypatch):
    from astrodeck.api import app as app_module
    monkeypatch.delitem(app_module.hub.devices, "focuser", raising=False)
    r = client.post("/api/sequence/refocus")
    assert r.status_code == 409, r.text
    assert "no focuser" in _detail(r)["detail"]


def test_refocus_route_accepts_a_live_run_and_the_status_says_pending(
        client, run_is_live, focuser_on_rig):
    r = client.post("/api/sequence/refocus")
    assert r.status_code == 200, r.text
    assert r.json() == {"refocus_pending": True, "paused": False}
    st = client.get("/api/sequence/state").json()
    assert st["refocus_pending"] is True, st
    # asking twice is one request
    assert client.post("/api/sequence/refocus").status_code == 200
    assert run_is_live._refocus_requested is True


def test_refocus_route_accepts_a_paused_run(client, run_is_paused,
                                            focuser_on_rig):
    r = client.post("/api/sequence/refocus")
    assert r.status_code == 200, r.text
    assert r.json() == {"refocus_pending": True, "paused": True}


def test_a_request_the_run_never_served_is_not_pending_after_it_ends(
        client, run_is_live, focuser_on_rig, monkeypatch):
    assert client.post("/api/sequence/refocus").status_code == 200
    monkeypatch.setattr(run_is_live, "_task", None)
    st = client.get("/api/sequence/state").json()
    assert st["refocus_pending"] is False, st


def test_the_bare_autofocus_route_still_refuses_while_a_run_is_paused(
        client, run_is_paused):
    """Control (green before and after): two owners of the camera is the
    hazard the 409 guards, and the run's refocus is the way in."""
    r = client.post("/api/focuser/autofocus", json={})
    assert r.status_code == 409, r.text
    assert "camera is busy" in str(r.json()["detail"])


# ------------------------------------------- #1460, the engine's frame loop

class _SweepSpy:
    """Replaces the engine's `_autofocus` (the real sweep needs a star field
    the harness does not draw) and records, with the number of frames shot so
    far, every sweep the frame loop asks for."""

    def __init__(self, night: Night) -> None:
        self.calls: list[tuple[str, int]] = []
        eng = night.engine

        async def autofocus(label, **kw):
            self.calls.append((label, len(night.captures)))
            return True

        night.mp.setattr(eng, "_autofocus", autofocus)


async def test_request_refocus_says_why_it_cannot(group_hub, group_store,
                                            monkeypatch):
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    assert "no sequence is running" in eng.request_refocus()
    assert eng.refocus_pending is False


async def test_a_requested_refocus_is_served_once_at_the_next_frame_boundary(
        group_hub, group_store, monkeypatch):
    monkeypatch.setitem(group_hub.devices, "focuser",
                        SimpleNamespace(connected=True))
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    spy = _SweepSpy(night)
    asked: list = []

    def on_capture(rec):
        if not asked:
            asked.append(eng.request_refocus())

    night.on_capture = on_capture
    try:
        eng.start(_plan(count=6))
        assert await wait_until(lambda: not eng.running, timeout_s=30)
        assert asked == [None], asked
        assert len(spy.calls) == 1, spy.calls
        label, shot = spy.calls[0]
        assert "operator" in label
        assert 1 <= shot < len(night.captures), (
            "served at a frame boundary inside the run, not at its ends")
        assert eng.refocus_pending is False
    finally:
        await night.close()


async def test_a_refocus_asked_of_a_paused_run_is_served_after_resume(
        group_hub, group_store, monkeypatch):
    monkeypatch.setitem(group_hub.devices, "focuser",
                        SimpleNamespace(connected=True))
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    spy = _SweepSpy(night)
    blocked = asyncio.Event()
    real_cp = eng._checkpoint

    async def checkpoint():
        if eng.paused:
            blocked.set()
        return await real_cp()

    monkeypatch.setattr(eng, "_checkpoint", checkpoint)
    seen: list = []

    def on_capture(rec):
        seen.append(rec)
        if len(seen) == 1:
            eng.pause()

    night.on_capture = on_capture
    try:
        eng.start(_plan(count=4))
        await asyncio.wait_for(blocked.wait(), 20)
        assert eng.request_refocus() is None
        assert eng.refocus_pending is True
        await asyncio.sleep(0.05)
        assert spy.calls == [], "the sweep ran while the run was paused"
        shots_at_pause = len(night.captures)
        eng.resume()
        assert await wait_until(lambda: not eng.running, timeout_s=30)
        assert [c[1] for c in spy.calls] == [shots_at_pause], spy.calls
        assert eng.refocus_pending is False
    finally:
        await night.close()
