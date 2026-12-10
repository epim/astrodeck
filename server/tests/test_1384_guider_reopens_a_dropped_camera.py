# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1384, ruling (a): the native guider's START and CALIBRATION reopen a
dropped guide camera once, behind ``escalation.reconnect_resume``.

Nothing outside a run reopened a dropped camera: a guide camera stranded
during setup stayed dropped until the next light-frame boundary reached the
reconnect gate, if a run ever did. The guider now asks the hub, ONCE per start:

* at the top of ``start_guiding``, when the camera already reads dropped;
* when an exposure of the start or its calibration walk fails after its own
  retries and the camera now reads dropped, followed by one more round.

Never in the guide loop (a start that reached the loop disarms it), never more
than once per start, never with ``reconnect_resume`` off, and never for a
camera that reads connected. The hub does the reopen and applies the gate
(``Hub.reopen_guide_camera_once``); the guider only asks.

The camera and the hub are fakes with real counters; the guider is the real
class over the simulator rig's camera and telescope.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

import astrodeck.config as config_mod
import astrodeck.guide.native as nativemod
import astrodeck.hub as hub_module
from astrodeck.config import ConfigStore, EscalationConfig, Site
from astrodeck.devices.base import DeviceError
from astrodeck.devices.sim import build_sim_rig
from astrodeck.guide.native import NativeGuider
from astrodeck.hub import Hub

pytestmark = pytest.mark.asyncio


class _Camera:
    """A guide camera that fails every exposure while it reads dropped."""

    name = "Fictional guide camera"

    def __init__(self, connected: bool) -> None:
        self.connected = connected
        self.exposures = 0

    async def expose(self, seconds, gain, offset, binning=1, **kw):
        self.exposures += 1
        if not self.connected:
            raise DeviceError("fictional: the camera handle is closed")
        return SimpleNamespace(data=np.zeros((4, 4), dtype=np.uint16))


class _HubStub:
    """Stands in for the hub the guider reaches lazily. ``works`` says whether
    the reopen succeeds (the camera reads connected afterwards)."""

    def __init__(self, cam: _Camera, works: bool = True) -> None:
        self.cam = cam
        self.works = works
        self.asked = 0

    async def reopen_guide_camera_once(self, cam) -> bool:
        self.asked += 1
        if self.works:
            cam.connected = True
        return self.works


def _guider(monkeypatch, cam: _Camera, works: bool = True):
    monkeypatch.setattr(nativemod, "_EXPOSE_BACKOFF_S", (0.0, 0.0, 0.0))
    rig = build_sim_rig()
    guider = NativeGuider(rig["guide_camera"], rig["telescope"],
                          config={"exposure_s": 0.05}, profile_id=None)
    guider.cam = cam
    stub = _HubStub(cam, works)
    monkeypatch.setattr(hub_module, "hub", stub)
    return guider, stub


async def test_a_start_reopens_a_camera_that_reads_dropped_before_anything_else(monkeypatch):
    cam = _Camera(connected=False)
    guider, stub = _guider(monkeypatch, cam)

    class _Halt(Exception):
        pass

    async def halt_here():
        assert stub.asked == 1, "the reopen must come before the walk's first read"
        raise _Halt

    monkeypatch.setattr(guider, "_read_guide_rates", halt_here)
    with pytest.raises(_Halt):
        await guider.start_guiding()
    assert stub.asked == 1
    assert guider._reopen_armed is False, "a start that ends disarms the reopen"


async def test_a_start_leaves_a_camera_that_reads_connected_alone(monkeypatch):
    cam = _Camera(connected=True)
    guider, stub = _guider(monkeypatch, cam)

    class _Halt(Exception):
        pass

    async def halt_here():
        raise _Halt

    monkeypatch.setattr(guider, "_read_guide_rates", halt_here)
    with pytest.raises(_Halt):
        await guider.start_guiding()
    assert stub.asked == 0


