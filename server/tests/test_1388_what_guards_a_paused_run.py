# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""What still guards a rig whose run is paused (#1388).

A manual pause used to wait on a bare event (`SequenceEngine._checkpoint`),
above the stop boundary, the safety gate and the per-frame dead-man tick. The
owner ruled on 2026-12-10 that a paused run keeps its safety gate and its stop
boundary armed: unsafe sky or the stop time park the mount (as the sun watch
does) and alert, and the pause itself is not ended. `_checkpoint` now waits in
ticks (`_wait_while_paused`, every `PAUSE_GUARD_TICK_S`, patched short here)
that ask `_pause_guard_tick`. This file pins what a paused run does at the
plan's stop time, at an unsafe reading and at a dead-man interval, what the
first boundary after the resume does, and what the hub's own nets (the dawn
park, the sun watch) do beside it.

A test whose name starts `test_today_` still pins a guard that is NOT armed
while the run is paused, as the record of current behaviour: the per-frame
dead-man ping (the wall-clock ping covers it) and a run with nothing pointed
at yet, which has no stop time to judge.

Every night here is the clocked simulator of tests/_group_harness.py: the real
scheduler, setup, frame loop, `_checkpoint`, stop boundary, safety gate and
report run on a fake clock. A paused run waits on an event, not on a timer, so
the harness's driver moves no time for it: the test moves `night.clock.t`
itself, which is the clock the engine reads. Three `_Spied` wrappers COUNT the
engine's guard calls and run each for real; nothing is replaced.

NAMED MUTANTS (scratch edits, never committed, applied to a byte backup and
restored from it):
 * G-TICK (`_wait_while_paused`'s `except asyncio.TimeoutError:` arm does
   nothing): the stop-time and the unsafe tests go red.
 * G-STOP (`_paused_stop_reason` returns None at its first line): the stop-time
   test goes red.
 * G-UNSAFE (`_paused_unsafe_reason` returns None at its first line): the
   unsafe test goes red.
 * G-REACQUIRE (`_reacquire_after_pause_park` returns at its first line): the
   resume test goes red.
 * G-ONCE (`_pause_guard_tick` stops latching `_pause_guard_fired`): the
   once-per-pause test goes red.
 * NO-BOUNDARY, NO-GATE: `_enforce_stop_boundary` / `_safety_gate` return at
   once. Each turns its own "after resume" test red.
 * NO-WALLCLOCK, NO-PUBLISH, DAWN-VETO, SUN-VETO: see each test.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

import astrodeck.alerting as alerting_mod
import astrodeck.dawn_park as dawn_park_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
import astrodeck.sun_watch as sun_watch_mod
from astrodeck.alerting import AlertDispatcher
from astrodeck.catalog.coords import sun_altaz
from astrodeck.config import AlertSink, AppConfig, SafetyConfig
from astrodeck.dawn_park import DawnPark, park_threshold_deg
from astrodeck.devices.base import SafetyReading
from astrodeck.events import EventBus, bus
from astrodeck.hub import HALT_OPERATOR_STOP
from astrodeck.sequence import SequencePlan
from astrodeck.sequence.models import Schedule
from astrodeck.sun_watch import SunWatch, closest_approach

from _deadline import wait_until
from _group_harness import Night, group_hub, group_store, single  # noqa: F401

#: 2026-06-01T00:00:00Z. The dawn park and the sun watch are asked at instants
#: DERIVED from it (a scan for a sky), never at the wall clock.
JUNE_TS = 1780272000.0
#: A made-up site for the two nets, not anybody's rig.
SITE_LAT, SITE_LON = 45.0, -110.0


# ------------------------------------------------------------- the paused run

