# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""An `unsafe` stop has a typed cause, stored with its time on the session,
and auto-resume waits only when the sky says so (#1354).

WHAT WAS WRONG. A run's `unsafe` ending had no cause a program could read:
the arm waited RETRY_INTERVAL_S after EVERY `unsafe` stop it watched end
(#1308), a link that dropped out and did not come back included, and it read
the stop from the live state of an engine it happened to watch, so a run that
began and ended inside one tick, or a stop from before the process started,
was never waited out.

WHAT IT DOES NOW. `SafetyAbort` carries a `stop_kind` (`CloudHoldExceeded`,
`SafetyMonitorStop`, `DeviceLinkStop`, `PositionUnknownStop`, else other).
`_finalize_report` stores `{reason, kind, ts}` on the session
(`Session.last_stop`). The arm reads that record: every kind but a link stop
waits one interval. For a stop stamped inside a run the arm watched, the
interval counts from the first idle tick after it (the wind-down is not part
of the wait); for a stop the arm did not watch, from the stop's own stamp.
The deadline is fixed once per stop, so a stamp ahead of the clock holds one
interval and no longer.

THE CLOCKS. The engine half brackets `time.time()` around the run, which
holds in any zone and at any hour. The arm half pins the arm's clock as the
`rig` fixture does and stamps every record relative to it; no engine-stamped
session is put in front of a pinned-clock arm. The site is made up.

MUTANTS (applied by the mutant tool to byte backups):

* the cloud hold raising a bare SafetyAbort again
* `_timeout_abort` classed as a link stop
* `_reconnect_gate` raising a bare SafetyAbort
* `_on_unsafe`'s roof-close raise bare
* `_finalize_report` recording no kind
* `NO_WAIT_STOP_KINDS` empty, and widened to the cloud hold
* the future-stamp guard dropped, the latch dropped
* the wait measured from the tick, the watched base dropped
* the lower bound of the watched stretch dropped, an unknown lower edge
  taken as outside, a known lower edge taken as outside
"""
from __future__ import annotations

import asyncio
import time

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.models import ExposureStep, Target
from astrodeck.sequence.resume_arm import CHECK_INTERVAL_S, RETRY_INTERVAL_S
from astrodeck.sequence.session import session_store

from _simhub import sim_hub  # noqa: F401 (the fixture `rig` asks for)
from test_w13_2_resume_set_target import (  # noqa: F401
    M31, _dark_clock, _moved, _said, _session, _target, rig)


# ------------------------------------------------------------ the engine half

@pytest.fixture
async def engine_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    cfg = hub_module.config_store.cfg()
    monkeypatch.setattr(cfg.safety, "solar_avoidance", False)
    monkeypatch.setattr(cfg.site, "latitude", 43.7123)
    monkeypatch.setattr(cfg.site, "longitude", -81.4561)
    monkeypatch.setattr(cfg.site, "is_default", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


async def wait_for(predicate, timeout=60.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


def _engine_plan(name, count=400) -> SequencePlan:
    target = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
                    autofocus_first=False,
                    steps=[ExposureStep(filter="L", exposure_s=0.05,
                                        count=count)])
    return SequencePlan(name=name, guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        targets=[target])


async def _end_by_raising(engine_hub, name, exc):
    """A real run whose scheduler raises ``exc``: the engine's own terminal
    arm for that exception runs, with the real wind-down. Returns the engine
    and the id of the run's session (``eng._session`` is None once it ends)."""
    eng = SequenceEngine(engine_hub)

    async def boom(plan):
        raise exc

    eng._run_scheduled = boom
    eng.start(_engine_plan(name))
    sid = eng._session.id
    assert await wait_for(lambda: not eng.running), "the run never ended"
    return eng, sid


@pytest.mark.parametrize("name, exc_name, message, kind", [
    ("cloud", "CloudHoldExceeded", "cloud hold exceeded 45 min - parking",
     "cloud_hold"),
    ("safety", "SafetyMonitorStop",
     "unsafe for over 20 min (roof stays closed): clouds", "safety"),
    ("link", "DeviceLinkStop",
     "camera dropped out and did not come back after 2 reconnect attempts",
     "link"),
    ("other", "SafetyAbort", "x", "other"),
])
async def test_each_stop_type_stores_its_kind(engine_hub, name, exc_name,
                                              message, kind):
    """Each way of ending `unsafe` is told apart by its TYPE and stored on
    the session with the clock time; the published end_reason and end_cause
    are what they were."""
    exc = getattr(engine_mod, exc_name)(message)
    before = time.time()
    eng, sid = await _end_by_raising(engine_hub, f"w1354-{name}", exc)
    after = time.time()

    last = session_store.load(sid).last_stop
    assert set(last) == {"reason", "kind", "ts"}, last
    assert last["reason"] == "unsafe", last
    assert last["kind"] == kind, last
    assert before <= last["ts"] <= after, (before, last, after)
    assert eng.state["end_reason"] == "unsafe", eng.state
    assert eng.state["end_cause"] == message, eng.state


async def test_a_position_unknown_stop_records_its_kind_and_disarms(
        engine_hub):
    """The mount's position unknown is its own kind, and the disarm that
    type has always made is kept."""
    exc = engine_mod.PositionUnknownStop(engine_mod.POSITION_UNKNOWN_STOP)
    eng, sid = await _end_by_raising(engine_hub, "w1354-position", exc)

    saved = session_store.load(sid)
    assert saved.last_stop["reason"] == "unsafe", saved.last_stop
    assert saved.last_stop["kind"] == "position_unknown", saved.last_stop
    assert saved.auto_resume is False, "the position-unknown disarm is kept"


async def test_a_non_unsafe_ending_records_reason_and_no_kind(engine_hub):
    """Every ending records itself; only an `unsafe` one has a kind."""
    eng = SequenceEngine(engine_hub)
    eng.start(_engine_plan("w1354-abort"))
    sid = eng._session.id
    assert await wait_for(lambda: eng._frames_done >= 1), "premise: shooting"
    await eng.abort()
    assert await wait_for(lambda: not eng.running), "the run never ended"

    last = session_store.load(sid).last_stop
    assert last["reason"] == "aborted", last
    assert last["kind"] is None, last


async def test_a_bounded_expiry_is_not_a_link_stop():
    """CONTROL (the coordinator's ruling): a device call that ran past its
    bound is a plain SafetyAbort, kind other, and waits the interval as it
    always did. Only `_reconnect_gate`'s give-up is a link stop."""
    async def never():
        await asyncio.Event().wait()

    with pytest.raises(engine_mod.SafetyAbort) as ei:
        await engine_mod._bounded(never(), 0.01, "the mount")

    assert type(ei.value) is engine_mod.SafetyAbort, type(ei.value)
    assert ei.value.stop_kind == engine_mod.STOP_OTHER, ei.value.stop_kind


# ------------------------------------------------------------------ the arm half

async def _watched_stop(rig, t, *, kind="cloud_hold", running_s=0.0,
                        end_reason="unsafe", stamp=True) -> float:
    """Let the arm watch a run live from ``t`` to ``t + running_s``, end it
    the way the engine ends one, stamp the armed session's stored stop record
    ten seconds after ``t`` (``stamp`` False leaves the record alone: the run
    of another session, or a flow started by hand), and return the clock of
    the first tick that sees the engine idle.

    Copied from `_run_then_stop` of `test_w13_2_resume_set_target.py` and
    extended with ``running_s``, the wind-down the arm ticks through."""
    task = asyncio.get_running_loop().create_future()
    rig.engine._task = task         # ``running`` reads the run's task
    at = t
    while at <= t + running_s:
        await rig.tick_at(at)
        assert rig.engine.running, "premise: the run is live"
        at += CHECK_INTERVAL_S
    task.set_result(None)
    if end_reason == "unsafe":
        rig.engine._set_state(state="aborted", end_reason="unsafe",
                              detail="cloud hold exceeded 45 min - parking",
                              schedule=None, session=None)
    else:
        rig.engine._set_state(state="complete", end_reason=end_reason,
                              schedule=None, session=None)
    if stamp:
        armed = session_store.armed()
        assert armed is not None, "premise: a session is armed"
        armed.note_stop(end_reason, kind, t + 10.0)
        session_store.save(armed)
    assert not rig.engine.running, "premise: the run is over"
    return t + running_s + CHECK_INTERVAL_S


def _stored(stop_ts, kind):
    """The armed session, carrying a stop record stamped ``stop_ts``."""
    session = _session([_target("t-a", "Veil", *M31)])
    session.note_stop("unsafe", kind, stop_ts)
    session_store.save(session)
    return session


@pytest.mark.parametrize("kind", ["cloud_hold", "safety", "other"])
async def test_a_sky_stop_makes_no_move_before_the_interval(rig, kind):
    """The arm never saw a run, so the wait counts from the stamp, thirty
    seconds before the first tick: no solve, slew or start at the first tick
    or one second before the interval, the start at the interval."""
    clock = _dark_clock(rig.hub.site)
    stop_ts = clock - 30.0
    _stored(stop_ts, kind)

    await rig.tick_at(clock)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(stop_ts + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(stop_ts + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert stop_ts + RETRY_INTERVAL_S == clock + 570.0


async def test_a_link_stop_resumes_at_once(rig):
    """A link that dropped out and did not come back is not a sky: the first
    tick starts, and no waiting line is said."""
    clock = _dark_clock(rig.hub.site)
    _stored(clock - 30.0, "link")

    await rig.tick_at(clock)

    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert not _said(rig, "waits"), _said(rig, "waits")
    assert rig.arm.hold is None, rig.arm.hold


async def test_a_stop_from_before_this_process_is_waited_out(rig):
    """A record 60 s old, in front of an arm that never saw a run: the arm
    waits the remaining 540 s from its first tick, not a fresh 600 s."""
    clock = _dark_clock(rig.hub.site)
    stop_ts = clock - 60.0
    _stored(stop_ts, "cloud_hold")

    await rig.tick_at(clock)
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == stop_ts + RETRY_INTERVAL_S, hold
    assert len(_said(rig, "waits 9 min", "info")) == 1, _said(rig, "waits")

    await rig.tick_at(stop_ts + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(stop_ts + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)


async def test_a_run_that_began_and_ended_inside_one_tick_is_waited_out(rig):
    """The arm ticked once with nothing armed, a run began and ended before
    the next tick, and it stamped a stop thirty seconds before that tick:
    the stop is waited out from its stamp."""
    clock = _dark_clock(rig.hub.site)
    await rig.tick_at(clock - 60.0)
    stop_ts = clock - 30.0
    _stored(stop_ts, "safety")

    await rig.tick_at(clock)
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == stop_ts + RETRY_INTERVAL_S, hold

    await rig.tick_at(stop_ts + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(stop_ts + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)


async def test_a_record_from_the_future_cannot_hold_longer_than_one_interval(
        rig):
    """A stamp an hour ahead of the clock is held one interval from the first
    tick it is seen, and no longer: the deadline is fixed once, not
    recomputed from the clock on every tick (which would slide)."""
    clock = _dark_clock(rig.hub.site)
    _stored(clock + 3600.0, "cloud_hold")

    await rig.tick_at(clock)
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == clock + RETRY_INTERVAL_S, hold

    await rig.tick_at(clock + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(clock + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)


async def test_an_old_record_imposes_no_wait(rig):
    """A stop older than the interval is over: the first tick starts."""
    clock = _dark_clock(rig.hub.site)
    _stored(clock - 3 * RETRY_INTERVAL_S, "cloud_hold")

    await rig.tick_at(clock)

    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert not _said(rig, "waits"), _said(rig, "waits")


async def test_the_wait_is_said_once_per_stop(rig):
    """The wait is a level held every tick, and its line is said once."""
    clock = _dark_clock(rig.hub.site)
    _stored(clock - 30.0, "cloud_hold")

    for k in range(4):
        await rig.tick_at(clock + k * CHECK_INTERVAL_S)

    assert _moved(rig) == ([], [], []), _moved(rig)
    assert len(_said(rig, "waits", "info")) == 1, _said(rig, "waits")


async def test_a_wind_down_the_arm_watched_is_not_counted_in_the_wait(rig):
    """The arm ticked idle, then watched a run for ten minutes of wind-down.
    The stamp, taken at the finalize, is inside that stretch, so the interval
    counts from the first idle tick after the run, never from the stamp (which
    would give the whole wind-down away)."""
    t = _dark_clock(rig.hub.site)
    await rig.tick_at(t - CHECK_INTERVAL_S)
    assert rig.arm._last_idle_at == t - CHECK_INTERVAL_S
    session_store.save(_session([_target("t-a", "Veil", *M31)]))

    seen = await _watched_stop(rig, t, kind="cloud_hold", running_s=600.0)
    assert seen == t + 660.0
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(seen)
    assert rig.arm._watched == (t - CHECK_INTERVAL_S, seen), rig.arm._watched
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == seen + RETRY_INTERVAL_S, hold

    await rig.tick_at(seen + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(seen + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)


async def test_another_run_ending_does_not_delay_a_session_whose_stop_is_old(
        rig):
    """The arm watched a run end, but not the run that made this session's
    record, which is older than the stretch it watched: the record is judged
    by its own stamp, long past, so the attempt is made at once and no
    "stopped as unsafe" line is said."""
    t = _dark_clock(rig.hub.site)
    idle = t - CHECK_INTERVAL_S
    await rig.tick_at(idle)
    assert rig.arm._last_idle_at == idle
    _stored(idle - 1800.0, "cloud_hold")

    seen = await _watched_stop(rig, t, running_s=0.0,
                               end_reason="incomplete", stamp=False)
    assert seen == t + CHECK_INTERVAL_S

    await rig.tick_at(seen)

    assert rig.arm._watched == (idle, seen), rig.arm._watched
    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert rig.gotos == [(M31[0], M31[1])], rig.gotos
    assert rig.arm.hold is None or "waits" not in rig.arm.hold["reason"], (
        rig.arm.hold)
    assert _said(rig, "waits") == [], _said(rig, "waits")


# ------------------------------------- the engine's word for a watched run

async def _expect_the_wait_from(rig, seen):
    """The arm holds from ``seen`` for one interval and starts at its end."""
    await rig.tick_at(seen)
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == seen + RETRY_INTERVAL_S, hold

    await rig.tick_at(seen + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)

    await rig.tick_at(seen + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)


@pytest.mark.parametrize("stored", [None, "incomplete", "dawn_cutoff"])
async def test_a_watched_unsafe_run_whose_record_does_not_say_so_is_waited_out(
        rig, stored):
    """The engine said ``unsafe`` for the run the arm watched, but the armed
    session's file does not: nothing was saved (the save failed, or a flow
    started by hand), or the run was finalized earlier and the abort came
    after. The engine's word is the floor under the record: one interval
    from the first idle tick."""
    t = _dark_clock(rig.hub.site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))

    seen = await _watched_stop(rig, t, stamp=False)
    if stored is not None:
        armed = session_store.armed()
        armed.note_stop(stored, None, t + 10.0)
        session_store.save(armed)

    await _expect_the_wait_from(rig, seen)


async def test_another_run_ending_unsafe_is_waited_out_whatever_the_record_says(
        rig):
    """The mirror of the old-record case: the arm watches a run end
    ``unsafe`` that is not the armed session's, whose record is old. The sky
    stopped that run, so the first attempt waits all the same."""
    t = _dark_clock(rig.hub.site)
    idle = t - CHECK_INTERVAL_S
    await rig.tick_at(idle)
    _stored(idle - 1800.0, "cloud_hold")

    seen = await _watched_stop(rig, t, stamp=False)

    await _expect_the_wait_from(rig, seen)


@pytest.mark.parametrize("idle_before", [True, False])
async def test_a_watched_link_stop_resumes_at_once(rig, idle_before):
    """CONTROL: a link stop the arm watched, with its record stamped inside
    the stretch it watched, is not waited out, with or without an idle tick
    before the run (a run live at the arm's first tick has no lower edge)."""
    t = _dark_clock(rig.hub.site)
    if idle_before:
        await rig.tick_at(t - CHECK_INTERVAL_S)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))

    seen = await _watched_stop(rig, t, kind="link")
    await rig.tick_at(seen)

    assert rig.arm._watched_unsafe is True, "premise: the engine said unsafe"
    assert (rig.arm._watched[0] is None) is (not idle_before), rig.arm._watched
    assert rig.starts == ["s-w13-2"], _moved(rig)
    assert not _said(rig, "waits"), _said(rig, "waits")


async def test_an_old_link_record_does_not_excuse_the_watched_stop(rig):
    """A link record older than the stretch the arm watched is not that
    run's stop: the run the engine called unsafe is waited out."""
    t = _dark_clock(rig.hub.site)
    idle = t - CHECK_INTERVAL_S
    await rig.tick_at(idle)
    _stored(idle - 1800.0, "link")

    seen = await _watched_stop(rig, t, stamp=False)

    await _expect_the_wait_from(rig, seen)


async def test_a_later_link_record_does_not_excuse_the_watched_stop(rig):
    """A link record stamped after the first idle tick (a clock stepped, or
    another clock) is not the watched run's own stop: the run the engine
    called unsafe is waited out."""
    t = _dark_clock(rig.hub.site)
    session_store.save(_session([_target("t-a", "Veil", *M31)]))
    seen = await _watched_stop(rig, t, stamp=False)
    armed = session_store.armed()
    armed.note_stop("unsafe", "link", seen + 30.0)
    session_store.save(armed)

    await _expect_the_wait_from(rig, seen)


@pytest.mark.parametrize("stamp", ["missing", None, "soon", float("nan"),
                                   float("inf")])
async def test_an_unsafe_record_with_no_usable_stamp_is_waited_from_first_sight(
        rig, stamp):
    """A hand-edited record that says a sky stopped the run and not when is
    waited from the tick that first sees it, one interval and no more."""
    clock = _dark_clock(rig.hub.site)
    session = _session([_target("t-a", "Veil", *M31)])
    record = {"reason": "unsafe", "kind": "cloud_hold"}
    if stamp != "missing":
        record["ts"] = stamp
    session.last_stop = record
    session_store.save(session)

    await rig.tick_at(clock)
    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == clock + RETRY_INTERVAL_S, hold

    await rig.tick_at(clock + RETRY_INTERVAL_S - 1.0)
    assert _moved(rig) == ([], [], []), _moved(rig)
    await rig.tick_at(clock + RETRY_INTERVAL_S)
    assert rig.starts == ["s-w13-2"], _moved(rig)


async def test_a_record_whose_kind_is_not_a_word_does_not_break_the_tick(rig):
    """A kind that is a list is not a link stop, and the tick does not raise
    over it: the stop is waited out from its stamp."""
    clock = _dark_clock(rig.hub.site)
    session = _session([_target("t-a", "Veil", *M31)])
    session.last_stop = {"reason": "unsafe", "kind": ["link"],
                         "ts": clock - 30.0}
    session_store.save(session)

    await rig.tick_at(clock)

    assert _moved(rig) == ([], [], []), _moved(rig)
    hold = rig.arm.hold
    assert hold is not None, "the arm did not hold"
    assert hold["retry_at"] == clock - 30.0 + RETRY_INTERVAL_S, hold
