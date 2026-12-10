# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""POST /api/rotator-watch/acknowledge (#1387, the owner's ruling of 2026-12-10).

A rig with no rotator has no Sync rotator to sky, so a latched camera-turn stop
is cleared here: the route clears the watch's latch and anchor and MOVES
NOTHING, so it is allowed while a run is live. Operator capability
(`control.capture`, as the rotator's own routes); 409 when nothing is latched.
`GET /api/status` carries `camera_turn.latched` for the UI.

NAMED MUTANTS (scratch edits, never committed):
 * R1, in `rotator_watch_acknowledge`: the 409 branch is removed (`if not
   hub.acknowledge_camera_turn():` becomes `if False:`, so a clear that found
   nothing latched answers 200).
 * R2, in the route's `Depends(require(CAP_CONTROL_CAPTURE))`: the dependency
   is removed (a viewer clears the stop).
 * R3, in `Hub.camera_turn_latched`: it returns False (status never says so).
"""
from __future__ import annotations

import pytest

import astrodeck.api.app as app_module
from astrodeck.rotator_watch import Observation

from test_w15_remote_profile_activate import _client, rig  # noqa: F401

RA, DEC = 339.27, 34.42
T0 = 1_000_000.0


def _latch(hub) -> None:
    """A latched camera-turn stop on a rig with no rotator, through the real
    watch: an anchor, then two solves far over the stop limit."""
    night = hub._observing_night()
    hub.devices.pop("rotator", None)
    w = hub.rotator_watch
    w.rebase("test")
    for minutes, pa in ((0, 40.2), (60, 34.0), (70, 33.0)):
        w.observe(Observation(
            exposed_at=T0 + minutes * 60.0, pa_deg=pa, mechanical_deg=None,
            pier_side="west", rotator_id=None, source="saved-frame WCS",
            ra_deg=RA, dec_deg=DEC, night=night, no_rotator=True))
    assert w.verdict(night).kind == "stop"


class _LiveRun:
    def done(self) -> bool:
        return False


@pytest.mark.parametrize("role,code", [("admin", 200), ("operator", 200),
                                       ("viewer", 403)])
def test_the_acknowledgement_by_role(rig, role, code):
    hub = app_module.hub
    with _client(rig, getattr(rig, role), remote=False) as c:
        _latch(hub)
        r = c.post("/api/rotator-watch/acknowledge")
        assert r.status_code == code, (role, r.text)
        if code == 200:
            assert r.json() == {"acknowledged": True}
            assert hub.camera_turn_latched() is False
        else:
            assert hub.camera_turn_latched() is True, "a viewer cleared the stop"


def test_nothing_latched_is_a_409(rig):
    hub = app_module.hub
    with _client(rig, rig.operator, remote=False) as c:
        hub.rotator_watch.rebase("test")
        r = c.post("/api/rotator-watch/acknowledge")
        assert r.status_code == 409, r.text
        assert "no camera-turn stop" in r.json()["detail"]


def test_a_live_run_does_not_refuse_it(rig, monkeypatch):
    """It clears a latch and moves nothing: unlike a sync, a run is no reason
    to refuse it."""
    hub = app_module.hub
    monkeypatch.setattr(app_module.engine, "_task", _LiveRun())
    assert app_module.engine.running
    with _client(rig, rig.operator, remote=False) as c:
        _latch(hub)
        r = c.post("/api/rotator-watch/acknowledge")
        assert r.status_code == 200, r.text
        assert hub.camera_turn_latched() is False


def test_the_status_frame_says_whether_the_stop_is_latched(rig):
    hub = app_module.hub
    with _client(rig, rig.operator, remote=False) as c:
        hub.rotator_watch.rebase("test")
        assert c.get("/api/status").json()["camera_turn"] == {"latched": False}
        _latch(hub)
        assert c.get("/api/status").json()["camera_turn"] == {"latched": True}