def _plan(*, stop: bool, count: int = 6) -> SequencePlan:
    """One target of 30 s frames. With ``stop`` its window is 3 minutes from
    its first attempt (`Schedule.max_run_min`, frozen into the same
    ``_frozen`` stop `_enforce_stop_boundary` reads for ``stop_mode`` dawn and
    time): the first frame's end is 30 s in, so a clock moved 3 h on is far
    past it. Without ``stop`` the target has no window at all."""
    target = single("Alpha", count=count)
    if stop:
        target.schedule = Schedule(max_run_min=3)
    return SequencePlan(
        name="n1388", targets=[target], guide=False, dither_every=0,
        autofocus_every=0, meridian_flip=False, park_when_done=False,
        warm_cooler_when_done=False)


class _Spied:
    """Counts the guards a frame loop asks, each run for real, and says when
    the run has reached a `_checkpoint` while paused."""

    def __init__(self, night: Night) -> None:
        eng = night.engine
        self.calls = {"stop": 0, "tick": 0}
        self.blocked = asyncio.Event()
        real_stop, real_tick, real_cp = (eng._enforce_stop_boundary,
                                         eng._frame_alerts_tick,
                                         eng._checkpoint)

        def stop(target):
            self.calls["stop"] += 1
            return real_stop(target)

        async def tick():
            self.calls["tick"] += 1
            return await real_tick()

        async def checkpoint():
            if eng.paused:
                self.blocked.set()
            return await real_cp()

        night.mp.setattr(eng, "_enforce_stop_boundary", stop)
        night.mp.setattr(eng, "_frame_alerts_tick", tick)
        night.mp.setattr(eng, "_checkpoint", checkpoint)
        self.at_pause: dict = {}
        self.gates_at_pause = 0
        self.captures_at_pause = 0

    def snapshot(self, night: Night) -> None:
        self.at_pause = dict(self.calls)
        self.gates_at_pause = len(night.gates)
        self.captures_at_pause = len(night.captures)


async def _paused_run(night: Night, plan: SequencePlan, *,
                      pause_at_first_frame: bool = True) -> _Spied:
    """Start ``plan`` and return once the run waits at a `_checkpoint` with
    the run paused. A manual pause (`SequenceEngine.pause`, what POST
    /api/sequence/pause calls) is pressed when the first exposure opens; its
    in-flight exposure finishes, and the next frame boundary waits. With
    ``pause_at_first_frame`` False the pause is the caller's (the operator
    halt)."""
    eng = night.engine
    spy = _Spied(night)
    if pause_at_first_frame:
        seen: list[dict] = []

        def on_capture(rec):
            seen.append(rec)
            if len(seen) == 1:
                eng.pause()

        night.on_capture = on_capture
    eng.start(plan)
    await asyncio.wait_for(spy.blocked.wait(), 20)
    await asyncio.sleep(0.02)       # the wait is entered; nothing else is due
    spy.snapshot(night)
    return spy


# ------------------------------------------------------------------ stop time

async def test_a_paused_run_parks_the_mount_at_its_stop_time_and_stays_paused(
        group_hub, group_store, monkeypatch, bus_lines):
    """ARMED (the owner's ruling of 2026-12-10). The run is paused with a 3
    minute window, then the clock moves 3 hours on: the paused wait's next
    tick finds the stop time passed, parks the mount, says so (a warning
    line, and an alert in site-free words) and records it in the report. The
    pause is NOT ended: the run is still alive, still paused, and shoots
    nothing.

    MUTANT G-TICK (the `except asyncio.TimeoutError:` arm of
    `_wait_while_paused` does nothing) and MUTANT G-STOP
    (`_paused_stop_reason` returns None at its first line): RED - the mount
    is never parked.
    """
    monkeypatch.setattr(engine_mod, "PAUSE_GUARD_TICK_S", 0.02)
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    tel = group_hub.devices["telescope"]
    try:
        spy = await _paused_run(night, _plan(stop=True))
        assert eng.running and eng.paused
        assert eng.state.get("state") == "paused"
        assert await tel.is_parked() is False, "premise: tracking, not parked"
        night.clock.t += 3 * 3600.0
        assert await wait_until(lambda: eng._pause_guard_parked,
                                timeout_s=10.0), "the guard never acted"
        assert eng.running and eng.paused, "the run left its pause on its own"
        assert await tel.is_parked() is True
        assert [m for lvl, m, _s in bus_lines
                if lvl == "warning" and "stop time has passed while the run "
                "is paused: parking the mount" in m]
        assert [r for r in eng.reporter._safety
                if r["action"] == "pause_park_stop_time"], eng.reporter._safety
        assert eng._window_closed is True
        assert len(night.captures) == spy.captures_at_pause
    finally:
        await night.close()