async def test_an_exposure_that_fails_in_the_start_is_retaken_after_one_reopen(monkeypatch):
    cam = _Camera(connected=True)
    guider, stub = _guider(monkeypatch, cam)
    guider._reopen_armed = True          # inside a start
    cam.connected = False                # the handle drops mid-walk
    frame = await guider._expose()
    assert frame is not None
    assert stub.asked == 1
    assert cam.connected is True


async def test_a_reopen_is_asked_for_only_once_per_start(monkeypatch):
    cam = _Camera(connected=False)
    guider, stub = _guider(monkeypatch, cam, works=False)
    guider._reopen_armed = True
    with pytest.raises(DeviceError):
        await guider._expose()
    assert stub.asked == 1
    with pytest.raises(DeviceError):
        await guider._expose()           # the camera is still dropped
    assert stub.asked == 1, "one reopen per start, however many exposures fail"


async def test_the_guide_loop_never_reopens_the_camera(monkeypatch):
    cam = _Camera(connected=False)
    guider, stub = _guider(monkeypatch, cam)
    assert guider._reopen_armed is False   # not inside a start
    with pytest.raises(DeviceError):
        await guider._expose()
    assert stub.asked == 0


async def test_a_failed_exposure_of_a_camera_that_reads_connected_is_not_reopened(monkeypatch):
    class _Refusing(_Camera):
        async def expose(self, *a, **kw):
            self.exposures += 1
            raise DeviceError("fictional refusal")

    cam = _Refusing(connected=True)
    guider, stub = _guider(monkeypatch, cam)
    guider._reopen_armed = True
    with pytest.raises(DeviceError):
        await guider._expose()
    assert stub.asked == 0


# ----------------------------------------------------- the hub's helper

class _HubCamera:
    def __init__(self, connected: bool) -> None:
        self.connected = connected
        self.connects = 0

    async def disconnect(self) -> None:
        self.connected = False

    async def connect(self) -> None:
        self.connects += 1
        self.connected = True


def _hub_with(tmp_path, monkeypatch, *, resume: bool, role: str, cam):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="Test", latitude=45.0, longitude=-116.0,
                        is_default=False))
    cfg = store.cfg()
    cfg.escalation = EscalationConfig(reconnect_resume=resume)
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "config_store", store)
    h = Hub()
    h.devices[role] = cam
    h._last_connect[role] = {"backend": "native"}
    return h


@pytest.mark.parametrize("role", ["guide_camera", "camera"])
async def test_the_hub_reopens_a_dropped_guide_camera_when_the_setting_is_on(
        tmp_path, monkeypatch, role):
    cam = _HubCamera(connected=False)
    h = _hub_with(tmp_path, monkeypatch, resume=True, role=role, cam=cam)
    assert await h.reopen_guide_camera_once(cam) is True
    assert cam.connects == 1
    assert cam.connected is True


async def test_the_hub_does_nothing_when_reconnect_resume_is_off(tmp_path, monkeypatch):
    cam = _HubCamera(connected=False)
    h = _hub_with(tmp_path, monkeypatch, resume=False, role="guide_camera", cam=cam)
    assert await h.reopen_guide_camera_once(cam) is False
    assert cam.connects == 0


async def test_the_hub_does_not_reopen_a_camera_that_reads_connected(tmp_path, monkeypatch):
    cam = _HubCamera(connected=True)
    h = _hub_with(tmp_path, monkeypatch, resume=True, role="guide_camera", cam=cam)
    assert await h.reopen_guide_camera_once(cam) is False
    assert cam.connects == 0


async def test_the_hub_does_not_reopen_a_camera_it_does_not_hold(tmp_path, monkeypatch):
    cam = _HubCamera(connected=False)
    h = _hub_with(tmp_path, monkeypatch, resume=True, role="guide_camera", cam=cam)
    stranger = _HubCamera(connected=False)
    assert await h.reopen_guide_camera_once(stranger) is False
    assert stranger.connects == 0 and cam.connects == 0
