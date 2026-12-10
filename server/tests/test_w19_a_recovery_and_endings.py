# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 19 package A: a camera that drops is healed wherever the run is, and a
night that ended keeps its ending through the wind-down.

* #1429  An Alpaca camera that loses its server in the exposure raises ONE
  ``DeviceError`` (the transport failure as its cause), the type the engine's
  in-exposure heal catches. It used to leave as a raw ``httpx`` error that
  passed the heal and ended the run in the generic arm.
* #1430  The cloud hold runs the reconnect gate on every pass, so a camera that
  drops during a hold is reopened and the hold goes on to see the sky, not to
  its 45 minute bound.
* #1440  A SafetyAbort out of the end-of-night day darks ends the day darks,
  not the night: the plan's warm ramp still runs and the published ending is
  not turned into aborted / unsafe.
* #1441  The day darks publish ``running`` for their frames; the night's
  terminal state is put back afterwards, and the alert dispatcher does not
  read that as a second run ending.

(#1442, the hop that asked its veto twice, is pinned in
test_p4_1362_hop_asks_the_vetoes_before_it_slews.py, beside its rig.)

No test here waits on a real long sleep: the hold's cadence is patched to 10 ms
and its bound to 3 s (reached only when a test fails), and the night's
exposures are 0.05 s.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.alerting import AlertDispatcher
from astrodeck.config import AppConfig
import astrodeck.devices.base as device_base
from astrodeck.devices.alpaca import AlpacaCamera, AlpacaConnection
from astrodeck.devices.base import DeviceError
from astrodeck.events import Event, EventBus, bus
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target
from astrodeck.sequence.engine import CloudHoldExceeded, SafetyAbort

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------- #1429

def _alpaca_camera(handler) -> AlpacaCamera:
    """A real Alpaca camera over a real connection whose HTTP client answers
    from ``handler``, believing itself connected and having read its sensor."""
    conn = AlpacaConnection("alpaca.invalid", 11111)
    conn.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cam = AlpacaCamera(conn, 0, "Fictional Alpaca Camera")
    cam.connected = True
    cam.sensor_width = 8
    cam.sensor_height = 6
    cam.max_gain = 0
    return cam


def _dead(error_type):
    def handler(request: httpx.Request) -> httpx.Response:
        raise error_type("no answer from the fictional server", request=request)
    return handler


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout,
                                     httpx.RemoteProtocolError])
async def test_an_alpaca_exposure_that_loses_its_server_raises_a_device_error(
        failure, monkeypatch):
    """The heal's two conditions in one camera: the exception is a
    ``DeviceError`` and the camera reads dropped once its silence bound has
    passed. The transport's own words are not in the message (the type's name
    is), the cause rides along.

    Wave 20 (#1385) put a silence bound on the camera's ``connected``: a
    failure INSIDE the bound still raises the ``DeviceError`` (this test's
    first half) but leaves the camera reading connected; the next failure past
    the bound marks it dropped (the second half). The clock is the test's.

    MUTANT "not wrapped" (the ``except httpx.TransportError`` clause in
    ``AlpacaCamera.expose`` narrowed to a type nothing raises): a raw
    ``httpx`` error leaves, so ``pytest.raises(DeviceError)`` fails."""
    now = [1000.0]
    monkeypatch.setattr(device_base, "link_clock", lambda: now[0])
    cam = _alpaca_camera(_dead(failure))
    try:
        with pytest.raises(DeviceError) as info:
            await cam.expose(0.01, 100, 30, binning=1)
        assert isinstance(info.value.__cause__, failure)
        assert "no answer from the fictional server" not in str(info.value)
        assert failure.__name__ in str(info.value)
        assert cam._exposing is False
        # Inside the silence bound: raised, not yet marked dropped.
        assert cam.connected is True
        # Past it, the next lost exposure is also a DeviceError, and the
        # camera now reads dropped.
        now[0] += device_base.camera_silence_bound_s(0.01) + 1.0
        with pytest.raises(DeviceError) as again:
            await cam.expose(0.01, 100, 30, binning=1)
        assert isinstance(again.value.__cause__, failure)
        assert cam.connected is False
    finally:
        await cam.conn.close()


