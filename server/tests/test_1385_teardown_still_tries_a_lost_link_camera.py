# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1385 fix round 1: a camera whose link was just lost is still tried at teardown.

Now that a NINA or ASIAIR camera's ``connected`` is measured, a read that timed
out reads as not connected. The engine's error teardown (``_safe_stop``) and its
end-of-run cooler warm (``_wind_down_warm``) used to skip a camera whose
``connected`` was false, so a camera that merely timed out one read was never
told to stop and its cooler was left at power. Both now ask "is something there
to try?" (``base.is_present``): true for a camera that is connected or whose
``link_lost`` is True, false for one never connected or disconnected on purpose.

The NINA half: a reply cached before a transport failure is not a good answer
after it, so the failure drops the cache.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest

import astrodeck.devices.nina as nina_mod
import astrodeck.sequence.resume_arm as resume_arm
from astrodeck.devices.base import DeviceError
from astrodeck.devices.nina import NinaCamera, NinaClient
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine


class _Camera:
    """Exactly the attributes the two teardown steps read. ``link_lost`` is the
    real bool a device carries, not a mock attribute."""

    def __init__(self, connected: bool, link_lost: bool, can_cool: bool = True):
        self.connected = connected
        self.link_lost = link_lost
        self.can_cool = can_cool
        self.aborted = 0
        self.cooler_off = 0

    async def abort_exposure(self) -> None:
        self.aborted += 1

    async def set_cooler(self, on, target_c=None) -> None:
        self.cooler_off += 1


def _engine_with(camera) -> tuple[SequenceEngine, Hub]:
    hub = Hub()
    hub.devices["camera"] = camera
    return SequenceEngine(hub), hub


# (connected, link_lost, expected tries): connected is tried, a camera in doubt
# is tried, one never connected or disconnected on purpose is not.
CASES = [
    pytest.param(True, False, 1, id="connected"),
    pytest.param(False, True, 1, id="link-lost"),
    pytest.param(False, False, 0, id="disconnected-on-purpose"),
]


@pytest.mark.parametrize("connected,link_lost,tries", CASES)
async def test_safe_stop_aborts_a_camera_that_is_present(connected, link_lost, tries):
    cam = _Camera(connected, link_lost)
    eng, _hub = _engine_with(cam)
    await eng._safe_stop()
    assert cam.aborted == tries


@pytest.mark.parametrize("connected,link_lost,tries", CASES)
async def test_wind_down_warm_starts_the_ramp_for_a_camera_that_is_present(
        connected, link_lost, tries, monkeypatch):
    monkeypatch.setattr(resume_arm, "resume_expected_tonight", lambda hub: None)
    cam = _Camera(connected, link_lost)
    eng, hub = _engine_with(cam)
    started: list[str] = []

    async def warm_camera(source="manual", **kwargs):
        started.append(source)
        return {"active": True, "ramped": True, "start_c": -10.0,
                "ambient_c": 15.0, "rate_c_per_min": 1.0}

    monkeypatch.setattr(hub, "warm_camera", warm_camera, raising=False)
    await eng._wind_down_warm(True)
    assert started == ["wind-down"] * tries


async def test_wind_down_warm_leaves_a_camera_without_a_cooler_alone(monkeypatch):
    """Control: presence alone does not start a ramp; the camera must cool."""
    monkeypatch.setattr(resume_arm, "resume_expected_tonight", lambda hub: None)
    cam = _Camera(False, True, can_cool=False)
    eng, hub = _engine_with(cam)
    started: list[str] = []

    async def warm_camera(source="manual", **kwargs):
        started.append(source)
        return {}

    monkeypatch.setattr(hub, "warm_camera", warm_camera, raising=False)
    await eng._wind_down_warm(True)
    assert started == []


# ------------------------------------------------------------------- NINA

class _NinaBox:
    """A scripted NINA over ``httpx.MockTransport``: info answers until
    ``dead`` is set, the capture call raises ``capture`` when it is set, and
    ``info_response`` replaces the info reply when it is not "unset"."""

    def __init__(self) -> None:
        self.dead = False
        self.capture = None
        self.info_response: object = "unset"

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/equipment/camera/capture") and self.capture:
            raise self.capture("no answer", request=request)
        if self.dead:
            raise httpx.ConnectError("no answer", request=request)
        if path.endswith("/equipment/camera/info"):
            reply = ({"Connected": True, "Name": "Fictional camera"}
                     if self.info_response == "unset" else self.info_response)
            return httpx.Response(200, json={"Response": reply, "Success": True})
        return httpx.Response(200, json={"Response": {}, "Success": True})


def _nina(box: _NinaBox) -> tuple[NinaCamera, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(box.handler))
    return NinaCamera(NinaClient("nina.invalid", 1888, http=http), "NINA camera"), http


async def test_a_failure_after_a_cached_good_info_is_not_undone_by_the_cache(monkeypatch):
    """The clock is frozen, so the 0.4 s info cache stays valid on any machine.
    The capture fails at the transport after a good info was cached; the box is
    then dead, and the next read inside the cache window must go to the box and
    fail, not return the reply that predates the failure and restore the
    camera."""
    monkeypatch.setattr(nina_mod, "time",
                        SimpleNamespace(monotonic=lambda: 100.0, time=time.time))
    box = _NinaBox()
    cam, http = _nina(box)
    try:
        await cam.connect()
        assert cam.connected is True
        box.capture = httpx.ReadTimeout
        with pytest.raises(DeviceError):
            await cam.expose(0.01, 100, 10)
        assert cam.connected is False and cam.link_lost is True
        box.dead = True
        with pytest.raises(httpx.ConnectError):
            await cam.info()
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await http.aclose()


async def test_connecting_a_lost_camera_whose_reply_does_not_say_clears_the_doubt():
    """``connect`` ends the doubt: a reply with no ``Connected`` key leaves the
    camera not connected, and it must not stay in doubt for a later good info
    to restore without an explicit connect."""
    box = _NinaBox()
    cam, http = _nina(box)
    try:
        await cam.connect()
        box.dead = True
        cam._info_ts = -1.0
        with pytest.raises(httpx.ConnectError):
            await cam.get_temperature()
        assert cam.link_lost is True
        box.dead = False
        box.info_response = {}
        await cam.connect()
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await http.aclose()


@pytest.fixture(autouse=True)
def _the_silence_bound_has_already_passed(monkeypatch):
    """The camera silence bound (#1385, wave 20 ruling) says a transport
    failure marks a camera dropped only after 60 s of silence. These tests are
    about WHAT marks a camera and WHAT clears the mark, so the bound is taken as
    passed; the bound itself is pinned in
    test_1385_silence_bound.py with a clock the test drives."""
    import astrodeck.devices.base as _base
    monkeypatch.setattr(_base.LinkSilence, "_silence_bound_passed",
                        lambda self: True)
