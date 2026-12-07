# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A guiding hold is an event, not per-frame overhead (#1431).

`SequenceEngine._overhead_ema` holds a frame's cadence minus its exposure, and
`_record_frame` leaves a frame out of it when `_frame_had_event` is set: a
dither, a sweep, a flip and a setup are priced elsewhere. The guiding holds
(`_hold_for_guiding`, `_hold_for_unfit_guiding`, `take_guide_retry_spell`) are
all made of `_guide_retry_wait`, which set nothing, so the next banked frame's
cadence carried the whole hold: with the real constants a 600 s spell moves the
average from 12.0 s to `0.9 * 12.0 + 0.1 * 600 = 70.8 s`. The ETA, the flip
gate's frame budget, the group visit bound and the silent-camera bound all read
that average.

The harness is a virtual clock for `engine_mod.time` and a stand-in hub (the
same arithmetic as `test_w10_overhead_ema_excludes_setup.py`, #297), so no real
time passes anywhere and every sample is exact.
"""
from __future__ import annotations

import time as _realtime

import pytest

import astrodeck.sequence.engine as engine_mod
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target
from astrodeck.sequence.engine import (
    DEFAULT_OVERHEAD_S, GUIDE_RETRY_GAP_S, GUIDE_RETRY_WAIT_S,
    OVERHEAD_EMA_ALPHA)


class _Clock:
    """Stand-in for the ``time`` module inside the engine: both ``time()`` and
    ``monotonic()`` read one virtual clock, as `_group_harness.py`'s does."""

    def __init__(self, t0: float) -> None:
        self.t = t0

    def time(self) -> float:
        return self.t

    def monotonic(self) -> float:
        return self.t

    def advance(self, s: float) -> None:
        self.t += s

    def __getattr__(self, name):
        return getattr(_realtime, name)


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    c = _Clock(1_000_000.0)
    monkeypatch.setattr(engine_mod, "time", c)
    return c


EXPOSURE_S = 30.0   # one frame's exposure, virtual
SLOW_FRAME_S = 5.0  # a genuine (non-hold) per-frame overhead, virtual


class _Tel:
    connected = True

    async def is_parked(self) -> bool:
        return False

    async def unpark(self) -> None: ...

    async def set_tracking(self, on: bool) -> None: ...

    async def get_tracking(self) -> bool:
        return True

    async def slew(self, ra: float, dec: float) -> None: ...


class _Hub:
    def __init__(self) -> None:
        self.devices = {"telescope": _Tel(), "focuser": object()}
        self.guider = None
        self.site: dict = {}

    def _check_solar(self, ra, dec, *, force=False) -> None:
        return None

    def require(self, role: str):
        return self.devices[role]


def _target(name: str, ra: float = 6.0, *, count: int = 2) -> Target:
    return Target(name=name, ra_hours=ra, dec_deg=20.0, center=False,
                  autofocus_first=False,
                  steps=[ExposureStep(filter="L", exposure_s=EXPOSURE_S,
                                      count=count)])


def _engine(clock: _Clock, targets, monkeypatch) -> SequenceEngine:
    """An engine whose guiding waits run on the virtual clock: the gates the
    wait calls are no-ops and each mount watch tick advances the clock by the
    span it was asked for, which is what ends the wait."""
    e = SequenceEngine(_Hub())
    e._cfg = None
    e.plan = SequencePlan(name="overhead", guide=False, meridian_flip=False,
                          safety_check=False, autofocus_every=0,
                          dither_every=0, targets=targets)

    async def _noop(*a, **k):
        return None

    async def ticks(target, span):
        clock.advance(span)

    for name in ("_checkpoint", "_safety_gate", "_frame_alerts_tick"):
        monkeypatch.setattr(e, name, _noop)
    monkeypatch.setattr(e, "_enforce_stop_boundary", lambda target: None)
    monkeypatch.setattr(e, "_hold_watch_ticks", ticks)
    return e


def _shoot(e: SequenceEngine, clock: _Clock, ti: int, si: int, target: Target,
           *, gap_s: float) -> None:
    """One capture of ``target``'s ``si``'th frame: begin it, let ``gap_s`` of
    virtual time pass (the whole cadence from the LAST frame's end), then
    record it, the same three calls `_run_step` makes around an exposure."""
    step = target.steps[0]
    e._begin_frame(ti, si, EXPOSURE_S)
    clock.advance(gap_s)
    key = f"{target.id}:{step.id}"
    e._record_frame(key, si, target, step, {})


async def _two_frames_then(e, clock, a, wait):
    """Two back-to-back frames (the first has no prior, the second has zero
    overhead, so the average stays at its seed), then ``wait``. Returns the
    average and the sample count taken just before the wait."""
    await e._setup_target(0, a)
    _shoot(e, clock, 0, 0, a, gap_s=EXPOSURE_S)
    _shoot(e, clock, 0, 1, a, gap_s=EXPOSURE_S)
    assert e._overhead_ema == DEFAULT_OVERHEAD_S, (
        f"premise: two back-to-back frames left the EMA at its seed: "
        f"{e._overhead_ema}")
    assert e._overhead_samples == 0, "premise: no sample was taken"
    before = (e._overhead_ema, e._overhead_samples)
    await wait
    return before


async def test_a_guiding_wait_between_frames_does_not_feed_the_overhead_ema(
        clock, monkeypatch):
    """A 600 s retry spell between two back-to-back frames. The frame after it
    is back-to-back too once guiding is back, but its cadence runs from the
    last frame's end, so it holds the whole wait. The hold must not move the
    average or count as a sample."""
    a = _target("A", count=4)
    e = _engine(clock, [a], monkeypatch)
    t0 = clock.t
    ema0, n0 = await _two_frames_then(
        e, clock, a, e._guide_retry_wait(a, GUIDE_RETRY_WAIT_S))
    assert clock.t - t0 >= GUIDE_RETRY_WAIT_S - 1e-3, (
        "premise: the spell's whole wait passed on the virtual clock")

    _shoot(e, clock, 0, 2, a, gap_s=EXPOSURE_S)

    leaked = round((1 - OVERHEAD_EMA_ALPHA) * ema0
                   + OVERHEAD_EMA_ALPHA * GUIDE_RETRY_WAIT_S, 6)
    assert e._overhead_ema == ema0 and e._overhead_samples == n0, (
        f"the guiding wait leaked into the overhead average: "
        f"ema {e._overhead_ema} (want {ema0}), samples "
        f"{e._overhead_samples} (want {n0}); {leaked} is "
        f"0.9 * {ema0} + 0.1 * {GUIDE_RETRY_WAIT_S:.0f}")


async def test_control_a_genuine_slow_frame_after_the_hold_still_moves_the_ema(
        clock, monkeypatch):
    """CONTROL, green before the change and after. The flag excuses exactly one
    frame: the frame after that one, with a genuine lag and no event, moves the
    average by the lag. A fix that stopped the average ever updating, or left
    the flag set for good, fails here."""
    a = _target("A", count=5)
    e = _engine(clock, [a], monkeypatch)
    await _two_frames_then(
        e, clock, a, e._guide_retry_wait(a, GUIDE_RETRY_WAIT_S))
    _shoot(e, clock, 0, 2, a, gap_s=EXPOSURE_S)         # carries the hold
    ema_before = e._overhead_ema                        # read just before the lag

    _shoot(e, clock, 0, 3, a, gap_s=EXPOSURE_S + SLOW_FRAME_S)

    want = round((1 - OVERHEAD_EMA_ALPHA) * ema_before
                 + OVERHEAD_EMA_ALPHA * SLOW_FRAME_S, 6)
    assert round(e._overhead_ema, 6) == want, (
        f"a genuine slow frame never moved the EMA: "
        f"{round(e._overhead_ema, 6)}, want {want}")


async def _bare_wait(e, a):
    await e._guide_retry_wait(a, GUIDE_RETRY_GAP_S)


async def _hold_for_guiding(e, a):
    e._guiding_recoveries = 0
    await e._hold_for_guiding(a)


async def _hold_for_unfit_guiding(e, a):
    answers = iter([True, True, False])
    e._guide_unfit_now = lambda calibration=False: next(answers)
    await e._hold_for_unfit_guiding(a)


@pytest.mark.parametrize("hold", [_bare_wait, _hold_for_guiding,
                                  _hold_for_unfit_guiding],
                         ids=["bare_wait", "hold_for_guiding",
                              "hold_for_unfit_guiding"])
async def test_every_guiding_hold_marks_the_frame_as_carrying_an_event(
        hold, clock, monkeypatch):
    """The three entry points: `_guide_retry_wait` itself (a 60 s span),
    `_hold_for_guiding` (the short wait between recovery attempts) and
    `_hold_for_unfit_guiding` (ticks of `GUIDE_SETTLE_POLL_S`, then it returns
    because guiding is fit). Each leaves the next banked frame marked."""
    a = _target("A", count=4)
    e = _engine(clock, [a], monkeypatch)
    await e._setup_target(0, a)
    e._frame_had_event = False
    assert e._frame_had_event is False, "premise: no event stands"

    await hold(e, a)

    assert e._frame_had_event is True, (
        "the guiding wait left the next frame unmarked, so its whole length "
        "is taken as per-frame overhead")
