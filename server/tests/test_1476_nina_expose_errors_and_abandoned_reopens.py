# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1476: NINA's exposure raises a DeviceError, and a teardown cancels the
reopens that timed out.

1. ``AlpacaCamera.expose`` raises ``DeviceError`` when its server stops
   answering (#1429); ``NinaCamera.expose`` leaked the raw ``httpx`` error, so
   the engine's in-exposure heal (``_heal_failed_exposure``, which reads a
   ``DeviceError``) never met a NINA transport failure. Every transport
   failure of a NINA exposure now leaves ``expose`` as a ``DeviceError`` in the
   camera's own words: the camera's name and the exception's TYPE, never the
   transport's text or the host. The cause rides ``__cause__``.

2. A reconnect open that timed out is kept as abandoned (#1453). A reopen that
   never returns used to stay a pending task until the loop closed:
   ``Hub.disconnect_all`` now cancels and forgets it.
"""
from __future__ import annotations

import asyncio
import threading

import httpx
import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.devices.base import DeviceError
from astrodeck.devices.nina import NinaCamera, NinaClient
from astrodeck.hub import Hub

pytestmark = pytest.mark.asyncio

CEILING_S = 10.0


# ------------------------------------------------------------ NINA expose

def _nina(failing_path: str, failure=httpx.ReadTimeout):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(failing_path):
            raise failure("fictional stall at nina.invalid:1888", request=request)
        if request.url.path.endswith("/equipment/camera/info"):
            return httpx.Response(200, json={
                "Response": {"Connected": True, "Name": "Fictional camera"},
                "Success": True})
        return httpx.Response(200, json={"Response": {}, "Success": True})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return NinaCamera(NinaClient("nina.invalid", 1888, http=http), "NINA camera"), http


@pytest.mark.parametrize("failing_path", [
    "/equipment/camera/set-binning",
    "/equipment/camera/capture",
    "/prepared-image",
], ids=["set-binning", "capture", "image-read"])
async def test_a_nina_transport_failure_leaves_expose_as_a_device_error(failing_path):
    cam, http = _nina(failing_path)
    try:
        await cam.connect()
        with pytest.raises(DeviceError) as err:
            await cam.expose(0.01, 100, 10)
        assert isinstance(err.value.__cause__, httpx.ReadTimeout)
        words = str(err.value)
        assert "ReadTimeout" in words
        assert "nina.invalid" not in words and "1888" not in words
        assert "fictional stall" not in words
    finally:
        await http.aclose()


async def test_a_nina_refusal_in_the_exposure_is_still_the_refusal_not_a_link_error():
    """Control: an answered refusal was already a DeviceError and is not
    re-worded as the link stopping."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/equipment/camera/info"):
            return httpx.Response(200, json={
                "Response": {"Connected": True}, "Success": True})
        if request.url.path.endswith("/equipment/camera/capture"):
            return httpx.Response(500, text="fictional trouble")
        return httpx.Response(200, json={"Response": {}, "Success": True})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cam = NinaCamera(NinaClient("nina.invalid", 1888, http=http), "NINA camera")
    try:
        await cam.connect()
        with pytest.raises(DeviceError) as err:
            await cam.expose(0.01, 100, 10)
        assert "stopped answering" not in str(err.value)
        assert cam.connected is True
    finally:
        await http.aclose()


# --------------------------------------------------- abandoned reopens

@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="Test", latitude=45.0, longitude=-116.0,
                        is_default=False))
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "config_store", store)
    monkeypatch.setattr(engine_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(hub_module, "RECONNECT_ATTEMPT_TIMEOUT_S", 0.2)
    return store


@pytest.fixture
async def sim_hub(temp_store, monkeypatch):
    monkeypatch.setattr(Hub, "_check_solar",
                        lambda self, ra, dec, *, force=False: None)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


class _BlockedOpen:
    """A device ``connect`` that sits in a worker thread until released."""

    def __init__(self, cam):
        self.cam = cam
        self.release = threading.Event()
        self._real_connect = cam.connect
        self._real_disconnect = cam.disconnect
        cam.connected = False
        cam.connect = self.connect
        cam.disconnect = self.disconnect

    def _blocking(self):
        self.release.wait(timeout=CEILING_S)

    async def connect(self):
        await asyncio.to_thread(self._blocking)

    async def disconnect(self):
        return None

    def restore(self):
        self.release.set()
        self.cam.connect = self._real_connect
        self.cam.disconnect = self._real_disconnect


async def test_disconnect_all_cancels_and_forgets_an_abandoned_reopen(sim_hub):
    cam = sim_hub.devices["camera"]
    blocked = _BlockedOpen(cam)
    try:
        assert await sim_hub.reconnect_role("camera") is False
        attempt, _device = sim_hub._abandoned_reopens["camera"]
        assert not attempt.done(), "premise: the timed-out reopen is still running"

        await sim_hub.disconnect_all()
        await asyncio.wait({attempt}, timeout=CEILING_S)

        assert attempt.cancelled()
        assert sim_hub._abandoned_reopens == {}
    finally:
        blocked.restore()


async def test_disconnect_all_with_no_abandoned_reopen_is_unchanged(sim_hub):
    """Control: nothing abandoned, nothing to cancel, and no error."""
    assert not getattr(sim_hub, "_abandoned_reopens", None)
    await sim_hub.disconnect_all()
    assert not getattr(sim_hub, "_abandoned_reopens", None)