async def test_a_paused_guard_acts_once_per_pause(group_hub, group_store,
                                                  monkeypatch):
    """The guard parks and alerts ONCE for a pause, not on every tick: after
    it has acted a pause that lasts all night is not a park per tick.

    MUTANT G-ONCE (`_pause_guard_tick` no longer sets
    `_pause_guard_fired`): RED - one park per tick.
    """
    monkeypatch.setattr(engine_mod, "PAUSE_GUARD_TICK_S", 0.02)
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    tel = group_hub.devices["telescope"]
    parks: list[int] = []
    real_park = tel.park

    async def park():
        parks.append(1)
        return await real_park()

    monkeypatch.setattr(tel, "park", park)
    try:
        await _paused_run(night, _plan(stop=True))
        night.clock.t += 3 * 3600.0
        assert await wait_until(lambda: eng._pause_guard_parked,
                                timeout_s=10.0)
        await asyncio.sleep(0.3)             # about fifteen more ticks
        assert eng.running and eng.paused
        assert len(parks) == 1, parks
    finally:
        await night.close()


async def test_a_paused_run_ends_at_its_stop_time_on_the_first_boundary_after_resume(
        group_hub, group_store, monkeypatch):
    """ARMED, late: the stop time is deferred by a pause, not lost. The clock
    passes the window while the run is paused, the operator resumes, and the
    first boundary ends the target: the window is recorded closed, the line
    says so, and no exposure opens into it.

    MUTANT NO-BOUNDARY (`_enforce_stop_boundary` returns at its first
    line): RED - the run shoots the rest of its frames, so the closed-window
    and capture-count assertions fail.
    """
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    try:
        spy = await _paused_run(night, _plan(stop=True))
        night.clock.t += 3 * 3600.0
        eng.resume()
        night.release()
        assert await night.settle(wall_s=10) is False, "the run did not end"
        assert spy.calls["stop"] > spy.at_pause["stop"]
        assert eng._window_closed is True
        assert night.said("observing window closed")
        assert len(night.captures) == spy.captures_at_pause, (
            "an exposure opened into a closed window")
    finally:
        await night.close()


# -------------------------------------------------------------- unsafe reading

def _arm_safety(hub, store):
    """Safety armed with the simulator's monitor, reading safe, its cache
    seeded and the hub's own poller stopped (so the cache is the test's).
    ``abort_park_warm`` so a reaction is unmistakable: the run ends, parked."""
    store.set_safety(SafetyConfig(enabled=True, on_unsafe="abort_park_warm",
                                  unsafe_consecutive=1))
    mon = hub.devices["safety"]
    if hub._safety_task is not None:
        hub._safety_task.cancel()
    hub._safety_reading = SafetyReading(is_safe=True, source=mon.name)
    return mon


def _go_unsafe(hub, mon, reason="test: rain"):
    mon.force_unsafe(reason)
    hub._safety_reading = SafetyReading(is_safe=False, reason=reason,
                                        source=mon.name)


