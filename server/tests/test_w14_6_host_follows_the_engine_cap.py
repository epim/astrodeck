# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 14.6 (#1306, #1369): the HOST half of a sweep that shrinks itself, proved
through a stand-in state machine, so the ordinary server shards prove it and
not only the job that builds the wheel.

What the engine does (halves the outer point when it cannot be measured, and
reports the geometry it is now running) is proved against the real Rust
machine in `test_w14_6_sweep_caps_outer_point.py` (marker `native`) and in the
crate's own tests. What the host does about it is here, with no wheel:

  * it asks for the cap only for a span it sized itself, never for a step the
    operator typed;
  * it follows the machine's geometry: one log line per cut saying what was
    dropped and what the sweep is now, the planned point count the panel draws
    follows it, and a retry is judged against the shrunk sweep;
  * with an engine that predates the cap (it rejects the keys, or ignores them
    and has no `geometry()`), the sweep runs exactly as before, the retry of
    #1304 is still there, and the log says so once;
  * the engine's restore move takes no frame and leaves no duplicate point
    (#1369).

The stand-in engine is scripted in offsets from the focuser's start; each
`next()` pops one entry and the last one repeats, as the engine re-asks for a
position it could not measure. The size metric is stubbed by offset, the way
`test_w9_1_autofocus_keeps_the_slope.py` does.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import astrodeck.config as config_mod
from astrodeck.config import save_focus_calibration
from astrodeck.devices.sim import build_sim_rig
from astrodeck.events import bus
from astrodeck.focus import native as N
from astrodeck.focus.span import MAX_OUTER_CAPS, STEP_MIN, FocusCalibration


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    assert tmp_path in config_mod.focus_calibration_path().parents
    yield


# ---------------------------------------------------------------- the stand-in

def _engine(*scripts, geometry=True, rejects_new_keys=False):
    """A `FocusSweep` class that plays one script per instance built (the last
    script repeats). Entries, offsets from the start:

      ("move", off [, kind])   a `move_to`
      ("shrink", (step, sides), off)   the engine shrinks, then asks for `off`
      ("done", off) / ("failed", reason)
    """

    class Engine:
        built: list[dict] = []
        rejected = 0

        def __init__(self, config, start):
            cls = type(self)
            if rejects_new_keys and ("max_outer_caps" in config
                                     or "min_step" in config):
                cls.rejected += 1
                raise TypeError("unknown config key")
            n = len(cls.built)
            cls.built.append(dict(config))
            self.start = int(start)
            self._steps = list(scripts[min(n, len(scripts) - 1)])
            self._geometry = (int(config["step_size"]),
                              int(config["offset_steps"]))

        def next(self):
            entry = self._steps.pop(0) if len(self._steps) > 1 \
                else self._steps[0]
            if entry[0] == "shrink":
                self._geometry = entry[1]
                entry = ("move", entry[2])
            if entry[0] == "move":
                kind = entry[2] if len(entry) > 2 else "point"
                return {"action": "move_to", "position": self.start + entry[1],
                        "kind": kind}
            if entry[0] == "done":
                return {"action": "done", "outcome": {
                    "best_position": self.start + entry[1],
                    "best_value": 3.3}}
            return {"action": "failed", "reason": entry[1]}

        def add_measurement(self, *args, **kw):
            pass

    if geometry:
        Engine.geometry = lambda self: self._geometry
    return Engine


async def _rig():
    parts = build_sim_rig()
    cam, foc = parts["camera"], parts["focuser"]
    await cam.connect()
    await foc.connect()
    return cam, foc


def _install(monkeypatch, engine, cam, foc, table, start):
    """The stand-in engine in place of the wheel's, a size metric that answers
    from ``table`` (offset -> (size, stars)) and measures nothing elsewhere,
    and a record of where each frame was exposed."""
    monkeypatch.setattr(N, "NATIVE_AVAILABLE", True)
    monkeypatch.setattr(N, "_native", SimpleNamespace(
        FocusSweep=engine,
        detect_and_measure=lambda data, params: (
            [], {"star_count": 100, "hfr_median": 3.0, "hfr_mad": 0.2})))
    seen = {"pos": None, "exposed": []}
    real_expose = cam.expose

    async def expose(*args, **kw):
        seen["pos"] = await foc.get_position()
        seen["exposed"].append(seen["pos"] - start)
        return await real_expose(*args, **kw)

    cam.expose = expose
    monkeypatch.setattr(
        N, "native_sweep_metric",
        lambda frame: table.get(seen["pos"] - start, (None, 0)))
    return seen


class _Heard:
    def __init__(self, monkeypatch):
        self.logs: list[str] = []
        self.planned: list[int] = []
        self.progress: list[tuple[int, int]] = []
        #: (activity, point_index, points_planned, position, accepted points)
        self.events: list[tuple] = []
        real_log, real_publish = bus.log, bus.publish

        def log(level, message, *a, **kw):
            self.logs.append(str(message))
            return real_log(level, message, *a, **kw)

        def publish(kind, **data):
            if kind == "focus" and "points_planned" in data:
                self.planned.append(data["points_planned"])
                self.events.append((
                    data.get("activity"), data.get("point_index"),
                    data["points_planned"], data.get("position"),
                    len(data.get("points") or [])))
                if data.get("point_index") is not None:
                    self.progress.append((data["point_index"],
                                          data["points_planned"]))
            return real_publish(kind, **data)

        monkeypatch.setattr(bus, "log", log)
        monkeypatch.setattr(bus, "publish", publish)

    def said(self, needle: str) -> list[str]:
        return [m for m in self.logs if needle in m]


def _plant_the_night_slope() -> None:
    save_focus_calibration(None, FocusCalibration(
        0.0767, 2.16, 1, 10, 0, 0.0, "2026-10-19"))


async def _sweep(cam, foc, **kw):
    return await N.run_native_autofocus(
        cam, foc, exposure_s=0.05, gain=200, steps_each_side=4, binning=1,
        **kw)


#: five points of the shrunk sweep measure, the outer ones do not
_FIELD = {50: (6.2, 30), 25: (4.2, 30), 0: (3.3, 30), -25: (4.2, 30),
          -50: (6.2, 30)}
_SHRINKS_TWICE = [("move", 224), ("shrink", (28, 4), 112),
                  ("shrink", (25, 2), 50), ("move", 25), ("move", 0),
                  ("move", -25), ("move", -50), ("done", 0)]


# ------------------------------------------------------- what the host asks for

async def test_the_cap_is_asked_for_only_a_span_the_host_sized(monkeypatch):
    """A sized sweep hands the engine the cap (`MAX_OUTER_CAPS` caps, none
    smaller than `STEP_MIN`); an operator's typed step is theirs and is not
    capped."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 0), ("done", 0)])
    _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    _Heard(monkeypatch)

    await _sweep(cam, foc)
    await _sweep(cam, foc, step=56)

    sized, typed = engine.built
    assert sized["step_size"] == 56
    assert sized["max_outer_caps"] == MAX_OUTER_CAPS == 2
    assert sized["min_step"] == STEP_MIN == 25
    assert typed["step_size"] == 56
    assert "max_outer_caps" not in typed and "min_step" not in typed


# ------------------------------------------------ following the engine's shrink

async def test_the_host_follows_each_cut_and_says_what_was_dropped(monkeypatch):
    """Two cuts: two lines, each naming the unmeasured outer position and the
    sweep before and after, and the planned count the panel draws goes 9 to 5
    with the geometry, once the first point has measured."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(_SHRINKS_TWICE)
    seen = _install(monkeypatch, engine, cam, foc, _FIELD, start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc)

    assert res.success, res.message
    cuts = heard.said("is cut from")
    assert len(cuts) == 2, heard.logs
    assert f"{start + 224} could not be measured" in cuts[0]
    assert ("from 9 points of 56 steps (+/-224) to 9 points of 28 steps "
            "(+/-112)") in cuts[0]
    assert f"{start + 112} could not be measured" in cuts[1]
    assert ("from 9 points of 28 steps (+/-112) to 5 points of 25 steps "
            "(+/-50)") in cuts[1]
    assert heard.planned[0] == 9 and heard.planned[-1] == 5, heard.planned
    assert heard.planned == sorted(heard.planned, reverse=True), (
        "the planned count only ever falls")
    assert heard.progress and all(i < planned for i, planned in heard.progress), (
        "'point N of ~M' never reads past the sweep it was just given: "
        f"{heard.progress}")
    assert seen["exposed"] == [0, 224, 112, 50, 25, 0, -25, -50], (
        "the probe, then no frame at any position the engine abandoned or "
        "never asked for")


async def test_a_retry_is_judged_against_the_shrunk_sweep(monkeypatch):
    """The sweep shrank to 25 x 2 and then failed on its fit. The retry of
    #1304 asks for a SMALLER sweep than the one that failed; judged against the
    56 x 4 it began as, a 25 x 2 retry would look smaller and be run again."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    failing = [("move", 224), ("shrink", (28, 4), 112),
               ("shrink", (25, 2), 50), ("move", 25), ("move", 0),
               ("move", -25), ("move", -50), ("failed", "not_enough_spread")]
    engine = _engine(failing)
    _install(monkeypatch, engine, cam, foc,
             {50: (6.2, 30), 25: (3.4, 30), 0: (3.3, 59), -25: (3.4, 30),
              -50: (3.35, 30)}, start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc)

    assert not res.success, "one wing only: the curve check refuses it too"
    assert len(engine.built) == 1, "no retry: nothing smaller than 25 x 2"
    assert not heard.said("retrying once")


async def test_a_failed_sweep_that_never_shrank_is_still_retried(monkeypatch):
    """The other half: the retry is kept as the backstop. A sweep that failed
    on its 56 x 4 geometry with a rich tip and a measured wing is retried once,
    smaller, as #1304 made it."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    failing = [("move", 56), ("move", 0), ("failed", "not_enough_spread")]
    ok = [("move", 25), ("move", 0), ("move", -25), ("done", 0)]
    engine = _engine(failing, ok)
    _install(monkeypatch, engine, cam, foc,
             {56: (6.79, 30), 25: (4.2, 30), 0: (3.3, 59), -25: (4.2, 30)},
             start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc)

    assert res.success, res.message
    assert len(engine.built) == 2
    assert heard.said("retrying once")
    assert "max_outer_caps" not in engine.built[1], "the retry is a typed step"


# ------------------------------------------------- an engine without the cap

async def test_an_engine_that_ignores_the_keys_runs_as_before_and_says_so_once(
        monkeypatch):
    """The shared venv's older wheel: it reads only the keys it knows, so the
    cap keys are accepted and ignored, and it has no `geometry()`. The sweep
    runs exactly as it did, the retry still covers the span, and one warning
    says the cap is not there."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    failing = [("move", 56), ("move", 0), ("failed", "not_enough_spread")]
    ok = [("move", 25), ("move", 0), ("move", -25), ("done", 0)]
    engine = _engine(failing, ok, geometry=False)
    _install(monkeypatch, engine, cam, foc,
             {56: (6.79, 30), 25: (4.2, 30), 0: (3.3, 59), -25: (4.2, 30)},
             start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc)

    assert res.success, res.message
    assert len(engine.built) == 2, "the retry of #1304 is still there"
    assert len(heard.said("cannot shrink a sweep")) == 1, heard.logs
    assert not heard.said("is cut from")


async def test_an_engine_that_rejects_the_keys_is_built_without_them(
        monkeypatch):
    """An engine that refuses keys it does not know: the host builds it again
    without them, the sweep runs, the warning is said once, nothing is raised."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 0), ("done", 0)], geometry=False,
                     rejects_new_keys=True)
    _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc)

    assert res.success, res.message
    assert engine.rejected == 1
    (built,) = engine.built
    assert "max_outer_caps" not in built and "min_step" not in built
    assert len(heard.said("cannot shrink a sweep")) == 1, heard.logs


