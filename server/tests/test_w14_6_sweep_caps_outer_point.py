# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 14.6 (#1306, #1369): a sweep whose outer points do not measure shrinks
itself instead of failing, through the REAL host loop and the REAL Rust state
machine on the clocked harness.

THE NIGHT. 2026-10-19 00:32, 56 steps x 4 around 11170, 433 stars at the start.
The sizing rule puts the outer point at 8x the focus size, a size this field
cannot show: +224, +168 and +112 held one star each, +56 and the centre
measured, and the engine failed `not_enough_spread` with one point on its high
side, a sweep and a second probe before the retry of #1304 rescued the night.
The field measures out to about 84 steps either side and not beyond, so no
visiting order of a 56 step grid can give it the two points per side a fit
needs; what the sweep needs is a smaller step, found INSIDE the sweep.

WHAT IS PINNED. The exposure and device-move lists are exact, because they ARE
the behaviour: which positions were exposed, in what order, and that none was
reached moving outward (the harness's focuser has backlash: an outward arrival
leaves the tube short of the commanded count, so `physical == commanded` at the
shutter is the one-direction rule, measured). Counts of moves and exposures,
never seconds, so none of it depends on a clock, the hour or the time zone.

WHERE EACH PIECE IS PROVED. These tests carry the `native` marker: the wheel
is what shrinks the sweep, and the `native` job builds it. The host's half (it
follows the machine's geometry, it degrades on an engine without the cap, it
takes no frame at the engine's restore move) is proved without the wheel in
`test_w14_6_host_follows_the_engine_cap.py`, in the ordinary shards.

