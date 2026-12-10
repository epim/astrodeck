# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1385, wave 20 ruling: a camera counts as dropped after the SILENCE BOUND.

The bound is ``max(60 s, 2 x the exposure in flight + 30 s)`` without an
answer. Before it, a failed call (a refused connection, a read timeout) only
raises: a healthy but slow box is not turned into one the server keeps
reconnecting. Past it, the next failure marks the camera dropped, as the
wave 17 marking did at once.

What these pin, on the real NINA, Alpaca and ASIAIR client code over fakes,
with a clock the test drives (``astrodeck.devices.base.link_clock``):

* the bound itself, idle and with an exposure in flight;
* a failure inside the bound does not mark; one past it does;
* the silence runs from the LAST ANSWER, not from the first failure;
* a long exposure lengthens the bound while it runs, and the bound is back to
  the floor once it ends.

Nothing here sleeps; time only moves when the test says so.
"""
from __future__ import annotations

import httpx
import pytest

import astrodeck.devices.base as base
import astrodeck.devices.backends.asiair_backend as ab
from astrodeck.devices.alpaca import DEVICE_CLASSES, AlpacaConnection
from astrodeck.devices.base import DeviceError, camera_silence_bound_s
from astrodeck.devices.nina import NinaCamera, NinaClient
# The deliberate exception to the no-import-from-a-test-module rule: these
# five names, none of them changed by any package of the wave.
from test_asiair_backend import FakeAsiair, _conn, _fits_bytes, _open, fake  # noqa: F401

pytestmark = pytest.mark.asyncio


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(base, "link_clock", c)
    return c


@pytest.mark.parametrize("exposure_s, bound_s", [
    (0.0, 60.0), (10.0, 60.0), (15.0, 60.0), (16.0, 62.0),
    (100.0, 230.0), (300.0, 630.0), (-5.0, 60.0), (None, 60.0)])
async def test_the_bound_is_sixty_seconds_or_twice_the_exposure_plus_thirty(
        exposure_s, bound_s):
    assert camera_silence_bound_s(exposure_s) == bound_s


# --------------------------------------------------------------------- NINA

class _NinaBox:
    """A scripted NINA that answers until ``dead`` is set. ``on_capture`` runs
    when a capture request arrives (to move the clock mid-exposure)."""

    def __init__(self) -> None:
        self.dead = False
        self.on_capture = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/equipment/camera/capture") and self.on_capture:
            self.on_capture()
            raise httpx.ReadTimeout("no answer", request=request)
        if self.dead:
            raise httpx.ConnectError("no answer", request=request)
        if path.endswith("/equipment/camera/info"):
            return httpx.Response(200, json={
                "Response": {"Connected": True, "Name": "Fictional camera"},
                "Success": True})
        return httpx.Response(200, json={"Response": {}, "Success": True})


async def _nina(box: _NinaBox) -> tuple[NinaCamera, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(box.handler))
    cam = NinaCamera(NinaClient("nina.invalid", 1888, http=http), "NINA camera")
    await cam.connect()
    assert cam.connected is True
    return cam, http


async def _poll_nina(cam: NinaCamera) -> None:
    cam._info_ts = -1.0           # past the 0.4 s info cache
    with pytest.raises(httpx.ConnectError):
        await cam.info()


async def test_a_nina_failure_inside_the_bound_does_not_drop_the_camera(clock):
    box = _NinaBox()
    cam, http = await _nina(box)
    try:
        box.dead = True
        clock.advance(30.0)
        await _poll_nina(cam)
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await http.aclose()


async def test_a_nina_failure_past_the_bound_drops_the_camera(clock):
    box = _NinaBox()
    cam, http = await _nina(box)
    try:
        box.dead = True
        clock.advance(61.0)
        await _poll_nina(cam)
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await http.aclose()


async def test_the_nina_silence_runs_from_the_last_answer(clock):
    box = _NinaBox()
    cam, http = await _nina(box)
    try:
        clock.advance(50.0)
        cam._info_ts = -1.0
        await cam.info()                 # an answer at +50 s
        box.dead = True
        clock.advance(50.0)              # +100 s: 50 s of silence
        await _poll_nina(cam)
        assert cam.connected is True
        clock.advance(11.0)              # 61 s of silence
        await _poll_nina(cam)
        assert cam.connected is False
    finally:
        await http.aclose()


async def test_a_long_nina_exposure_lengthens_the_bound_while_it_runs(clock):
    box = _NinaBox()
    cam, http = await _nina(box)
    try:
        box.on_capture = lambda: clock.advance(150.0)
        with pytest.raises(DeviceError):
            await cam.expose(100.0, 100, 10)
        # 150 s of silence is past the 60 s floor but inside 2 x 100 + 30.
        assert cam.connected is True
        assert cam.exposure_in_flight_s == 0.0
        # Control: with no exposure in flight the same silence IS a drop.
        box.on_capture = lambda: clock.advance(150.0)
        with pytest.raises(DeviceError):
            await cam.expose(0.01, 100, 10)
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await http.aclose()


# ------------------------------------------------------------------- Alpaca

def _json(value=None):
    return {"Value": value, "ErrorNumber": 0, "ErrorMessage": "",
            "ClientTransactionID": 0, "ServerTransactionID": 0}


async def _alpaca_camera(state: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        if state.get("on_imageready") and request.url.path.endswith("/imageready"):
            state["on_imageready"]()
            raise httpx.ReadTimeout("no answer", request=request)
        if state.get("dead"):
            raise httpx.ConnectError("no answer", request=request)
        return httpx.Response(200, json=_json())

    conn = AlpacaConnection("alpaca.invalid", 11111)
    await conn.http.aclose()
    conn.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cam = DEVICE_CLASSES["camera"](conn, 0, "Fictional Alpaca camera")
    await cam.connect()
    assert cam.connected is True
    cam.sensor_width = 8            # after connect, which probes them from the reply
    cam.sensor_height = 6
    cam.max_gain = 0
    return cam, conn


async def test_an_alpaca_camera_failure_inside_the_bound_does_not_drop_it(clock):
    state: dict = {}
    cam, conn = await _alpaca_camera(state)
    try:
        state["dead"] = True
        clock.advance(30.0)
        with pytest.raises(httpx.ConnectError):
            await cam._get("ccdtemperature")
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await conn.http.aclose()


async def test_an_alpaca_camera_failure_past_the_bound_drops_it(clock):
    state: dict = {}
    cam, conn = await _alpaca_camera(state)
    try:
        state["dead"] = True
        clock.advance(61.0)
        with pytest.raises(httpx.ConnectError):
            await cam._get("ccdtemperature")
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await conn.http.aclose()


async def test_a_long_alpaca_exposure_lengthens_the_bound_while_it_runs(clock):
    state: dict = {}
    cam, conn = await _alpaca_camera(state)
    try:
        state["on_imageready"] = lambda: clock.advance(150.0)
        with pytest.raises(DeviceError):
            await cam.expose(100.0, 100, 10)
        assert cam.connected is True
        assert cam.exposure_in_flight_s == 0.0
        with pytest.raises(DeviceError):
            await cam.expose(0.01, 100, 10)
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await conn.http.aclose()


async def test_a_mount_over_alpaca_still_drops_at_the_first_failure(clock):
    """Control: the bound is a CAMERA ruling. Every other Alpaca device type
    keeps #989's rule, a transport failure marks it at once."""
    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no answer", request=request)

    conn = AlpacaConnection("alpaca.invalid", 11111)
    await conn.http.aclose()
    conn.http = httpx.AsyncClient(transport=httpx.MockTransport(dead))
    try:
        focuser = DEVICE_CLASSES["focuser"](conn, 0, "Fictional focuser")
        focuser.connected = True
        with pytest.raises(httpx.ConnectError):
            await focuser._get("position")
        assert focuser.connected is False
    finally:
        await conn.http.aclose()


