# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Two exposures lost to the link in a row reopen the camera without waiting
for the silence bound (WP 20.2, camera-drop evidence from 20.3a).

A camera reads dropped only after a silence bound (twice the exposure in flight
plus 30 s, never under 60 s), so a transport failure in an exposure no longer
leaves ``connected`` false by itself, and `_heal_failed_exposure` (which acts
only on a camera reading dropped) would let the failure end the run: #1429's
heal would be gone. The engine now classifies the failure by TYPE
(`_is_transport_failure`: a transport error, a connection or timeout error, or
`CameraGone` in the ``__cause__`` chain) and counts them across retakes:

* the first transport failure on a camera that still reads connected is taken
  again as it is (one failed read can be a blip);
* the second reconnects the camera through the gate (``force_camera``) and
  takes the frame a third time;
* a third ends the run; an exposure that returns clears the count;
* a camera that reads dropped is healed on the first failure exactly as #16 and
  #1429 had it, and a failure that is not the link's is not retried.

Every case drives a real run on the sim camera. Nothing waits on a long sleep:
exposures are 0.05 s and the reconnect back-off is 10 ms.

Named mutants, each killed by the test named:

* "streak ignored" (`EXPOSURE_TRANSPORT_STREAK` raised to 99):
  ``test_two_transport_failures_in_a_row_reconnect_a_camera_that_reads_connected``.
* "no plain retake" (the first transport failure not retaken):
  ``test_one_transport_failure_is_retaken_without_a_reconnect``.
* "a returned exposure does not clear the count" (the reset in `_capture`
  removed): ``test_failures_a_good_frame_apart_are_not_a_streak``.
* "the gate ignores force_camera": the first test.
* "the calibration loop keeps its one-shot guard":
  ``test_the_calibration_loop_heals_the_same_way``.
"""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import ConfigStore, Site
from astrodeck.devices.base import DeviceError
from astrodeck.devices.cameras.adapter import CameraGone
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target

pytestmark = pytest.mark.asyncio

FRAMES = 6
WORDS = "camera: the Alpaca server stopped answering during the exposure"


@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="Test", latitude=45.0, longitude=-116.0,
                        is_default=False))
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "config_store", store)
    monkeypatch.setattr(engine_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(engine_mod, "RECONNECT_BACKOFF_S", 0.01)
    return store


@pytest.fixture
async def sim_hub(temp_store, monkeypatch):
    monkeypatch.setattr(Hub, "_check_solar",
                        lambda self, ra, dec, *, force=False: None)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


@pytest.fixture
def resume_on(temp_store, monkeypatch):
    esc = temp_store.cfg().escalation
    monkeypatch.setattr(esc, "reconnect_resume", True)
    monkeypatch.setattr(esc, "reconnect_retries", 2)
    monkeypatch.setattr(temp_store.cfg().safety, "solar_avoidance", False)
    return temp_store


def _transport_error() -> DeviceError:
    """What the Alpaca camera raises for a transport failure in the exposure:
    one `DeviceError` with the transport error on ``__cause__`` (#1429)."""
    try:
        try:
            raise httpx.ConnectError("connection refused")
        except httpx.ConnectError as cause:
            raise DeviceError(f"{WORDS} (ConnectError)") from cause
    except DeviceError as e:
        return e


def _plain_error() -> DeviceError:
    return DeviceError("ASI SDK ASIStartExposure failed (VIDEO_MODE_ACTIVE)")


class _Fails:
    """Make the sim camera's exposures numbered in ``calls`` (1-based) raise
    ``make()``. ``marks_dropped`` flips ``connected`` false on a failure (the
    native cameras' measurement); False leaves it reading connected, which is
    what a silence-bound camera does."""

    def __init__(self, cam, calls, make=_transport_error, *,
                 marks_dropped=False):
        self.cam = cam
        self.calls = 0
        self.fail_calls = set(calls)
        self.make = make
        self.marks_dropped = marks_dropped
        self.refused = 0
        self.taken = 0
        self._expose = cam.expose
        cam.expose = self.expose

    async def expose(self, *a, **k):
        self.calls += 1
        if self.calls in self.fail_calls:
            self.refused += 1
            if self.marks_dropped:
                self.cam.connected = False
            raise self.make()
        frame = await self._expose(*a, **k)
        self.taken += 1
        return frame


class _Reconnects:
    def __init__(self, hub, monkeypatch):
        self.roles: list[str] = []
        self._real = hub.reconnect_role
        monkeypatch.setattr(hub, "reconnect_role", self.reconnect_role)

    async def reconnect_role(self, role):
        self.roles.append(role)
        return await self._real(role)


def _light_plan(count: int = FRAMES) -> SequencePlan:
    t = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=count)])
    return SequencePlan(name="streak", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[t])


def _dark_plan(count: int = FRAMES) -> SequencePlan:
    t = Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
               autofocus_first=False,
               steps=[ExposureStep(exposure_s=0.05, count=count,
                                   frame_type="Dark")])
    return SequencePlan(name="streakdark", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[t])


_ENDED = ("complete", "error", "aborted", "stopped")


