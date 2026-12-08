# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1194 part B: a stop is not lost with the stop lane.

The ASIAIR backend sends every stop command (mount stop, focuser halt, camera
abort) on a second libasi client under its own lock, so a stop never queues
behind a cancelled command call. When that second client's own socket is dead
and the main client is fine, the stop used to raise at once (a camera abort
swallowed it, so it was silently never sent). Now a LINK failure on the stop
lane sends the stop on the main client and stops using the lane; an answered
refusal is the box's word and is not repeated.

The two-client fixture is the one of ``test_w3_8_abort_during_download``.
"""
from __future__ import annotations

import asyncio
import logging
import threading

import pytest

import astrodeck.devices.backends.asiair_backend as ab
from astrodeck.devices.base import DeviceError
# The deliberate exception to the no-import-from-a-test-module rule: these
# names, none of them changed by any package of the wave.
from test_asiair_backend import _conn, _open
from test_w3_8_abort_during_download import BOUND_S, two_clients  # noqa: F401


class _BoxSaid(Exception):
    """An answered refusal: neither an OSError nor a BusyError."""


def _dead_stop(fake, label: str):
    """A stop that records its arrival on ``fake`` and then raises OSError."""
    def stop(*args, **kwargs):
        fake._rec(label)
        raise OSError("dead lane")
    return stop


async def test_a_stop_goes_to_the_main_client_when_the_stop_lane_is_dead(two_clients):
    main, abort = two_clients
    abort.mount.stop = _dead_stop(abort, "mount.stop")
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        await asyncio.wait_for(mount.stop(), BOUND_S)
        assert "mount.stop" in abort.labels
        assert "mount.stop" in main.labels
        assert session.link.abort_client is None
    finally:
        await session.close()


async def test_a_camera_abort_is_not_dropped_when_the_stop_lane_is_dead(two_clients):
    main, abort = two_clients
    abort.camera.stop_exposure = _dead_stop(abort, "camera.stop_exposure")
    session = await _open()
    try:
        cam = await session.get_device("camera", _conn())
        await asyncio.wait_for(cam.abort_exposure(), BOUND_S)
        assert "camera.stop_exposure" in abort.labels
        assert "camera.stop_exposure" in main.labels
    finally:
        await session.close()


async def test_a_stop_after_the_lane_was_dropped_goes_straight_to_main(two_clients):
    main, abort = two_clients
    abort.mount.stop = _dead_stop(abort, "mount.stop")
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        await asyncio.wait_for(mount.stop(), BOUND_S)
        await asyncio.wait_for(mount.stop(), BOUND_S)
        assert abort.labels.count("mount.stop") == 1
        assert main.labels.count("mount.stop") == 2
    finally:
        await session.close()


async def test_an_answered_refusal_is_not_repeated_on_the_main_client(two_clients):
    main, abort = two_clients

    def refused(*args, **kwargs):
        abort._rec("mount.stop")
        raise _BoxSaid("the box said no")

    abort.mount.stop = refused
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        with pytest.raises(DeviceError):
            await asyncio.wait_for(mount.stop(), BOUND_S)
        assert "mount.stop" in abort.labels
        assert "mount.stop" not in main.labels
        assert session.link.abort_client is not None
    finally:
        await session.close()


async def test_one_warning_names_only_the_class(two_clients, caplog):
    main, abort = two_clients
    abort.mount.stop = _dead_stop(abort, "mount.stop")
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        with caplog.at_level(logging.WARNING, logger=ab._log.name):
            await asyncio.wait_for(mount.stop(), BOUND_S)
        warned = [r for r in caplog.records
                  if r.name == ab._log.name and r.levelno == logging.WARNING]
        assert len(warned) == 1
        assert warned[0].getMessage() == (
            "asiair: the stop lane failed (OSError), sending stop on the main "
            "client and not using the stop lane again")
    finally:
        await session.close()


async def test_the_retired_stop_lane_client_is_closed(two_clients):
    """The dead lane's libasi sockets and heartbeat do not outlive the lane."""
    main, abort = two_clients
    abort.mount.stop = _dead_stop(abort, "mount.stop")
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        await asyncio.wait_for(mount.stop(), BOUND_S)
    finally:
        await session.close()
    assert "disconnect" in abort.labels


async def test_closing_the_retired_lane_does_not_hold_up_the_stop(two_clients):
    """The close runs beside the stop, never before it: a close that blocks must
    not make the stop that is being sent wait for it."""
    main, abort = two_clients
    abort.mount.stop = _dead_stop(abort, "mount.stop")
    release = threading.Event()
    finished = threading.Event()

    def blocked_disconnect():
        release.wait(10.0)
        finished.set()

    abort.disconnect = blocked_disconnect
    session = await _open()
    try:
        mount = await session.get_device("telescope", _conn())
        await asyncio.wait_for(mount.stop(), BOUND_S)
        assert "mount.stop" in main.labels
        assert finished.is_set() is False, "the stop waited for the close"
    finally:
        release.set()
        await session.close()