async def test_a_paused_run_parks_the_mount_at_an_unsafe_reading_and_stays_paused(
        group_hub, group_store, monkeypatch, bus_lines):
    """ARMED (the owner's ruling of 2026-12-10). The run is paused, then the
    monitor goes unsafe: the paused wait's next tick reads it, says UNSAFE
    (an error line, which pages), records it in the report, stops the guider
    and parks the mount. The pause is NOT ended: the run is still paused and
    nothing is shot. The frame loop's safety gate is not what acted (the
    gate count stands still), and the run is not aborted.

    MUTANT G-TICK and MUTANT G-UNSAFE (`_paused_unsafe_reason` returns None
    at its first line): RED - the mount is never parked.
    """
    monkeypatch.setattr(engine_mod, "PAUSE_GUARD_TICK_S", 0.02)
    mon = _arm_safety(group_hub, group_store)
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    tel = group_hub.devices["telescope"]
    try:
        spy = await _paused_run(night, _plan(stop=False))
        assert eng.running and eng.paused
        assert spy.gates_at_pause >= 1, "premise: the gate ran before"
        assert await tel.get_tracking() is True
        assert await tel.is_parked() is False
        _go_unsafe(group_hub, mon)
        assert await wait_until(lambda: eng._pause_guard_parked,
                                timeout_s=10.0), "the guard never acted"
        assert eng.running and eng.paused
        assert await tel.is_parked() is True
        assert len(night.gates) == spy.gates_at_pause, "the gate was asked"
        assert [m for lvl, m, _s in bus_lines
                if lvl == "error" and "UNSAFE: test: rain while the run is "
                "paused: parking the mount" in m]
        assert [r for r in eng.reporter._safety
                if r["action"] == "pause_park_unsafe"], eng.reporter._safety
        assert len(night.captures) == spy.captures_at_pause
    finally:
        await night.close()


async def test_a_run_resumed_after_the_pause_parked_the_mount_re_acquires_its_target(
        group_hub, group_store, monkeypatch, bus_lines):
    """The mount a paused run's guard parked is put back before the next
    frame: the sky read unsafe while the run was paused, the guard parked the
    mount, the sky cleared, the operator resumed. The first boundary after
    the resume re-acquires the target (an unpark and a goto, tracking on)
    instead of shooting at the park position, and the run goes on to its
    last frame.

    MUTANT G-REACQUIRE (`_reacquire_after_pause_park` returns at its first
    line): RED - no goto after the resume, the mount is left parked.
    """
    monkeypatch.setattr(engine_mod, "PAUSE_GUARD_TICK_S", 0.02)
    mon = _arm_safety(group_hub, group_store)
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    tel = group_hub.devices["telescope"]
    try:
        spy = await _paused_run(night, _plan(stop=False))
        gotos_at_pause = len(night.gotos)
        _go_unsafe(group_hub, mon)
        assert await wait_until(lambda: eng._pause_guard_parked,
                                timeout_s=10.0)
        assert await tel.is_parked() is True
        # the sky clears, and the operator resumes
        mon.force_safe()
        group_hub._safety_reading = SafetyReading(is_safe=True,
                                                  source=mon.name)
        eng.resume()
        night.release()
        assert await night.settle(wall_s=20) is False, "the run did not end"
        assert len(night.gotos) > gotos_at_pause, (
            "the target was not re-acquired after the park")
        assert [m for _l, m, _s in bus_lines
                if "re-acquiring" in m and "after the pause parked the "
                "mount" in m]
        assert len(night.captures) > spy.captures_at_pause
        assert eng._pause_guard_parked is False
    finally:
        await night.close()


async def test_a_paused_run_reacts_to_an_unsafe_reading_at_the_first_boundary_after_resume(
        group_hub, group_store, monkeypatch, bus_lines):
    """ARMED, late, and the control for the test above: the same reading,
    seen only once the run goes on, ends the run before it shoots another
    frame, and parks the mount.

    MUTANT NO-GATE (`_safety_gate` returns at its first line): RED - no
    UNSAFE line, the run shoots on.
    """
    mon = _arm_safety(group_hub, group_store)
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    tel = group_hub.devices["telescope"]
    try:
        spy = await _paused_run(night, _plan(stop=False))
        _go_unsafe(group_hub, mon)
        eng.resume()
        night.release()
        assert await night.settle(wall_s=10) is False, "the run did not end"
        assert len(night.captures) == spy.captures_at_pause, (
            "a frame was shot after the resume, under an unsafe reading")
        assert [m for _l, m, _s in bus_lines
                if "UNSAFE: test: rain" in m and "abort_park_warm" in m]
        assert await tel.is_parked() is True
    finally:
        await night.close()


