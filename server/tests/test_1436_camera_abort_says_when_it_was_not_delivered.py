# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1436: a camera abort that never reached the camera says so.

``abort_exposure`` of the ASIAIR and NINA cameras caught a failed stop with a
bare ``pass``, so an abort that never arrived left no line in any log. Each
handler now logs one warning, in words only (no host, no device text, #906),
and still does not raise for what it caught, so a wind-down completes.

NINA's handler is not widened: a raw transport error from NINA still
propagates out of ``abort_exposure`` exactly as before.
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


async def test_a_nina_transport_failure_in_the_abort_still_propagates(monkeypatch):
    """Control (the ruling): NINA's handler is not widened."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    lines = _record_nina_log(monkeypatch)
    cam, http = _nina(handler)
    try:
        with pytest.raises(httpx.ConnectError):
            await cam.abort_exposure()
        assert lines == []
    finally:
        await http.aclose()