async def test_an_alpaca_error_that_is_not_the_transport_is_left_as_it_was():
    """Control, green before and after: an answered refusal (the driver said
    no) was a ``DeviceError`` already and is not turned into another, and the
    camera that answered still reads connected."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="fictional trouble")

    cam = _alpaca_camera(handler)
    try:
        with pytest.raises(DeviceError) as info:
            await cam.expose(0.01, 100, 30, binning=1)
        assert info.value.__cause__ is None
        assert cam.connected is True
    finally:
        await cam.conn.close()


# ---------------------------------------------------------------- the hold

class _HoldHub:
    """The part of the hub a cloud hold and the reconnect gate read."""

    def __init__(self, camera):
        self.devices = {"camera": camera}
        self.master_library = None
        self.guider = None
        self.site = {}
        self.reconnects: list[str] = []

    def require(self, role):
        return self.devices[role]

    async def reconnect_role(self, role: str) -> bool:
        self.reconnects.append(role)
        self.devices[role].connected = True
        return True


def _hold_engine(monkeypatch, *, resume: bool, dropped: bool):
    cam = SimpleNamespace(connected=not dropped, name="camera")
    hub = _HoldHub(cam)
    eng = SequenceEngine(hub)
    eng.plan = SequencePlan(name="n", cloud_hold_darks=0, guide=False)
    eng._cfg = SimpleNamespace(escalation=SimpleNamespace(
        reconnect_resume=resume, reconnect_retries=2, guiding_action="warn"))
    eng._hold_step = ExposureStep(exposure_s=1.0, gain=100, offset=30,
                                  binning=1, count=5, filter="L")

    async def _none(*a, **k):
        return None

    async def _no_dark(*a, **k):
        return False

    for name in ("_checkpoint", "_safety_gate", "_frame_alerts_tick",
                 "_stand_down_guider", "_cooler_gate", "_setup_target",
                 "_restore_beam"):
        monkeypatch.setattr(eng, name, _none)
    monkeypatch.setattr(eng, "_hold_darks", _no_dark)
    monkeypatch.setattr(eng, "_enforce_stop_boundary", lambda *a, **k: None)
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.01)
    # The bound a hold that never sees the sky stops at: 3 s, read only when a
    # test fails (the green path ends in a few passes).
    monkeypatch.setattr(engine_mod, "CLOUD_MAX_HOLD_MIN", 0.05)
    return eng, hub, cam


async def test_a_camera_that_drops_during_a_hold_is_reopened_and_the_hold_goes_on(
        monkeypatch):
    """#1430. The probe reads "unknown" while the camera is dropped, so the
    hold only ends if something reopens the camera: the gate, once, and then
    every later pass is a no-op.

    MUTANT "no gate in the hold" (the ``_reconnect_gate`` call in
    ``_hold_for_clear`` made unreachable): the camera stays dropped, every
    probe reads unknown, and the hold runs to its bound (CloudHoldExceeded)."""
    eng, hub, cam = _hold_engine(monkeypatch, resume=True, dropped=True)
    seen_detail: list = []

    async def probe(target):
        seen_detail.append(eng.state.get("detail"))
        return None if not cam.connected else False

    monkeypatch.setattr(eng, "_cloud_probe", probe)
    await eng._hold_for_clear("test cloud", None)
    assert hub.reconnects == ["camera"], hub.reconnects
    assert cam.connected is True
    assert seen_detail, "the hold must probe"
    assert not [d for d in seen_detail
                if str(d).startswith("reconnecting")], (
        f"the gate's own detail line was left standing over the hold's: "
        f"{seen_detail}")


async def test_a_healthy_hold_asks_nothing_of_the_gate(monkeypatch):
    """Control, green before and after: a camera that reads connected is not
    reconnected, however many passes the hold takes."""
    eng, hub, cam = _hold_engine(monkeypatch, resume=True, dropped=False)

    async def probe(target):
        return False

    monkeypatch.setattr(eng, "_cloud_probe", probe)
    await eng._hold_for_clear("test cloud", None)
    assert hub.reconnects == []


async def test_with_reconnect_resume_off_a_dropped_camera_is_said_once(
        monkeypatch):
    """#1430, the second half: the probe's failure is still "unknown" and the
    hold still runs to its bound (the operator turned the heal off), but the
    camera's dropped state is said once, not once a pass.

    MUTANT "said every pass" (the ``_hold_dropped_said`` guard in
    ``_cloud_probe`` made always true): one line a probe, many."""
    eng, hub, cam = _hold_engine(monkeypatch, resume=False, dropped=True)
    monkeypatch.setattr(engine_mod, "CLOUD_MAX_HOLD_MIN", 0.01)
    lines: list[str] = []
    probes: list[int] = []

    async def capture(step, target, **kw):
        probes.append(1)
        raise DeviceError("the camera does not answer")

    monkeypatch.setattr(eng, "_capture", capture)
    monkeypatch.setattr(bus, "log", lambda lvl, msg, src=None, **kw:
                        lines.append(msg))
    with pytest.raises(CloudHoldExceeded):
        await eng._hold_for_clear("test cloud", None)
    assert len(probes) >= 3, "the hold took too few probes to show anything"
    assert hub.reconnects == []
    said = [m for m in lines if "reads dropped" in m]
    assert len(said) == 1, said


# ----------------------------------------------- the night's ending (#1440/1)

@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


_QUOTA = 3


def _night_plan(day_darks: int) -> SequencePlan:
    light = Target(name="M31", ra_hours=0.7, dec_deg=41.0, center=False,
                   autofocus_first=False,
                   steps=[ExposureStep(filter="L", exposure_s=1.0, gain=100,
                                       offset=30, count=2)])
    return SequencePlan(name="Darks after", guide=False, dither_every=0,
                        targets=[light], day_darks=day_darks,
                        park_when_done=True, warm_cooler_when_done=True)


class _Night:
    """A night whose scheduler returns at once, so it ends the way its plan
    said and goes to its wind-down. Records the engine's state at the moment
    the wind-down began, every sequence publish, every dark captured and every
    warm ramp asked for."""

    def __init__(self, hub, monkeypatch, *, day_darks: int):
        self.hub = hub
        self.eng = SequenceEngine(hub)
        self.plan = _night_plan(day_darks)
        self.before: dict | None = None
        self.published: list[dict] = []
        self.darks = 0
        self.warm: list[bool] = []
        eng = self.eng

        async def run_scheduled(plan):
            return None

        real_wind_down = eng._wind_down
        real_warm = eng._wind_down_warm
        real_capture = hub.capture
        real_publish = bus.publish

        async def wind_down(park, warm, *a, **kw):
            if self.before is None:
                self.before = dict(eng.state)
            return await real_wind_down(park, warm, *a, **kw)

        async def wind_down_warm(warm):
            self.warm.append(bool(warm))
            return await real_warm(warm)

        async def capture(exposure_s, gain, offset, binning=1, **kw):
            if kw.get("frame_type") == "Dark" and kw.get("save", True):
                self.darks += 1
            return await real_capture(exposure_s, gain, offset, binning, **kw)

        def publish(type, **data):
            if type == "sequence":
                self.published.append(dict(data))
            return real_publish(type, **data)

        monkeypatch.setattr(eng, "_run_scheduled", run_scheduled)
        monkeypatch.setattr(eng, "_wind_down", wind_down)
        monkeypatch.setattr(eng, "_wind_down_warm", wind_down_warm)
        monkeypatch.setattr(hub, "capture", capture)
        monkeypatch.setattr(bus, "publish", publish)

    async def run(self):
        self.eng.start(self.plan)
        await asyncio.wait_for(self.eng._task, 60.0)
        return self


def _run_end_alerts(published: list[dict]) -> int:
    disp = AlertDispatcher(EventBus(persist=False), lambda: AppConfig())
    n = 0
    for data in published:
        alert = disp._alert_for(Event("sequence", dict(data)))
        if alert is not None and alert.type == "run_end":
            n += 1
    return n


async def test_a_night_with_day_darks_keeps_the_ending_it_published(
        sim_hub, monkeypatch):
    """#1441. The state after the wind-down is the state before it: the
    terminal word, its end_reason and detail. The control is the same night
    without day darks.

    MUTANT "not put back" (the ``_restate_the_ending`` call in ``_wind_down``
    replaced by ``pass``): the state reads running with no end_reason."""
    night = await _Night(sim_hub, monkeypatch, day_darks=_QUOTA).run()
    assert night.darks == _QUOTA, "the night took no day darks to publish over"
    assert night.before["state"] == "complete"
    for key in ("state", "end_reason", "detail"):
        assert night.eng.state.get(key) == night.before.get(key), (
            key, night.eng.state, night.before)


async def test_control_a_night_without_day_darks_is_unchanged(
        sim_hub, monkeypatch):
    night = await _Night(sim_hub, monkeypatch, day_darks=0).run()
    assert night.darks == 0
    assert night.eng.state.get("state") == night.before["state"] == "complete"
    assert night.eng.state.get("end_reason") == night.before.get("end_reason")


async def test_putting_the_ending_back_is_not_a_second_run_ending(
        sim_hub, monkeypatch):
    """#1441, the alert: the dispatcher never dedupes a terminal state, so the
    restated publish must not read as one. One run_end alert for the night,
    with or without day darks.

    MUTANT "alert not told" (``and not data.get("_not_an_ending")`` removed from
    ``AlertDispatcher._alert_for``): two run_end alerts."""
    night = await _Night(sim_hub, monkeypatch, day_darks=_QUOTA).run()
    assert night.eng.state.get("state") == "complete"
    restated = [p for p in night.published if p.get("_not_an_ending")]
    assert restated, "the ending was not put back, so there is nothing to read"
    assert _run_end_alerts(night.published) == 1


async def test_a_safety_stop_in_the_day_darks_does_not_end_the_night_again(
        sim_hub, monkeypatch):
    """#1440. The second day dark finds the weather unsafe (the safety gate
    raises). The night had finished complete: the plan's warm ramp still
    runs, and the published ending stays what it was. One dark was banked.

    MUTANT "abort leaves before the warm" (the ``except SafetyAbort`` clause in
    ``_wind_down`` narrowed to a type nothing raises): the warm ramp is asked
    for only by the abort arm's wind-down, with False.
    MUTANT "abort arm re-ends" (``if not self._report_finalized`` in
    ``_run``'s SafetyAbort arm made ``if True``): the state reads
    aborted / unsafe."""
    night = _Night(sim_hub, monkeypatch, day_darks=_QUOTA)
    eng = night.eng
    real_gate = eng._safety_gate
    in_day_darks: list[int] = []

    async def gate(*a, **kw):
        if eng._day_darks_gate:
            in_day_darks.append(1)
            if len(in_day_darks) == 2:
                raise SafetyAbort("test: the weather turned unsafe")
        return await real_gate(*a, **kw)

    monkeypatch.setattr(eng, "_safety_gate", gate)
    await night.run()
    assert night.darks == 1, "the stop did not fall on the second day dark"
    assert night.warm and night.warm[0] is True, (
        f"the plan's warm ramp was not asked for first: {night.warm}")
    assert eng.state.get("state") == night.before["state"] == "complete", (
        eng.state)
    assert eng.state.get("end_reason") == night.before.get("end_reason")
    assert eng._report_finalized is True