async def test_a_paused_rig_still_publishes_and_alerts_an_unsafe_reading(
        group_hub, group_store, monkeypatch):
    """ARMED, and notification only: the hub's own poller publishes the
    verdict edge while the run is paused, and a real dispatcher turns it into
    an error alert at a sink that takes safety events (a mock transport). Nothing
    parks or stops the mount; that is the test above.

    MUTANT NO-PUBLISH (`Hub.publish_safety` returns False at its first
    line): RED - no safety event, no alert.
    """
    mon = _arm_safety(group_hub, group_store)
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    sent: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(req.content.decode("utf-8", "replace"))
        return httpx.Response(200, text="ok")

    cfg = AppConfig(alerts=[AlertSink(id="n", kind="ntfy",
                                      url="https://ntfy.sh/topic",
                                      events=["safety"], min_level="warning")])
    disp = AlertDispatcher(bus, lambda: cfg)
    disp._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    q = bus.subscribe()
    task = asyncio.create_task(disp.run())
    try:
        await _paused_run(night, _plan(stop=False))
        assert eng.running and eng.paused
        monkeypatch.setattr(hub_module, "SAFETY_POLL_INTERVAL_S", 0.02)
        group_hub._safety_reading = None
        group_hub._last_safety_key = None
        group_hub.ensure_safety_poller()
        mon.force_unsafe("test: rain")
        edge = {"seen": False}

        def published() -> bool:
            while not q.empty():
                ev = q.get_nowait()
                if (ev.type == "safety" and ev.data.get("is_safe") is False
                        and ev.data.get("reason") == "test: rain"):
                    edge["seen"] = True
            return edge["seen"]

        assert await wait_until(published, timeout_s=5.0), (
            "the hub published no unsafe edge while the run was paused")
        assert await wait_until(
            lambda: any("UNSAFE: test: rain" in s for s in sent),
            timeout_s=5.0), sent
        assert eng.running and eng.paused
    finally:
        if group_hub._safety_task is not None:
            group_hub._safety_task.cancel()
        await disp.stop()
        await asyncio.wait_for(task, 5)
        bus.unsubscribe(q)
        await night.close()


# -------------------------------------------------------------------- dead-man

async def test_today_a_paused_run_sends_no_dead_man_ping_from_the_frame_path(
        group_hub, group_store, monkeypatch):
    """DISARMED TODAY (the frame path only; the next test is the wall clock
    that covers it), and #1388 is the open decision about it. The frame loop
    pings the dead-man once per frame (`_frame_alerts_tick`); a paused run has
    no frame boundary, so the count stands still while the clock moves on.

    MUTANT PAUSE-TICK (`_checkpoint`'s wait becomes a loop of
    `await asyncio.sleep(1.0); await self._frame_alerts_tick()`): RED - the
    count moves.
    """
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    try:
        spy = await _paused_run(night, _plan(stop=False))
        assert eng.running and eng.paused
        assert spy.at_pause["tick"] >= 1, "premise: the frame path ran before"
        night.clock.t += 3 * 3600.0
        await asyncio.sleep(0.05)
        assert eng.running and eng.paused
        assert spy.calls["tick"] == spy.at_pause["tick"], (
            "the frame path pinged while the run was paused")
    finally:
        await night.close()