async def _wait(pred, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


async def _run(eng, plan):
    eng.start(plan)
    task = eng._task
    ended = await _wait(lambda: eng.state.get("state") in _ENDED)
    if not ended:
        await eng.abort()
    assert ended, f"the run did not end: {eng.state}"
    finished, _ = await asyncio.wait({task}, timeout=20.0)
    assert finished, "the run's task did not finish its wind-down"


async def test_two_transport_failures_in_a_row_reconnect_a_camera_that_reads_connected(
        sim_hub, resume_on, monkeypatch):
    """Exposures 3 and 4 fail in transport and the camera never reads dropped.
    The first is retaken as it is, the second reconnects, the third works: the
    run finishes all six, with ONE reconnect of the camera.

    MUTANT "streak ignored": RED, the run ends in error after the retake.
    MUTANT "the gate ignores force_camera": RED, no reconnect."""
    fails = _Fails(sim_hub.devices["camera"], {3, 4})
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _light_plan())

    assert eng.state.get("state") == "complete", (
        f"{eng.state.get('state')!r} after {eng._frames_done} frames: "
        f"{eng.state.get('detail')}")
    assert eng._frames_done == FRAMES
    assert fails.refused == 2
    assert reconnects.roles == ["camera"], reconnects.roles


async def test_one_transport_failure_is_retaken_without_a_reconnect(
        sim_hub, resume_on, monkeypatch):
    """A single failed read is a blip: the frame is taken again and nothing is
    reconnected.

    MUTANT "no plain retake": RED, the run ends in error at the first."""
    fails = _Fails(sim_hub.devices["camera"], {3})
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert eng._frames_done == FRAMES and fails.refused == 1
    assert reconnects.roles == []


async def test_failures_a_good_frame_apart_are_not_a_streak(
        sim_hub, resume_on, monkeypatch):
    """Exposures 3 and 5 fail, 4 works between them: two blips, no reconnect.

    MUTANT "a returned exposure does not clear the count": RED, the second
    failure reads as the second of a streak and reconnects the camera."""
    fails = _Fails(sim_hub.devices["camera"], {3, 5})
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert fails.refused == 2
    assert reconnects.roles == [], "two separated blips reopened the camera"


async def test_a_third_failure_ends_the_run_after_one_reconnect(
        sim_hub, resume_on, monkeypatch):
    """CONTROL on the bound, green before the change for its own reason (the
    run ended at the first failure) and after: the retakes are bounded."""
    fails = _Fails(sim_hub.devices["camera"], {3, 4, 5, 6, 7})
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _light_plan())

    assert eng.state.get("state") == "error", eng.state
    assert fails.refused == 3, "a retake loop that did not stop"
    assert reconnects.roles == ["camera"]


async def test_control_a_failure_that_is_not_the_links_is_not_retried(
        sim_hub, resume_on, monkeypatch):
    """CONTROL, green before and after: a refusal with no transport in its
    cause, on a camera that still reads connected, ends the run at once."""
    fails = _Fails(sim_hub.devices["camera"], {3, 4}, make=_plain_error)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _light_plan())

    assert eng.state.get("state") == "error"
    assert fails.refused == 1 and reconnects.roles == []


async def test_control_a_camera_that_reads_dropped_is_healed_at_the_first_failure(
        sim_hub, resume_on, monkeypatch):
    """CONTROL (#1429, #16), green before and after: the camera measured
    itself dropped on the failed exposure, so the first failure reconnects it."""
    fails = _Fails(sim_hub.devices["camera"], {3}, marks_dropped=True)
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _light_plan())

    assert eng.state.get("state") == "complete", eng.state
    assert fails.refused == 1 and reconnects.roles == ["camera"]


async def test_the_calibration_loop_heals_the_same_way(
        sim_hub, resume_on, monkeypatch):
    """The dark loop (`_run_calibration`) shares the heal: two transport
    failures in a row reconnect once and the set finishes.

    MUTANT "the calibration loop keeps its one-shot guard": RED."""
    fails = _Fails(sim_hub.devices["camera"], {2, 3})
    reconnects = _Reconnects(sim_hub, monkeypatch)
    eng = SequenceEngine(sim_hub)

    await _run(eng, _dark_plan(4))

    assert eng.state.get("state") == "complete", eng.state
    assert fails.refused == 2 and reconnects.roles == ["camera"]


async def test_a_transport_failure_is_told_by_type_down_the_cause_chain():
    classify = SequenceEngine._is_transport_failure
    assert classify(_transport_error()) is True
    assert classify(DeviceError("x")) is False
    assert classify(CameraGone("handle closed")) is True

    def chained(cause):
        try:
            try:
                raise cause
            except Exception as c:
                raise DeviceError("camera: save failed") from c
        except DeviceError as e:
            return e

    assert classify(chained(ConnectionResetError("reset"))) is True
    assert classify(chained(TimeoutError("timed out"))) is True
    assert classify(chained(PermissionError("disk"))) is False, (
        "a disk error is not the link's")
    # Told by type, never by text: the words alone do not make it transport.
    assert classify(DeviceError(f"{WORDS} (ConnectError)")) is False
