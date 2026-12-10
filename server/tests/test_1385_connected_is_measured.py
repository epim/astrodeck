# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1385: a camera's ``connected`` is MEASURED on NINA, ASIAIR and Alpaca.

Alpaca's transport failures have measured ``connected`` since #989, and the
native cameras mark themselves dropped when they stop answering. NINA, the
ASIAIR and the Alpaca image-ready timeout kept a camera that had stopped
answering reading connected, so the reconnect gate never saw it.

The rule every backend now follows (Alpaca's, since #989): only a TRANSPORT
failure (no reply came back) or the device's own word that it is not connected
marks the camera dropped. An answered error, a refusal or a busy box never does.
The marking is reversible by the next good answer of a camera that LOST its
link, and never of one that was disconnected on purpose.

The ASIAIR also has a STOP lane (a second libasi client, #1194). A dead stop
lane is not a dead box: a failure on it neither marks the main link dropped nor
does a good answer on it clear a main-lane drop.

Real client code over a failing transport per backend: the real ``NinaClient``
over ``httpx.MockTransport``, ``FakeAsiair`` behind the real ``_Link``, and the
real ``AlpacaConnection`` over ``httpx.MockTransport``.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

import astrodeck.devices.alpaca as alpaca
import astrodeck.devices.backends.asiair_backend as ab
from astrodeck.devices.alpaca import DEVICE_CLASSES, AlpacaConnection
from astrodeck.devices.base import DeviceError, link_in_doubt
from astrodeck.devices.nina import NinaCamera, NinaClient
# The deliberate exception to the no-import-from-a-test-module rule: these five
# names, none of them changed by any package of the wave.
from test_asiair_backend import FakeAsiair, _conn, _fits_bytes, _open, fake  # noqa: F401

BOUND_S = 3.0


# --------------------------------------------------------------------- NINA

class _NinaBox:
    """A scripted NINA: answers like a healthy one until ``mode`` is switched.

    ``mode`` is ``"ok"`` (everything answers), ``"dead"`` (every call raises a
    real ``httpx.ConnectError``, as a dead NINA does), ``"http500"`` (every call
    answers HTTP 500) or ``"refused"`` (every call answers ``Success: false``).
    ``connected`` is what the info reply says; ``info_response`` overrides the
    whole info reply when it is not None. ``capture`` and ``image`` set one
    endpoint's mode apart from the rest."""

    def __init__(self) -> None:
        self.mode = "ok"
        self.connected = True
        self.info_response: object = "unset"
        self.capture = None
        self.image = None

    def _info(self) -> object:
        if self.info_response != "unset":
            return self.info_response
        return {"Connected": self.connected, "Name": "Fictional camera",
                "Temperature": -10.0}

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        mode = self.mode
        if path.endswith("/equipment/camera/capture") and self.capture:
            raise self.capture("no answer", request=request)
        if path.endswith("/prepared-image") and self.image:
            raise self.image("no answer", request=request)
        if mode == "dead":
            raise httpx.ConnectError("no answer", request=request)
        if mode == "http500":
            return httpx.Response(500, text="fictional trouble")
        if mode == "refused":
            return httpx.Response(200, json={"Response": None, "Success": False,
                                             "Error": "fictional refusal"})
        if path.endswith("/prepared-image"):
            return httpx.Response(200, content=b"not-an-image")
        if path.endswith("/equipment/camera/info"):
            return httpx.Response(200, json={"Response": self._info(),
                                             "Success": True})
        return httpx.Response(200, json={"Response": {}, "Success": True})


async def _nina_camera(box: _NinaBox) -> tuple[NinaCamera, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(box.handler))
    cam = NinaCamera(NinaClient("nina.invalid", 1888, http=http), "NINA camera")
    await cam.connect()
    assert cam.connected is True
    return cam, http


async def test_a_nina_transport_failure_in_the_status_read_marks_the_camera_dropped():
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        box.mode = "dead"
        cam._info_ts = -1.0     # past the 0.4 s info cache on any machine
        with pytest.raises(httpx.ConnectError):
            await cam.get_temperature()
        assert cam.connected is False
        assert cam.link_lost is True
        assert link_in_doubt(cam) is True
    finally:
        await http.aclose()


@pytest.mark.parametrize("failing", ["capture", "image"])
async def test_a_nina_transport_failure_in_the_exposure_marks_the_camera_dropped(failing):
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        if failing == "capture":
            box.capture = httpx.ReadTimeout
        else:
            box.image = httpx.ConnectError
        # a transport failure leaves expose as a DeviceError (#1476)
        with pytest.raises(DeviceError):
            await cam.expose(0.01, 100, 10)
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await http.aclose()


async def test_nina_saying_Connected_false_is_believed():
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        box.connected = False
        cam._info_ts = -1.0
        await cam.get_temperature()
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await http.aclose()


@pytest.mark.parametrize("mode", ["http500", "refused"])
async def test_a_nina_error_reply_is_proof_of_presence(mode):
    """Control: NINA answered, even to refuse, so the camera is there."""
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        box.mode = mode
        cam._info_ts = -1.0
        with pytest.raises(DeviceError):
            await cam.get_temperature()
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await http.aclose()


@pytest.mark.parametrize("reply", [{}, None])
@pytest.mark.parametrize("was_connected", [True, False])
async def test_a_nina_reply_that_does_not_say_leaves_connected_alone(reply, was_connected):
    """Control: an info reply with no ``Connected`` key says nothing."""
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        cam.connected = was_connected
        box.info_response = reply
        cam._info_ts = -1.0
        await cam.get_temperature()
        assert cam.connected is was_connected
        assert cam.link_lost is False
    finally:
        await http.aclose()


async def test_a_nina_camera_that_lost_its_link_comes_back_on_a_good_answer():
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        box.mode = "dead"
        cam._info_ts = -1.0
        with pytest.raises(httpx.ConnectError):
            await cam.get_temperature()
        assert cam.link_lost is True
        assert await cam.probe_link() is False      # still dead: stays in doubt
        assert cam.link_lost is True
        box.mode = "ok"
        assert await cam.probe_link() is True
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await http.aclose()


async def test_a_nina_camera_that_lost_its_link_and_is_told_not_connected_stays_down():
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        box.mode = "dead"
        cam._info_ts = -1.0
        with pytest.raises(httpx.ConnectError):
            await cam.get_temperature()
        box.mode = "ok"
        box.connected = False
        assert await cam.probe_link() is False
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await http.aclose()


async def test_a_nina_camera_disconnected_on_purpose_is_not_restored():
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        await cam.disconnect()
        await cam.info(force=True)
        assert cam.connected is False
        assert cam.link_lost is False
        assert await cam.probe_link() is False
        assert cam.connected is False
    finally:
        await http.aclose()


async def test_a_nina_camera_that_lost_its_link_and_is_then_disconnected_is_not_restored():
    box = _NinaBox()
    cam, http = await _nina_camera(box)
    try:
        box.mode = "dead"
        cam._info_ts = -1.0
        with pytest.raises(httpx.ConnectError):
            await cam.get_temperature()
        await cam.disconnect()
        box.mode = "ok"
        await cam.info(force=True)
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await http.aclose()


# ------------------------------------------------------------------- ASIAIR

class _Dead:
    """A libasi client whose every call raises ``exc``. Any attribute chain
    (``client.camera.get_control``) leads to a callable that raises."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def __getattr__(self, name: str):
        return self

    def __call__(self, *args, **kwargs):
        raise self._exc


def _hand_out(monkeypatch, *clients) -> None:
    clients_iter = iter(clients)
    monkeypatch.setattr(ab, "make_client", lambda host, timeout=10.0: next(clients_iter))


def _two_healthy(monkeypatch, *, main=None, abort=None):
    main = main or FakeAsiair()
    abort = abort or FakeAsiair()
    main.fits_bytes = abort.fits_bytes = _fits_bytes()
    _hand_out(monkeypatch, main, abort)
    return main, abort


def _raise_oserror(*args, **kwargs):
    raise OSError("socket reset")


async def test_an_asiair_transport_failure_marks_the_camera_dropped(fake):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        assert cam.connected is True
        fake.camera.get_control = _raise_oserror
        assert await cam.get_temperature() is None
        assert cam.connected is False
        assert cam.link_lost is True
        assert link_in_doubt(cam) is True
    finally:
        await session.close()


async def test_an_asiair_exposure_that_fails_at_the_transport_leaves_it_dropped(fake):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        fake.check_idle = _raise_oserror
        with pytest.raises(DeviceError) as err:
            await cam.expose(0.01, 100, 10)
        assert err.value.cause_kind == "link"
        assert cam.connected is False
    finally:
        await session.close()


async def test_a_busy_box_or_an_answered_refusal_is_not_a_drop(monkeypatch):
    """Control: the box answered, even to refuse, so the link is up."""
    busy = FakeAsiair(busy_on={"camera.get_control"})
    busy.fits_bytes = _fits_bytes()
    _hand_out(monkeypatch, busy, busy)
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        assert await cam.get_temperature() is None
        assert "camera.get_control" in busy.labels
        assert cam.connected is True
        assert session.link.transport_down is False

        def refused(*args, **kwargs):
            raise RuntimeError("the box said no")

        busy._busy_on.clear()
        busy.camera.get_control = refused
        assert await cam.get_temperature() is None
        assert cam.connected is True
        assert session.link.transport_down is False
    finally:
        await session.close()


async def test_any_good_call_on_the_link_proves_it_is_back(fake):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        mount = await session.get_device("telescope", _conn())
        fake.camera.get_control = _raise_oserror
        await cam.get_temperature()
        assert cam.connected is False

        # Another role's good call on the shared link proves the box answers.
        await mount.set_tracking(True)
        assert "mount.set_tracking" in fake.labels
        assert cam.connected is True
        assert session.link.transport_down is False

        # And the hub's link probe restores it through camera.info.
        await cam.get_temperature()
        assert cam.connected is False
        del fake.camera.get_control
        assert await cam.probe_link() is True
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await session.close()


async def test_an_asiair_camera_disconnected_on_purpose_stays_disconnected(fake):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        mount = await session.get_device("telescope", _conn())
        await cam.disconnect()
        await mount.set_tracking(True)
        assert session.link.transport_down is False
        assert cam.connected is False
        assert cam.link_lost is False
        assert await cam.probe_link() is False
    finally:
        await session.close()


async def test_a_dropped_asiair_camera_that_is_disconnected_stays_disconnected(fake):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        mount = await session.get_device("telescope", _conn())
        fake.camera.get_control = _raise_oserror
        await cam.get_temperature()
        await cam.disconnect()
        await mount.set_tracking(True)
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await session.close()


async def test_reconnecting_a_dropped_asiair_camera_reads_connected(fake):
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        fake.camera.get_control = _raise_oserror
        await cam.get_temperature()
        assert cam.connected is False
        del fake.camera.get_control
        await cam.disconnect()
        await cam.connect()
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await session.close()


async def test_an_asiair_client_that_raises_oserror_on_every_call_drops_the_camera(fake):
    """The raw client double of the ruling: every call raises ``OSError``."""
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        session.link.client = _Dead(OSError("socket reset"))
        assert await cam.get_temperature() is None
        assert cam.connected is False
    finally:
        await session.close()


async def test_a_dead_stop_lane_does_not_mark_the_main_link(monkeypatch):
    main, abort = _two_healthy(monkeypatch, main=FakeAsiair(busy_on={"mount.stop"}))
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        cam = await session.get_device("camera", _conn())

        def dead_lane(*args, **kwargs):
            abort._rec("mount.stop.attempt")
            raise OSError("dead lane")

        abort.mount.stop = dead_lane
        with pytest.raises(DeviceError):
            await asyncio.wait_for(mount.stop(), BOUND_S)
        assert "mount.stop.attempt" in abort.labels
        assert cam.connected is True
        assert session.link.transport_down is False
    finally:
        await session.close()


async def test_a_good_stop_on_the_stop_lane_does_not_clear_a_main_link_drop(monkeypatch):
    main, abort = _two_healthy(monkeypatch)
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        cam = await session.get_device("camera", _conn())

        main.camera.get_control = _raise_oserror
        assert await cam.get_temperature() is None
        assert cam.connected is False and session.link.transport_down is True, \
            "premise: the main lane's socket error must mark the link"

        await asyncio.wait_for(mount.stop(), BOUND_S)
        assert "mount.stop" in abort.labels and "mount.stop" not in main.labels, \
            "premise: the stop must have gone on the stop lane"
        assert cam.connected is False and session.link.transport_down is True

        # Control: a good call on the MAIN lane clears it.
        await mount.set_tracking(True)
        assert "mount.set_tracking" in main.labels
        assert cam.connected is True
        assert session.link.transport_down is False
    finally:
        await session.close()


# ------------------------------------------------------------------- Alpaca

def _json(value=None, number=0, message=""):
    return {"Value": value, "ErrorNumber": number, "ErrorMessage": message,
            "ClientTransactionID": 0, "ServerTransactionID": 0}


async def _alpaca_camera(connected_reply) -> tuple[object, AlpacaConnection]:
    """A real camera over a real connection whose HTTP client answers from a
    handler: ``imageready`` is always False (the camera never has a frame) and
    the ``connected`` read answers ``connected_reply(request)``."""
    def handler(request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "imageready":
            return httpx.Response(200, json=_json(False))
        if method == "connected" and request.method == "GET":
            return connected_reply(request)
        return httpx.Response(200, json=_json())

    conn = AlpacaConnection("alpaca.invalid", 11111)
    await conn.http.aclose()
    conn.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cam = DEVICE_CLASSES["camera"](conn, 0, "Fictional Alpaca camera")
    cam.connected = True
    cam.sensor_width = 8
    cam.sensor_height = 6
    cam.max_gain = 0
    return cam, conn


async def _time_out_an_exposure(cam, monkeypatch) -> None:
    monkeypatch.setattr(alpaca, "_IMAGEREADY_POLL_MARGIN_S", 0.0)
    with pytest.raises(DeviceError, match="imageready timeout"):
        await cam.expose(0.01, 100, 10)


async def test_an_imageready_timeout_with_the_camera_saying_not_connected_marks_it_dropped(
        monkeypatch):
    cam, conn = await _alpaca_camera(
        lambda request: httpx.Response(200, json=_json(False)))
    try:
        await _time_out_an_exposure(cam, monkeypatch)
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await conn.http.aclose()


async def test_an_imageready_timeout_with_a_dead_server_marks_it_lost(monkeypatch):
    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no answer", request=request)

    cam, conn = await _alpaca_camera(dead)
    try:
        await _time_out_an_exposure(cam, monkeypatch)
        assert cam.connected is False
        assert cam.link_lost is True
    finally:
        await conn.http.aclose()


@pytest.mark.parametrize("reply", [
    lambda request: httpx.Response(200, json=_json(True)),
    lambda request: httpx.Response(200, json=_json(None)),
    lambda request: httpx.Response(500, text="fictional trouble"),
], ids=["says-connected", "says-nothing", "refuses-with-http-500"])
async def test_an_imageready_timeout_from_a_camera_that_still_answers_is_not_a_drop(
        reply, monkeypatch):
    """Control: a camera that answers the cheap question, even to refuse it or
    to say nothing, is there. Only an explicit False is a drop."""
    cam, conn = await _alpaca_camera(reply)
    try:
        await _time_out_an_exposure(cam, monkeypatch)
        assert cam.connected is True
        assert cam.link_lost is False
    finally:
        await conn.http.aclose()


async def test_an_imageready_timeout_with_a_not_connected_answer_marks_it_dropped(
        monkeypatch):
    cam, conn = await _alpaca_camera(
        lambda request: httpx.Response(
            200, json=_json(None, alpaca._ASCOM_NOT_CONNECTED, "fictional")))
    try:
        await _time_out_an_exposure(cam, monkeypatch)
        assert cam.connected is False
        assert cam.link_lost is False
    finally:
        await conn.http.aclose()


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