# ------------------------------------------------------------------- ASIAIR

def _raise_oserror(*args, **kwargs):
    raise OSError("socket reset")


async def test_an_asiair_failure_inside_the_bound_does_not_drop_the_camera(fake, clock):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        assert cam.connected is True
        fake.camera.get_control = _raise_oserror
        clock.advance(30.0)
        assert await cam.get_temperature() is None
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await session.close()


async def test_an_asiair_failure_past_the_bound_drops_the_camera(fake, clock):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        fake.camera.get_control = _raise_oserror
        clock.advance(61.0)
        assert await cam.get_temperature() is None
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await session.close()


async def test_a_long_asiair_exposure_lengthens_the_bound_while_it_runs(fake, clock):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        seen: list[float] = []

        def start_and_fail(*args, **kwargs):
            seen.append(session.link.exposure_in_flight_s)
            clock.advance(100.0)
            raise OSError("socket reset")

        fake.camera.start_exposure = start_and_fail
        with pytest.raises(DeviceError):
            await cam.expose(50.0, 100, 10)
        assert seen == [50.0]
        # 100 s of silence is past the floor but inside 2 x 50 + 30 = 130 s.
        assert cam.connected is True
        assert session.link.exposure_in_flight_s == 0.0
        # Control: the same 100 s of silence with nothing in flight is a drop.
        with pytest.raises(DeviceError):
            await cam.expose(0.01, 100, 10)
        assert cam.connected is False
    finally:
        await session.close()