THE RECORDING. `MAIN_*` below were recorded from the tree this change was
made on, before the change (the same field through `run_native_autofocus` with
the shipped wheel), and are what "a field that measures everywhere is
byte-identical to main" compares against.
"""
from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass

import pytest

import _focus_clock as fc
import astrodeck.config as config_mod
from astrodeck.config import save_focus_calibration
from astrodeck.events import bus
from astrodeck.focus import native as N
from astrodeck.focus.autofocus import resolve_sweep
from astrodeck.focus.span import FocusCalibration

pytestmark = pytest.mark.native

START = 11170


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    assert tmp_path in config_mod.focus_calibration_path().parents
    yield


@dataclass
class Field(fc.Scenario):
    """A field that measures (30 stars) out to ``limit`` steps from focus and
    shows one star beyond it."""

    limit: float = 1e9

    def stars(self, position):
        return 30.0 if abs(position - self.focus) <= self.limit else 1.0


def _field(name, *, start=START, hfr0=3.3, slope=0.106, limit=1e9, n0=433):
    return Field(name=name, start=start, focus=start, step=350, k=1.0 / slope,
                 n0=n0, hfr0=hfr0, exposure_s=6.0, limit=limit)


F_1019 = _field("10-19", limit=84)
F_1017 = _field("10-17", start=11184, hfr0=2.9,
                slope=math.sqrt(26.9 ** 2 - 2.9 ** 2) / 350, limit=800)
F_CLEAR = _field("clear")
F_NOTHING = _field("nothing", limit=0)


def _plant_the_night_slope() -> None:
    """The slope the 10-19 sweep was sized from (0.0767 px/step over 2.16 px),
    so `step=None` sizes it at 56 steps as it did on the night."""
    save_focus_calibration(None, FocusCalibration(
        0.0767, 2.16, 1, 10, START, 0.0, "2026-10-19"))
    assert resolve_sweep(_Sized, None, 4).step == 56


class _Sized:
    """What `resolve_sweep` reads of a focuser: nothing but a key."""
    max_position = 60000


@dataclass
class Observed:
    result: object
    exposures: list        # commanded position at each shutter, offset from start
    moves: list            # every device move's target, offset from start
    arrivals: list         # (physical - commanded) at each shutter
    logs: list
    planned: list          # points_planned of every progress event, in order
    final_commanded: int


def observe(sc: Field, *, step) -> Observed:
    """Run `run_native_autofocus` on ``sc`` on a virtual clock."""
    logs: list[str] = []
    planned: list = []
    seen: dict = {"arrivals": [], "exposures": []}

    async def body():
        bill = fc.Bill()
        focuser = fc.ClockedFocuser(sc.start, sc.cost)
        camera = fc.ClockedCamera(focuser, sc.cost)
        real_expose = camera.expose

        async def expose(*a, **kw):
            seen["exposures"].append(focuser.commanded - sc.start)
            seen["arrivals"].append(focuser.physical_position
                                    - focuser.commanded)
            return await real_expose(*a, **kw)

        camera.expose = expose
        detect, size_fn, _rust, _size, _measured = fc.measurement_stubs(sc, bill)
        real_log, real_publish = bus.log, bus.publish

        def log(level, message, *a, **kw):
            logs.append(str(message))
            return real_log(level, message, *a, **kw)

        def publish(kind, **data):
            if kind == "focus" and "points_planned" in data:
                planned.append(data["points_planned"])
            return real_publish(kind, **data)

        with fc.installed((asyncio, "to_thread", fc.clocked_to_thread(bill)),
                          (N, "focus_size", size_fn),
                          (N._native, "detect_and_measure", detect),
                          (bus, "log", log), (bus, "publish", publish)):
            result = await N.run_native_autofocus(
                camera, focuser, exposure_s=sc.exposure_s, gain=sc.gain,
                step=step, steps_each_side=sc.steps_each_side,
                binning=sc.binning)
        return result, focuser

    (result, focuser), _elapsed = fc.run_on_virtual_clock(body)
    return Observed(result, seen["exposures"],
                    [m.to - sc.start for m in focuser.moves],
                    seen["arrivals"], logs, planned,
                    focuser.commanded - sc.start)


# What the shipped wheel and the unchanged host did on the field that measures
# everywhere, sized from the night's slope (56 x 4, nine points and a
# validation): the nine points descending, one validation, three overshoot
# legs. Recorded before the change.
MAIN_CLEAR_EXPOSURES = [0, 224, 168, 112, 56, 0, -56, -112, -168, -224, 0]
MAIN_CLEAR_MOVES = [424, 224, 168, 112, 56, 0, -56, -112, -168, -224,
                    200, 0, 0]
# The night's own sweep on main: the failed 56 x 4 pass (three unmeasured outer
# points, two measured, the restore frame), then the retry of #1304 with its
# own probe and its 25 x 2 points and validation. Fourteen exposures.
MAIN_1019_EXPOSURES = [0, 224, 168, 112, 56, 0, 0,
                       0, 50, 25, 0, -25, -50, 0]


def test_a_field_that_measures_everywhere_is_what_main_did():
    """The cap is enabled for this sweep (it is sized by us) and nothing fires:
    the exposure and device-move lists are the unchanged tree's, element for
    element, and no line says the sweep was cut."""
    _plant_the_night_slope()

    obs = observe(F_CLEAR, step=None)

    assert obs.result.success, obs.result.message
    assert obs.exposures == MAIN_CLEAR_EXPOSURES
    assert obs.moves == MAIN_CLEAR_MOVES
    assert not [m for m in obs.logs if "is cut from" in m], obs.logs
    assert set(obs.planned) == {9}


def test_the_night_of_2026_10_19_is_one_sweep_that_shrinks_twice():
    """+224 and +112 do not measure; each halves the sweep (56 x 4, then 28 x 4,
    then the 25 step floor with two sides), and the 25 x 2 sweep runs clean:
    five points and a validation, no second probe, no restore frame, no retry."""
    _plant_the_night_slope()

    obs = observe(F_1019, step=None)

    assert obs.result.success, obs.result.message
    assert obs.exposures == [0, 224, 112, 50, 25, 0, -25, -50, 0], (
        "probe, two unmeasured outer points, the five points of the capped "
        "sweep, the validation")
    assert sorted(p - START for p, _h in obs.result.points) == [
        -50, -25, 0, 0, 25, 50], "the five points and the validation frame"
    assert abs(obs.result.best_position - START) <= 2, "the field's focus is START"
    assert obs.moves == [424, 224, 112, 50, 25, 0, -25, -50, 200, 0, 0]
    assert len(obs.exposures) == 9 < len(MAIN_1019_EXPOSURES) == 14
    assert sum(1 for m in obs.logs if "is cut from" in m) == 2, obs.logs
    assert obs.planned[0] == 9 and obs.planned[-1] == 5, obs.planned
    assert not [m for m in obs.logs if "retrying once" in m], obs.logs


def test_every_exposure_of_a_capped_sweep_arrives_moving_inward():
    """The one-direction rule, measured: the harness's tube is short of the
    commanded count after an outward arrival, so a nonzero shortfall at the
    shutter IS a point approached from below. A cap only ever moves the outer
    point inward, so none appears, and the emitted order only descends until
    the validation move."""
    _plant_the_night_slope()

    obs = observe(F_1019, step=None)

    assert obs.arrivals and all(a == 0 for a in obs.arrivals), obs.arrivals
    swept = obs.exposures[1:-1]
    assert all(b < a for a, b in zip(swept, swept[1:])), swept


def test_the_default_step_on_the_2026_10_17_field_caps_once():
    """350 x 4 on a field that reaches 700: one halving puts the outer point on
    700 and the sweep measures nine points and validates them (main accepted a
    five point curve on its shape after three failed tries at one point)."""
    obs = observe(F_1017, step=None)

    assert obs.result.success, obs.result.message
    assert obs.exposures == [0, 1400, 700, 525, 350, 175, 0, -175, -350,
                             -525, -700, 0]
    assert len(obs.result.points) == 10, "nine points and the validation frame"
    assert abs(obs.result.best_position - F_1017.start) <= 2
    assert obs.arrivals and all(a == 0 for a in obs.arrivals)


def test_a_typed_step_is_never_capped():
    """An operator's own step is theirs: the engine is not given the cap, the
    outer points are skipped one try each as before, the sweep fails, and the
    engine's restore move takes no frame (#1369): the exposure list ends at the
    centre, and the centre appears in the curve once."""
    obs = observe(F_1019, step=56)

    assert not obs.result.success
    assert obs.exposures == [0, 224, 168, 112, 56, 0]
    assert [p - START for p, _h in obs.result.points] == [56, 0]
    assert not [m for m in obs.logs if "is cut from" in m]
    assert obs.arrivals and all(a == 0 for a in obs.arrivals)


def test_a_sweep_that_measures_nothing_pays_two_caps_and_fails_as_before():
    """A lightless sky: the two caps cost two more outer frames than main's
    first, and then the sweep fails as it always did, the focuser back at the
    start, with no retry (nothing measured to retry from)."""
    _plant_the_night_slope()

    obs = observe(F_NOTHING, step=None)

    assert not obs.result.success
    assert obs.exposures == [0, 224, 112, 50, 25, 0]
    assert [p - START for p, _h in obs.result.points] == [0], (
        "only the centre ever measured")
    assert obs.final_commanded == 0, "the focuser is put back at the start"


def test_the_geometry_the_sweep_ends_on_is_the_one_a_retry_is_judged_against():
    """After a cap the failed sweep's `retry_geometry` compares with the
    capped span, not the span it began with: a capped 25 x 2 sweep that fails
    on its fit has no smaller sweep to ask for."""
    from astrodeck.focus.autofocus import retry_geometry

    pts = [(START + 50, 6.2), (START + 25, 4.2), (START, 3.3),
           (START - 25, 4.2), (START - 50, 6.2)]
    counts = [30] * 5
    assert retry_geometry(pts, counts, 56, 4) is not None
    assert retry_geometry(pts, counts, 25, 2) is None
