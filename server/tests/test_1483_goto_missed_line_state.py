# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1483: the "goto did not arrive" warning says whether the mount was still
slewing and whether it was tracking at the moment the goto was judged
finished, as yes or no and nothing else.

The REAL ``Hub.goto_and_center`` on the sim hub with only ``slew`` scripted
(the helpers of test_860_hub_goto_not_arrived, whose autouse sun-cone fixture
is imported so it applies here too).
"""
from __future__ import annotations

from _humanizer_mirror import CLIP_AT
from _simhub import sim_hub  # noqa: F401 (fixture import)
from test_850_hub_sync_refused import (FAR_DEC, FAR_RA, DEC, RA,
                                       _assert_surfaced_ok)
from test_860_hub_goto_not_arrived import (  # noqa: F401 (autouse fixture)
    _cone_disarmed_with_the_sun_on_the_target, _missed_lines,
    _scripted_slews, _solver)


async def test_the_missed_goto_line_carries_the_slewing_and_tracking_flags(
        sim_hub, monkeypatch, bus_lines):
    """Every centring slew stalls with the mount at rest and tracking on: the
    line says so, in booleans, and within the UI's whole-line budget.

    NAMED MUTANT L1 "flags dropped" (``slewing=slewing_now, tracking=
    tracking_now`` removed from the `_goto_missed_line` call in
    `goto_and_center`): RED, ``'; slewing no; tracking yes' not in ...``.
    """
    _solver(monkeypatch, FAR_RA, FAR_DEC)
    _scripted_slews(sim_hub, monkeypatch, ["miss"])

    await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)

    lines = _missed_lines(bus_lines)
    assert len(lines) == 2, lines
    for _lvl, m, _src in lines:
        assert "; slewing no; tracking yes)" in m, m
        assert len(m) <= CLIP_AT, (len(m), m)
        _assert_surfaced_ok(m, (RA, DEC), (FAR_RA, FAR_DEC))


async def test_the_flags_are_read_before_the_re_track(sim_hub, monkeypatch,
                                                      bus_lines):
    """A halt that left tracking OFF is what the line must show: the flag is
    read before `_retrack_after_missed_goto` turns it back on.

    NAMED MUTANT L2 "tracking read as always on" (``tracking_now = await
    self._ask_flag(tel.get_tracking)`` made ``tracking_now = True``): RED,
    ``tracking yes`` where the mount said no.
    """
    _solver(monkeypatch, FAR_RA, FAR_DEC)
    taken = _scripted_slews(sim_hub, monkeypatch, ["miss"])
    scripted = sim_hub.devices["telescope"].slew

    async def halt_stops_tracking(ra_hours, dec_deg):
        await sim_hub.devices["telescope"].set_tracking(False)
        await scripted(ra_hours, dec_deg)
    monkeypatch.setattr(sim_hub.devices["telescope"], "slew",
                        halt_stops_tracking)

    await sim_hub.goto_and_center(RA, DEC, solve_exposure_s=0.05)

    lines = _missed_lines(bus_lines)
    assert taken and lines, (taken, lines)
    assert "; slewing no; tracking no)" in lines[0][1], lines[0]
