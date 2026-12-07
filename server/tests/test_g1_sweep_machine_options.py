# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The sweep machine's two host options, `spread_extensions` (#1370) and
`max_unmeasured_tries` (#1396): what the host asks for, what the binding
reads, and what the host says when the machine fails with its new reason.

Two of the tests drive the REAL Rust machine through `astrodeck_native` and
carry the `native` marker one by one; the file also holds host tests that need
no wheel and run in the ordinary shards. The host tests use a stand-in engine
scripted in offsets from the focuser's start (copied from
`test_w14_6_host_follows_the_engine_cap.py`, and extended so a `failed` entry
can carry the engine's `detail`).
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

import astrodeck.config as config_mod
from astrodeck.config import save_focus_calibration
from astrodeck.devices.sim import build_sim_rig
from astrodeck.events import bus
from astrodeck.focus import native as N
from astrodeck.focus.autofocus import MAX_DROPS_PER_POSITION
from astrodeck.focus.span import MAX_SPREAD_EXTENSIONS, FocusCalibration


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
      ("done", off) / ("failed", reason [, detail])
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
            out = {"action": "failed", "reason": entry[1]}
            if len(entry) > 2:
                out["detail"] = entry[2]
            return out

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
        real_log, real_publish = bus.log, bus.publish

        def log(level, message, *a, **kw):
            self.logs.append(str(message))
            return real_log(level, message, *a, **kw)

        def publish(kind, **data):
            if kind == "focus" and "points_planned" in data:
                self.planned.append(data["points_planned"])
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


# ------------------------------------------------------- what the host asks for

async def test_the_host_asks_for_spread_extensions_only_for_a_span_it_sized(
        monkeypatch):
    """A sized sweep may try `MAX_SPREAD_EXTENSIONS` further positions before it
    fails for want of a second side; an operator's typed step keeps NINA's
    order."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 0), ("done", 0)])
    _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    _Heard(monkeypatch)

    await _sweep(cam, foc)
    await _sweep(cam, foc, step=56)

    sized, typed = engine.built
    assert sized["spread_extensions"] == MAX_SPREAD_EXTENSIONS == 2
    assert "spread_extensions" not in typed


async def test_the_host_gives_the_machine_the_bound_it_keeps_itself(
        monkeypatch):
    """The host's own bound on one position handed out again and again is
    unconditional, so the machine's is too: a sized and a typed sweep both
    carry it."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 0), ("done", 0)])
    _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    _Heard(monkeypatch)

    await _sweep(cam, foc)
    await _sweep(cam, foc, step=56)

    sized, typed = engine.built
    assert sized["max_unmeasured_tries"] == MAX_DROPS_PER_POSITION == 3
    assert typed["max_unmeasured_tries"] == MAX_DROPS_PER_POSITION


# -------------------------------------------------------------- what it says

async def test_a_no_measurement_failure_is_logged_with_its_detail(monkeypatch):
    """The machine's reason is a token the UI maps to copy, so the detail rides
    in the log line and never in the reason."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    detail = "no measurement at 9900 after 3 tries"
    engine = _engine([("move", 56), ("move", 0),
                      ("failed", "no_measurement", detail)])
    _install(monkeypatch, engine, cam, foc,
             {56: (6.79, 30), 0: (3.3, 59)}, start)
    heard = _Heard(monkeypatch)

    res = await _sweep(cam, foc, step=56)

    assert not res.success
    assert res.message == "no_measurement", "the token stays bare"
    (line,) = heard.said("native autofocus failed: no_measurement")
    assert detail in line, line


# ------------------------------------------- the real machine, through the binding

def _field(pos: int, centre: int, waist: float, slope: float) -> float:
    return math.sqrt(waist ** 2 + ((pos - centre) * slope) ** 2)


@pytest.mark.native
def test_the_binding_reads_spread_extensions():
    """The 2026-10-19 field, measurable only at +56 and 0 from the start the
    first time round: with two extensions the machine goes to -56 after the two
    inner points, where the shipped order fails at once."""
    import astrodeck_native

    start = 11170
    sweep = astrodeck_native.FocusSweep(
        {"step_size": 56, "offset_steps": 4, "r_squared_threshold": 0.7,
         "spread_extensions": 2}, start)
    visits: dict[int, int] = {}
    emitted: list[int] = []
    for _ in range(100):
        step = sweep.next()
        if step["action"] != "move_to":
            break
        pos = step["position"]
        emitted.append(pos - start)
        visits[pos] = visits.get(pos, 0) + 1
        lost = pos - start in (224, 168, 112) and visits[pos] == 1
        if not lost:
            sweep.add_measurement(pos, _field(pos, start, 3.3, 0.106), 0.1, 30)
    assert emitted[:6] == [224, 168, 112, 56, 0, -56], emitted
    assert step["action"] == "done", step


@pytest.mark.native
def test_the_binding_carries_the_bound_and_the_reason():
    """K unmeasured hand-outs of one extension position: the restore move, then
    a failure whose token and detail the host reads."""
    import astrodeck_native

    start = 10000
    sweep = astrodeck_native.FocusSweep(
        {"step_size": 100, "offset_steps": 2, "r_squared_threshold": 0.7,
         "max_unmeasured_tries": 3}, start)
    measured = 0
    before = step = None
    for _ in range(100):
        before, step = step, sweep.next()
        if step["action"] != "move_to":
            break
        if measured < 3:
            measured += 1
            pos = step["position"]
            sweep.add_measurement(pos, _field(pos, start, 3.0, 0.05), 0.1, 30)
    assert before["action"] == "move_to" and before["kind"] == "restore", before
    assert step == {
        "action": "failed", "reason": "no_measurement",
        "detail": "no measurement at 9900 after 3 tries", "kind": "none"}, step