async def test_a_typed_step_on_an_old_engine_says_nothing_about_the_cap(
        monkeypatch):
    """No cap was asked for, so there is nothing to apologise for."""
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 0), ("done", 0)], geometry=False)
    _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc, step=56)

    assert res.success, res.message
    assert not heard.said("cannot shrink a sweep")


# -------------------------------------------------- the engine's restore move

async def test_the_engines_restore_move_takes_no_frame_and_adds_no_point(
        monkeypatch):
    """#1369. A failed sweep ends with a move back to the start, labelled
    `restore`. It used to be exposed, measured and appended as a second reading
    of the start position (the 2026-10-19 log's second `11170 -> HFR 3.25`):
    a frame per failed sweep and a duplicate in the curve the failure reports
    and the retry reads. The `failed` branch restores the focuser itself."""
    cam, foc = await _rig()
    start = await foc.get_position()
    failing = [("move", 56), ("move", 0), ("move", 0, "restore"),
               ("failed", "not_enough_spread")]
    engine = _engine(failing)
    seen = _install(monkeypatch, engine, cam, foc,
                    {56: (6.79, 30), 0: (3.3, 59)}, start)
    _Heard(monkeypatch)

    res = await _sweep(cam, foc, step=56)

    assert not res.success
    assert seen["exposed"] == [0, 56, 0], (
        "the probe and the two points: no frame at the restore position")
    assert [p - start for p, _h in res.points] == [56, 0], (
        "the start is in the curve once")
    assert await foc.get_position() == start, "and the focuser is back"