async def test_a_paused_run_keeps_the_dead_man_ping_going_from_the_wall_clock(
        group_hub, group_store, monkeypatch):
    """ARMED: the external dead-man ping is driven by the dispatcher's own
    wall-clock task (`AlertDispatcher._wallclock_loop`, started by `run`), not
    by frames, so a paused run is not reported dead. The cadence is shrunk
    (interval 0, tick 10 ms); the premise is that no frame-path tick ran, so
    the pings that arrive are the wall clock's. At least three, never an exact
    count.

    MUTANT NO-WALLCLOCK (`run` starts `asyncio.sleep(3600)` where it starts
    `_wallclock_loop`): RED - no ping arrives while the run is paused.
    """
    monkeypatch.setattr(alerting_mod, "DEADMAN_INTERVAL_S", 0.0)
    monkeypatch.setattr(alerting_mod, "_WALLCLOCK_TICK_S", 0.01)
    hits: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        hits.append(str(req.url))
        return httpx.Response(200)

    cfg = AppConfig(deadman_url="https://hc-ping.com/abc")
    disp = AlertDispatcher(EventBus(), lambda: cfg)
    disp._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    task = asyncio.create_task(disp.run())
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    eng.dispatcher = disp
    try:
        spy = await _paused_run(night, _plan(stop=False))
        assert eng.running and eng.paused
        before = len(hits)
        night.clock.t += 3 * 3600.0
        assert await wait_until(lambda: len(hits) >= before + 3,
                                timeout_s=5.0), (
            "no dead-man ping arrived while the run was paused")
        assert spy.calls["tick"] == spy.at_pause["tick"], (
            "premise: the pings were not the frame path's")
        assert eng.running and eng.paused
    finally:
        await disp.stop()
        await asyncio.wait_for(task, 5)
        await night.close()


# --------------------------------------------------------------- the hub's nets

class _FakeTel:
    """A mount with the calls the two nets make (copied from
    test_dawn_park.py and test_sun_watch.py, which another package may edit)."""

    def __init__(self, *, ra=12.0, dec=0.0, tracking=False) -> None:
        self.connected = True
        self.parked = False
        self.park_calls = 0
        self.ra, self.dec, self.tracking = ra, dec, tracking

    async def is_parked(self) -> bool:
        return self.parked

    async def park(self) -> None:
        self.park_calls += 1
        self.parked = True
        self.tracking = False
        self.ra, self.dec = 0.0, 90.0

    async def get_position(self) -> tuple[float, float]:
        return self.ra, self.dec

    async def get_tracking(self) -> bool:
        return self.tracking


class _FakeHub:
    def __init__(self, tel) -> None:
        self.site = {"name": "Ridge Test Site", "latitude": SITE_LAT,
                     "longitude": SITE_LON, "elevation_m": 0.0,
                     "is_default": False, "horizon_min_deg": 10.0}
        self.devices = {"telescope": tel}
        self._motion_lock = asyncio.Lock()
        self.warm_calls: list[str] = []

    def bump_motion_epoch(self) -> None:
        pass

    def busy_lanes(self) -> list[str]:
        return []

    async def warm_camera(self, *, source: str = "user", ramp: bool = True):
        self.warm_calls.append(source)
        return {"active": True}


async def test_a_paused_run_does_not_veto_the_dawn_park(
        group_hub, group_store, monkeypatch, bus_lines):
    """ARMED (aeb2a038): with a REAL run paused, the dawn park's tick, asked
    at an instant the Sun is above its threshold, parks the mount, warms the
    camera and says the run is paused. The run itself stays paused; the net
    does not resume or end it. Complements test_paused_run_is_unguarded.py,
    which asks the veto of a stand-in engine.

    MUTANT DAWN-VETO (`DawnPark._hands_off_reason` returns its "a sequence
    run is in progress" reason for a paused run too, i.e. the `if not
    getattr(eng, "paused", False):` test made `if True:`): RED - no park, no
    warm.
    """
    import astrodeck.sequence.session as sess
    monkeypatch.setattr(sess.session_store, "armed", lambda: None)
    conf = AppConfig()
    monkeypatch.setattr(dawn_park_mod, "config_store",
                        SimpleNamespace(cfg=lambda: conf))
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    try:
        await _paused_run(night, _plan(stop=False))
        assert eng.running and eng.paused
        ts = JUNE_TS
        while sun_altaz(SITE_LAT, SITE_LON, ts)[0] <= 2.0:
            ts += 60.0
        assert sun_altaz(SITE_LAT, SITE_LON, ts)[0] > park_threshold_deg(conf), (
            "premise: the Sun is above the park threshold")
        tel = _FakeTel(tracking=True)
        hub = _FakeHub(tel)
        hub.devices["camera"] = SimpleNamespace(connected=True, can_cool=True)
        await DawnPark(hub, eng, clock=lambda: ts).tick()
        assert tel.park_calls == 1, "a paused run vetoed the dawn park"
        assert hub.warm_calls == ["dawn"]
        assert [m for lvl, m, _s in bus_lines
                if lvl == "warning" and "PAUSED" in m]
        assert eng.running and eng.paused
    finally:
        await night.close()


