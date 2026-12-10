# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1436: a camera abort that never reached the camera says so.

``abort_exposure`` of the ASIAIR and NINA cameras caught a failed stop with a
bare ``pass``, so an abort that never arrived left no line in any log. Each
handler now logs one warning, in words only (no host, no device text, #906),
and still does not raise for what it caught, so a wind-down completes.

Wave 20 ruling: NINA's handler IS widened to a transport failure. It is
logged as "(link error)" and does not raise, and the cancel of a cancelled
exposure proceeds.
"""
from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

import astrodeck.devices.backends.asiair_backend as ab
import astrodeck.devices.nina as nina_mod
from astrodeck.devices.nina import NinaCamera, NinaClient
# The deliberate exception to the no-import-from-a-test-module rule: these
# four names, none of them changed by any package of the wave.
from test_asiair_backend import FakeAsiair, _conn, _fits_bytes, _open  # noqa: F401

BOUND_S = 3.0
PREFIX = "asiair: the camera abort"


@pytest.fixture
def two_clients(monkeypatch):
    """A main client and a separate abort client, as the backend now opens."""
    main, abort = FakeAsiair(), FakeAsiair()
    main.fits_bytes = abort.fits_bytes = _fits_bytes()
    clients = iter([main, abort])
    monkeypatch.setattr(ab, "make_client", lambda host, timeout=10.0: next(clients))
    return main, abort


def _failing_stop(fake, exc: Exception):
    def stop(keep):
        fake._rec("camera.stop_exposure", keep)
        raise exc
    return stop


def _abort_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == ab._log.name and r.levelno == logging.WARNING
            and r.getMessage().startswith(PREFIX)]


async def test_an_asiair_abort_that_fails_on_both_lanes_says_so(two_clients, caplog):
    main, abort = two_clients
    abort.camera.stop_exposure = _failing_stop(abort, OSError("socket reset"))
    main.camera.stop_exposure = _failing_stop(main, OSError("socket reset"))
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        with caplog.at_level(logging.WARNING, logger=ab._log.name):
            await asyncio.wait_for(cam.abort_exposure(), BOUND_S)
        assert "camera.stop_exposure" in abort.labels
        assert "camera.stop_exposure" in main.labels
        assert _abort_lines(caplog) == [
            "asiair: the camera abort was not delivered (link error)"]
    finally:
        await session.close()


async def test_an_asiair_abort_that_meets_a_busy_box_says_busy(monkeypatch, caplog):
    main = FakeAsiair(busy_on={"camera.stop_exposure"})
    abort = FakeAsiair()
    main.fits_bytes = abort.fits_bytes = _fits_bytes()
    clients = iter([main, abort])
    monkeypatch.setattr(ab, "make_client", lambda host, timeout=10.0: next(clients))
    abort.camera.stop_exposure = _failing_stop(abort, OSError("dead lane"))
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        with caplog.at_level(logging.WARNING, logger=ab._log.name):
            await asyncio.wait_for(cam.abort_exposure(), BOUND_S)
        assert _abort_lines(caplog) == [
            "asiair: the camera abort was not delivered (busy)"]
    finally:
        await session.close()


async def test_an_asiair_abort_that_arrives_says_nothing(two_clients, caplog):
    """Control: a line written whatever happened would fail here."""
    main, abort = two_clients
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        with caplog.at_level(logging.WARNING, logger=ab._log.name):
            await asyncio.wait_for(cam.abort_exposure(), BOUND_S)
        assert "camera.stop_exposure" in abort.labels
        assert _abort_lines(caplog) == []
    finally:
        await session.close()


def _nina(handler) -> tuple[NinaCamera, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return NinaCamera(NinaClient("nina.invalid", 1888, http=http), "NINA camera"), http


def _record_nina_log(monkeypatch) -> list[tuple]:
    lines: list[tuple] = []

    def record(level, message, source="hub", **kwargs):
        lines.append((level, message, source))

    monkeypatch.setattr(nina_mod.bus, "log", record)
    return lines


async def test_a_nina_abort_that_nina_refuses_says_so(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="fictional trouble")

    lines = _record_nina_log(monkeypatch)
    cam, http = _nina(handler)
    try:
        await cam.abort_exposure()
        assert lines == [("warning", "the camera abort was not delivered (refused)",
                          "camera")]
    finally:
        await http.aclose()


async def test_a_nina_transport_failure_in_the_abort_is_logged_and_does_not_raise(monkeypatch):
    """Wave 20 ruling (#1436): a transport failure in the NINA abort is caught
    and logged, in fixed words (no device text, no address), and the abort
    returns so a wind-down completes."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused by nina.invalid:1888", request=request)

    lines = _record_nina_log(monkeypatch)
    cam, http = _nina(handler)
    try:
        await cam.abort_exposure()
        assert lines == [("warning", "the camera abort was not delivered (link error)",
                          "camera")]
        assert "nina.invalid" not in lines[0][1]
    finally:
        await http.aclose()


async def test_a_cancelled_nina_exposure_still_raises_the_cancel_when_the_abort_cannot_reach_nina(
        monkeypatch):
    """The cancel proceeds (#1436): the abort's transport failure no longer
    replaces the ``CancelledError`` the cancelled exposure owes its caller."""
    started = asyncio.Event()

    async def hang_then_abort_fails(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/capture"):
            started.set()
            await asyncio.sleep(30)
        if request.url.path.endswith("/abort-exposure"):
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"Success": True, "Response": {}})

    lines = _record_nina_log(monkeypatch)
    cam, http = _nina(hang_then_abort_fails)
    try:
        task = asyncio.ensure_future(cam.expose(5.0, 100, 10))
        await asyncio.wait_for(started.wait(), 5.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert ("warning", "the camera abort was not delivered (link error)",
                "camera") in lines
    finally:
        await http.aclose()
