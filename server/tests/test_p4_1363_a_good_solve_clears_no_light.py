# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1363: every solve path that can set the no-light verdict clears it when it
solves.

The verdict (``solve/light.py``, ``no_light_just_now``) is set by a failed
solve and vetoes an autofocus sweep for 300 s. Since WP 13.3 a good
``solve_and_sync`` forgets it; the rotator sync, the rotator sign calibration,
the rotator self-test, the rotate-to-PA loop, the polar alignment's solve and
the guide-scope offset's imaging frame set it on a failure and did not forget
it on a success, so a sweep could be skipped under a sky that had just solved.

Each case sets the verdict through the real ``failed_solve_error`` (the call
every solve path makes), runs one path to a good solve, and asks the verdict
memory. The verdict clock is the pinned one of
``test_w9_1c_no_sweep_after_no_light`` and is never moved: nothing here reads
the wall clock, a site or the Sun, and the site is made up.

The static half (a seventh path cannot be added without the call) is
``test_failed_solve_says_no_light.py::
test_every_path_that_can_set_the_verdict_clears_it``.
"""
from __future__ import annotations

import pytest

import astrodeck.providers as providers
from astrodeck.devices.base import DeviceError
from astrodeck.solve import light
from astrodeck.solve.base import SolveResult

# THE DELIBERATE EXCEPTION to the no-import-from-a-test-module rule, these four
# names only: the autouse verdict-memory fixture, the failed-solve helper, the
# pinned clock and the sim hub.
from test_w9_1c_no_sweep_after_no_light import (  # noqa: F401
    _clean_verdict_memory, _fail_with, clock, sim_hub)


class _Solver:
    """A scripted plate solver: always solves, or reports no usable angle."""
    name = "scripted"

    def __init__(self, *, rotation_known: bool = True):
        self.rotation_known = rotation_known

    async def solve(self, path, **kw):
        return SolveResult(True, ra_hours=5.5, dec_deg=-5.0,
                           rotation_deg=10.0, pixel_scale_arcsec=1.5,
                           rotation_known=self.rotation_known, message="ok")


class _GuideFailsMainSolves:
    """ASTAP, scripted so the imaging frame solves and the guide frame does
    not (the shape of ``_GuideFailsMainSolves`` in
    ``test_failed_solve_says_no_light.py``)."""
    name = "half-failing"

    async def solve(self, path, **kw):
        if "guide_offset_guide" in str(path):
            return SolveResult(False, message="Not enough stars.")
        return SolveResult(True, ra_hours=5.5, dec_deg=-5.0,
                           rotation_deg=10.0, pixel_scale_arcsec=1.5,
                           message="main ok")


def _sim_solver_only(monkeypatch) -> None:
    """No real ASTAP on this box or CI's: the sim hub solves with its own."""
    monkeypatch.setattr(providers, "find_astap", lambda: None)


def _sky_pa(hub) -> float:
    rig = hub.sim_rig
    return (rig.rotator_mech_deg + rig.rotator_pa_offset_deg) % 360.0


async def _sync_rotator_to_sky(hub, monkeypatch):
    _sim_solver_only(monkeypatch)
    await hub.sync_rotator_to_sky(exposure_s=0.05)


async def _learn_rotator_sign(hub, monkeypatch):
    _sim_solver_only(monkeypatch)
    hub._rotator_sky_sign = None
    hub.sim_rig.rotator_mech_deg = 40.0
    await hub.learn_rotator_sign(step_deg=2.0)


async def _rotator_self_test(hub, monkeypatch):
    _sim_solver_only(monkeypatch)
    await hub.rotator_self_test(step_deg=20.0)


async def _rotate_to_pa(hub, monkeypatch):
    _sim_solver_only(monkeypatch)
    await hub.rotate_to_pa(_sky_pa(hub), exposure_s=0.05)


async def _polar_capture_and_solve(hub, monkeypatch):
    from astrodeck.polar import native
    session = type("S", (), {"solve_settings": {
        "exposure_s": 0.05, "gain": 200, "offset": 30, "binning": 2,
        "filter": None}})()
    await native._capture_and_solve(hub, _Solver(), session)


async def _measure_guide_offset(hub, monkeypatch):
    monkeypatch.setattr(providers, "pick_solver", lambda h: _Solver())
    out = await hub.measure_guide_offset(exposure_s=0.05,
                                         guide_exposure_s=0.05)
    assert out["main"]["ok"] and out["guide"]["ok"], out


async def _solve_and_sync(hub, monkeypatch):
    _sim_solver_only(monkeypatch)
    await hub.solve_and_sync(0.05)


PATHS = {
    "sync_rotator_to_sky": _sync_rotator_to_sky,
    "learn_rotator_sign": _learn_rotator_sign,
    "rotator_self_test": _rotator_self_test,
    "rotate_to_pa": _rotate_to_pa,
    "polar_capture_and_solve": _polar_capture_and_solve,
    "measure_guide_offset": _measure_guide_offset,
    # The control that passes before the change: it cleared since WP 13.3.
    "solve_and_sync": _solve_and_sync,
}


@pytest.mark.parametrize("path", sorted(PATHS))
async def test_each_solve_path_clears_the_verdict(path, sim_hub, monkeypatch):
    await _fail_with(monkeypatch, light.NO_LIGHT, sim_hub)
    assert light.no_light_just_now(sim_hub) == light.NO_LIGHT_WORDS, (
        "premise: a failed solve's no-light verdict stands")

    await PATHS[path](sim_hub, monkeypatch)

    assert light.no_light_just_now(sim_hub) is None, (
        f"{path} solved and left the no-light verdict standing")


async def test_a_solve_with_no_usable_angle_still_clears(sim_hub, monkeypatch):
    """The solve worked; only its position angle was unusable. The optic saw
    sky, so the verdict goes even though the call then raises."""
    monkeypatch.setattr(providers, "pick_solver",
                        lambda h: _Solver(rotation_known=False))
    await _fail_with(monkeypatch, light.NO_LIGHT, sim_hub)

    with pytest.raises(DeviceError, match="no usable position angle"):
        await sim_hub.sync_rotator_to_sky(exposure_s=0.05)

    assert light.no_light_just_now(sim_hub) is None


async def test_a_solved_main_frame_clears_even_when_the_guide_frame_fails(
        sim_hub, monkeypatch):
    """The imaging optic solved, so it saw sky; the guide frame failing says
    nothing about the imaging optic (the guide scope has its own glass)."""
    monkeypatch.setattr(providers, "pick_solver",
                        lambda h: _GuideFailsMainSolves())
    await _fail_with(monkeypatch, light.NO_LIGHT, sim_hub)

    out = await sim_hub.measure_guide_offset(exposure_s=0.05,
                                             guide_exposure_s=0.05)

    assert out["offset"] is None, out
    assert light.no_light_just_now(sim_hub) is None