async def test_a_paused_run_does_not_veto_the_sun_watch(
        group_hub, group_store, monkeypatch, bus_lines):
    """ARMED (#1438): the sun watch's hands-off test reads `running and not
    paused`, as the dawn park's does (aeb2a038). A paused run waits above its
    own stop boundary, safety gate and frame alerts, so with a REAL run paused
    and the tube pointing at the Sun the watch parks the mount and says, with
    an alert, that the run is paused. Until #1438 this test was
    `test_today_a_paused_run_vetoes_the_sun_watch` and pinned the opposite.

    MUTANT SUN-VETO (`SunWatch._hands_off_reason` loses its `and not
    getattr(eng, "paused", False)`): RED - the mount is not parked.
    """
    conf = AppConfig()
    monkeypatch.setattr(sun_watch_mod, "config_store",
                        SimpleNamespace(cfg=lambda: conf))
    monkeypatch.setattr(sun_watch_mod, "sun_radec", lambda ts=None: (0.0, 0.0))
    night = Night(group_hub, monkeypatch)
    eng = night.engine
    try:
        await _paused_run(night, _plan(stop=False))
        assert eng.running and eng.paused
        sep, _ = closest_approach(0.0, 0.0, tracking=True, now=JUNE_TS)
        assert sep < conf.safety.solar_exclusion_deg, (
            "premise: the tube is inside the exclusion cone")
        tel = _FakeTel(ra=0.0, dec=0.0, tracking=True)
        await SunWatch(_FakeHub(tel), eng, clock=lambda: JUNE_TS).tick()
        assert tel.park_calls == 1, "a paused run vetoed the sun watch"
        assert [m for lvl, m, _s in bus_lines
                if lvl == "warning" and "PAUSED" in m]
        assert eng.running and eng.paused
    finally:
        await night.close()


# ------------------------------------------------------------ hold for operator

async def test_today_a_run_held_for_the_operator_guards_nothing_while_it_waits(
        group_hub, group_store, monkeypatch):
    """NOT ARMED, by design of the ruling: nothing is pointed at yet.
    `_hold_for_operator` (an operator STOP that halted the centring goto) is
    `pause()` plus `_checkpoint`, so it waits the way a manual pause does, and
    since #1388 its wait is in ticks too. But the first centring is the one
    that was halted, so no target is tracked: `_paused_stop_reason` has no
    window to judge and the safety monitor is not armed in this plan. The run
    waits in its setup, before any exposure, with the ladder at
    paused_by_operator. While it waits, the clock moves 3 hours past the
    window: no stop-boundary call, no safety gate, no frame tick, nothing
    parked. (The unsafe case of the same wait is the paused-run test above:
    `_checkpoint` is the one wait.)
    """
    def halted_once(who, n, result):
        if n == 1:
            group_hub.bump_motion_epoch(HALT_OPERATOR_STOP)
            return {**result, "centered": False, "aborted": True}
        return result

    night = Night(group_hub, monkeypatch, goto=halted_once)
    eng = night.engine
    try:
        spy = await _paused_run(night, _plan(stop=True),
                                pause_at_first_frame=False)
        assert eng.running and eng.paused
        assert eng.state.get("recovery") == "paused_by_operator"
        assert night.captures == []
        night.clock.t += 3 * 3600.0
        await asyncio.sleep(0.05)
        assert eng.running and eng.paused
        assert spy.calls == spy.at_pause, "a guard was asked during the hold"
        assert len(night.gates) == spy.gates_at_pause, "the gate was asked"
        assert eng._window_closed is False
        assert night.captures == []
    finally:
        await night.close()
