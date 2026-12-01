# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""What a clocked night costs, counted rather than timed (#1292).

The simulated-night harness (`_Clocked` in test_idle_park_hold.py, and
`_Watched` on top of it) ran a whole night on a fake clock and cost 20 to 45 s
of real CPU for the longest of them, enough to fail two unrelated pull
requests on CI's slower runners. Three things made it so, and each is pinned
here by a count, never by a time:

* the clock's driver polled, one look per event-loop turn, so a night held the
  loop at 100% CPU (5.7 million turns for a 55 frame night) and starved the
  worker threads that do each frame's analysis of the interpreter;
* every target's setup asked for its own observing window, a night of astropy
  sun and moon work in a worker thread, and the engine threw the answer away
  unread;
* every frame was the sim's full 1216 x 912 sensor, rendered, stretched,
  JPEG-encoded, star-measured and cloud-scored in threads, for a night that
  asserts on no pixel.

The event times these nights assert were diffed before and after on all 183
tests that build a clocked night; see the work package report.
"""
from __future__ import annotations

import astrodeck.catalog.visibility as visibility_mod

from test_idle_park_hold import (  # noqa: F401 (fixtures and harness)
    _Clocked, _constraint_waiter, _plan, _ra_at, _target, sim_hub, temp_store)

#: A night's driver looks at the engine tasks when one parks or ends. It may
#: look a little more often than that (a look that finds a task still running
#: waits for its next park), never once per loop turn.
LOOKS_PER_PARK = 2
LOOKS_SLACK = 10


async def _a_constraint_wait_night(sim_hub, monkeypatch) -> _Clocked:
    """Alpha shoots one frame, then Bravo waits on its hour-angle window for
    the rest of 900 fake seconds: about 170 five second ticks."""
    run = _Clocked(sim_hub, monkeypatch, horizon_s=900.0)
    a = _target("Alpha", _ra_at(-3.0, run.t0), 20.0)
    b = _constraint_waiter("Bravo", run.t0)
    try:
        await run.night(_plan(a, b))
    finally:
        await run.close()
    return run


async def test_the_driver_looks_about_as_often_as_a_task_parks(sim_hub,
                                                              monkeypatch):
    """A night's driver is woken by the events that can change its answer, so
    its looks are bounded by the parks and ends it is told about.

    Mutant "the driver polls" (the ``await asyncio.wait_for(self._changed.
    wait(), DRIVE_RECHECK_S)`` of `_Clocked._drive` made ``await
    self._real_sleep(0)``, a look per loop turn as it was): RED, observed -
        AssertionError: the driver looked 18079 times for 179 parks: it is
        polling
    """
    run = await _a_constraint_wait_night(sim_hub, monkeypatch)
    assert run.parks >= 150, (
        f"premise: the night must be the long wait it is built to be, "
        f"{run.parks} parks")
    assert run.drive_scans <= LOOKS_PER_PARK * run.parks + LOOKS_SLACK, (
        f"the driver looked {run.drive_scans} times for {run.parks} parks: "
        f"it is polling")


async def test_a_night_computes_no_target_window(sim_hub, monkeypatch):
    """Setting a target up asks `flows.tonight.target_own_window` for its
    window, which computes the night's sun and moon; the harness answers it
    with nothing, the answer the engine already reads as "nothing to wait
    for". No night here asks the real computation, however many targets it
    sets up.

    Mutant "the real window" (the ``monkeypatch.setattr(tonight_mod,
    "target_own_window", ...)`` of `_Clocked.__init__` removed): RED,
    observed -
        AssertionError: 2 real window computations in a night that sets up
        two targets
    """
    computed: list[tuple] = []
    real = visibility_mod.compute_night

    def spy(*args, **kwargs):
        computed.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(visibility_mod, "compute_night", spy)
    run = _Clocked(sim_hub, monkeypatch, horizon_s=300.0)
    a = _target("Alpha", _ra_at(-3.0, run.t0), 20.0)
    b = _target("Bravo", _ra_at(-2.5, run.t0), 20.0)
    c = _constraint_waiter("Charlie", run.t0)
    try:
        await run.night(_plan(a, b, c))
        assert len(run.exposure_starts) >= 2, (
            f"premise: both targets must have been set up and shot: "
            f"{run.exposure_starts}")
    finally:
        await run.close()
    assert computed == [], (
        f"{len(computed)} real window computations in a night that sets up "
        f"two targets")


async def test_a_night_frame_is_small(sim_hub, monkeypatch):
    """A frame of a clocked night is a sixteenth of the sim's default sensor,
    so the per-pixel work of the preview pipeline is too.

    Mutant "the full sensor" (the two ``camera.sensor_...`` assignments of
    `_Clocked.__init__` removed): RED, observed -
        AssertionError: a night's frame is 1108992 px; the sim's default
        sensor is 1216 x 912
    """
    run = _Clocked(sim_hub, monkeypatch, horizon_s=60.0)
    try:
        await sim_hub.capture(1.0, 100, 0)
        pixels = int(sim_hub.last_frame.data.size)
    finally:
        await run.close()
    assert pixels <= 1216 * 912 // 16, (
        f"a night's frame is {pixels} px; the sim's default sensor is "
        f"1216 x 912")
