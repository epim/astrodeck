# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1371: a field that can be measured only near focus paid its unmeasurable
outer points on every refocus. The span that worked is now remembered, per
target and exposure setting, for the run, and sizes the next sweep.

THE NIGHT. 2026-10-19: the sized sweep reached +/-224 steps and the field
measured to about +/-84. Since the engine learned to cut such a sweep itself
(#1306) the sweep that finally measures is 25 steps x 2, and
`record_measured_span` writes nothing after it (the slope needs four arm points
at 1.5x the in-focus size on both sides), so the next refocus was sized from the
same slope and paid the same unmeasurable outer points again.

What is pinned, from the pure rule up:

  * `learn_span`: what is remembered after a sweep that succeeded, as a table;
  * the host's use of it, through a stand-in state machine, with no wheel: the
    next sweep of the key runs the held span, a typed step neither reads nor
    writes the memory, no key means no memory, a retry that measured is
    remembered, another exposure is another entry;
  * the engine: it hands its memory and a (target, exposure, gain, binning) key
    to the sweep, and a new run starts with an empty memory;
  * the real Rust machine on the clocked harness (marker `native`): the 10-19
    field, second sweep of a run, seven exposures against nine.

The helpers below are copied from `test_w14_6_host_follows_the_engine_cap.py`,
`test_w14_6_sweep_caps_outer_point.py` and `test_autofocus_honours_the_focus_
scope.py`, not imported: a test module is another package's file.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

import _focus_clock as fc
import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import save_focus_calibration
from astrodeck.devices.sim import build_sim_rig
from astrodeck.events import bus
from astrodeck.focus import native as N
from astrodeck.focus.autofocus import THIN_POINT_STARS, resolve_sweep
from astrodeck.focus.span import (FocusCalibration, RememberedSpan, SpanMemory,
                                  learn_span)
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.models import ExposureStep, Target

START = 11170


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    assert tmp_path in config_mod.focus_calibration_path().parents
    yield


# ------------------------------------------------------ the pure rule

SIZED = 224
STARS = 30
FEW = 5

#: (name, prev, started, ended, outer_stars, blocked_half, expected)
_TABLE = [
    ("the engine cut it: the cut is held, and its blocked distance",
     None, (56, 4), (25, 2), STARS, 112, RememberedSpan(25, 2, 112)),
    ("the sized span measured with few stars: nothing to hold back",
     None, (56, 4), (56, 4), FEW, None, None),
    ("the sized span measured with many stars: nothing to hold back",
     None, (56, 4), (56, 4), STARS, None, None),
    ("a clean sweep at the held span widens it, under the blocked bound",
     RememberedSpan(25, 2, 112), (25, 2), (25, 2), STARS, None,
     RememberedSpan(50, 2, 112)),
    ("a widened half that reaches the blocked distance is not tried",
     RememberedSpan(25, 2, 100), (25, 2), (25, 2), STARS, None,
     RememberedSpan(25, 2, 100)),
    ("outer points with few stars are not comfortable: unchanged",
     RememberedSpan(25, 2, 112), (25, 2), (25, 2), FEW, None,
     RememberedSpan(25, 2, 112)),
    ("a widened half that reaches the sized one forgets the memory",
     None, (100, 2), (100, 2), STARS, None, None),
    ("a wider held span that was cut again keeps the nearer cut",
     RememberedSpan(50, 2), (50, 2), (25, 2), STARS, 100,
     RememberedSpan(25, 2, 100)),
]


@pytest.mark.parametrize("name,prev,started,ended,stars,blocked,expected",
                         _TABLE, ids=[row[0] for row in _TABLE])
def test_learn_span_table(name, prev, started, ended, stars, blocked,
                          expected):
    got = learn_span(prev, sized_half=SIZED, started=started, ended=ended,
                     outer_stars=stars, blocked_half=blocked,
                     comfortable_stars=THIN_POINT_STARS)
    assert got == expected, f"{name}: {got}"


# ------------------------------------------------------ the stand-in engine

def _engine(*scripts, geometry=True):
    """A `FocusSweep` class that plays one script per instance built (the last
    script repeats). Entries, offsets from the start:

      ("move", off [, kind])   a `move_to`
      ("shrink", (step, sides), off)   the engine shrinks, then asks for `off`
      ("done", off) / ("failed", reason)
    """

    class Engine:
        built: list[dict] = []

        def __init__(self, config, start):
            cls = type(self)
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
        real_log = bus.log

        def log(level, message, *a, **kw):
            self.logs.append(str(message))
            return real_log(level, message, *a, **kw)

        monkeypatch.setattr(bus, "log", log)

    def said(self, needle: str) -> list[str]:
        return [m for m in self.logs if needle in m]


def _plant_the_night_slope() -> None:
    save_focus_calibration(None, FocusCalibration(
        0.0767, 2.16, 1, 10, 0, 0.0, "2026-10-19"))


async def _sweep(cam, foc, **kw):
    return await N.run_native_autofocus(
        cam, foc, exposure_s=0.05, gain=200, steps_each_side=4, binning=1,
        **kw)


class _Recording(SpanMemory):
    """A memory that keeps every write, so a test can say "nothing was
    written" and not only "the entry is unchanged"."""

    def __init__(self) -> None:
        super().__init__()
        self.sets: list = []

    def set(self, key, span) -> None:
        self.sets.append((key, span))
        super().set(key, span)


#: five points of the shrunk sweep measure, the outer ones do not
_FIELD = {50: (6.2, 30), 25: (4.2, 30), 0: (3.3, 30), -25: (4.2, 30),
          -50: (6.2, 30)}
_SHRINKS_TWICE = [("move", 224), ("shrink", (28, 4), 112),
                  ("shrink", (25, 2), 50), ("move", 25), ("move", 0),
                  ("move", -25), ("move", -50), ("done", 0)]
_HELD_SWEEP = [("move", 50), ("move", 25), ("move", 0), ("move", -25),
               ("move", -50), ("done", 0)]
_KEY = ("t1", 0.05, 200, 1)


# ---------------------------------------------------- the host uses the memory

async def test_the_span_that_worked_is_held_for_the_next_sweep_of_the_target(
        monkeypatch):
    """Sweep one is sized 56 x 4, cut twice (the outer points at +224 and +112
    would not measure) and succeeds at 25 x 2: the memory then holds 25 x 2
    with the nearest distance that failed. Sweep two of the same key is built
    at 25 x 2 and exposes the probe and four points, no outer frame."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(_SHRINKS_TWICE, _HELD_SWEEP)
    seen = _install(monkeypatch, engine, cam, foc, _FIELD, start)
    heard = _Heard(monkeypatch)
    memory = SpanMemory()

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert res.success, res.message
    assert memory.get(_KEY) == RememberedSpan(25, 2, 112)
    first = len(seen["exposed"])

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert res.success, res.message
    assert engine.built[0]["step_size"] == 56
    assert engine.built[1]["step_size"] == 25
    assert engine.built[1]["offset_steps"] == 2
    assert seen["exposed"][first:] == [0, 50, 25, 0, -25, -50]
    assert heard.said("held at 25 steps (+/-50), the span that measured"), (
        heard.logs)


async def test_a_typed_step_neither_reads_nor_writes_the_memory(monkeypatch):
    """An operator's step is theirs: the sweep is built at it although the
    memory holds another span, and the entry is left as it was (a typed sweep
    that ran the learning rule would find its span equal to the sized one and
    erase the entry)."""
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 0), ("done", 0)])
    _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    _Heard(monkeypatch)
    memory = SpanMemory()
    memory.set(_KEY, RememberedSpan(25, 2))

    res = await _sweep(cam, foc, step=56, span_memory=memory, span_key=_KEY)

    assert res.success, res.message
    assert engine.built[0]["step_size"] == 56, "the memory was not read"
    assert memory.get(_KEY) == RememberedSpan(25, 2), (
        "a typed sweep wrote the memory")


async def test_no_key_means_no_memory(monkeypatch):
    """A caller that passes a memory and no key (or a key and no memory) is
    sized from the calibration and leaves the memory alone."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(_SHRINKS_TWICE)
    seen = _install(monkeypatch, engine, cam, foc, _FIELD, start)
    _Heard(monkeypatch)
    memory = SpanMemory()
    memory.set(_KEY, RememberedSpan(25, 2, 112))

    res = await _sweep(cam, foc, span_memory=memory, span_key=None)
    assert res.success, res.message
    res = await _sweep(cam, foc, span_memory=None, span_key=_KEY)
    assert res.success, res.message

    assert [b["step_size"] for b in engine.built] == [56, 56], (
        "no key or no memory reads nothing")
    assert memory.get(_KEY) == RememberedSpan(25, 2, 112)
    assert memory.get(None) is None, "nothing was written under a missing key"
    assert seen["exposed"][:2] == [0, 224]


async def test_a_retry_that_worked_is_remembered(monkeypatch):
    """The sized 56 x 4 sweep fails with a rich tip and a measured wing, the
    retry of #1304 runs smaller and measures: the retry's span is what the
    memory holds, so the next sweep of the key starts there."""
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
    memory = SpanMemory()

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert res.success, res.message
    assert len(engine.built) == 2 and heard.said("retrying once")
    assert memory.get(_KEY) == RememberedSpan(
        engine.built[1]["step_size"], engine.built[1]["offset_steps"])
    assert memory.get(_KEY).half < 224


async def test_a_different_exposure_is_a_different_entry(monkeypatch):
    """What measures depends on the exposure: the sparse-field retry at twice
    the exposure, or a narrowband filter's longer one, is a key of its own, so
    a span learned at 0.05 s sizes nothing at 0.10 s."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(_SHRINKS_TWICE, [("move", 0), ("done", 0)])
    _install(monkeypatch, engine, cam, foc, _FIELD, start)
    _Heard(monkeypatch)
    memory = SpanMemory()
    other = ("t1", 0.10, 200, 1)

    await _sweep(cam, foc, span_memory=memory, span_key=_KEY)
    await _sweep(cam, foc, span_memory=memory, span_key=other)

    assert memory.get(_KEY) == RememberedSpan(25, 2, 112)
    assert engine.built[1]["step_size"] == 56, (
        "the other exposure is sized from the calibration")


# ------------------------------------------- a held span that fails is forgotten

#: a held 25 x 2 sweep that comes back flat: one wing only, no smaller retry
_HELD_FLAT = [("move", 50), ("move", 0), ("failed", "not_enough_spread")]
_FLAT_TABLE = {50: (6.2, 30), 0: (3.3, 59)}
#: the sweep the host sizes itself (56 x 4), asking for one position
_SIZED_SWEEP = [("move", 224), ("done", 0)]


async def test_a_held_sweep_that_fails_flat_forgets_its_span(monkeypatch):
    """The focus drifted past the held 25 x 2 and the sweep came back flat. The
    entry is forgotten, so the next sweep of the key is sized by the host (56 x
    4) and not run at the span that no longer brackets the focus. The held
    25 x 2 has no smaller retry (the 25 step floor), so the failure is the
    answer."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(_HELD_FLAT, _SIZED_SWEEP)
    seen = _install(monkeypatch, engine, cam, foc,
                    {**_FLAT_TABLE, 224: (9.0, 30)}, start)
    _Heard(monkeypatch)
    memory = SpanMemory()
    memory.set(_KEY, RememberedSpan(25, 2, 112))

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert not res.success
    assert engine.built[0]["step_size"] == 25, "it ran at the held span"
    assert len(engine.built) == 1, "no retry under the 25 step floor"
    assert memory.get(_KEY) is None, "the failed held span is still remembered"
    first = len(seen["exposed"])

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert res.success, res.message
    assert (engine.built[1]["step_size"], engine.built[1]["offset_steps"]) == (
        56, 4)
    assert seen["exposed"][first:] == [0, 224]


async def test_a_held_sweep_that_fails_on_the_drop_limit_forgets(monkeypatch):
    """The held span's outer position cannot be measured on three tries in a
    row and nothing else measured: the sweep fails on the drop limit and the
    entry is forgotten."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine([("move", 50)])
    seen = _install(monkeypatch, engine, cam, foc, {0: (3.3, 30)}, start)
    heard = _Heard(monkeypatch)
    memory = SpanMemory()
    memory.set(_KEY, RememberedSpan(25, 2, 112))

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert not res.success
    assert "tries in a row" in res.message, res.message
    assert seen["exposed"] == [0, 50, 50, 50]
    assert engine.built[0]["step_size"] == 25
    assert memory.get(_KEY) is None


async def test_a_held_sweep_that_is_cancelled_keeps_its_span(monkeypatch):
    """An operator's stop says nothing about the span: the entry stays."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(_HELD_SWEEP)
    seen = _install(monkeypatch, engine, cam, foc, _FIELD, start)
    _Heard(monkeypatch)
    real_expose = cam.expose

    async def stopped(*args, **kw):
        if len(seen["exposed"]) >= 2:
            raise asyncio.CancelledError()
        return await real_expose(*args, **kw)

    cam.expose = stopped
    memory = SpanMemory()
    memory.set(_KEY, RememberedSpan(25, 2, 112))

    with pytest.raises(asyncio.CancelledError):
        await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert engine.built[0]["step_size"] == 25, "it ran at the held span"
    assert memory.get(_KEY) == RememberedSpan(25, 2, 112)
    assert await foc.get_position() == start, "the focuser is put back"


async def test_a_sweep_that_did_not_use_the_memory_forgets_nothing(
        monkeypatch):
    """Three sweeps that fail flat without having run a held span: no entry
    (nothing is written), an entry that is not narrower than the sized span
    (it was not used, so it stays), and a typed step with an entry for its key
    (not ours to touch)."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    failing = [("move", 56), ("move", 0), ("failed", "not_enough_spread")]
    engine = _engine(failing)
    _install(monkeypatch, engine, cam, foc,
             {56: (6.79, 30), 0: (3.3, 59)}, start)
    _Heard(monkeypatch)

    empty = _Recording()
    res = await _sweep(cam, foc, span_memory=empty, span_key=_KEY)
    assert not res.success
    assert empty.sets == [] and empty.get(_KEY) is None

    not_narrower = _Recording()
    not_narrower.set(_KEY, RememberedSpan(56, 4))
    not_narrower.sets.clear()
    built = len(engine.built)
    res = await _sweep(cam, foc, span_memory=not_narrower, span_key=_KEY)
    assert not res.success
    assert engine.built[built]["step_size"] == 56
    assert not_narrower.sets == []
    assert not_narrower.get(_KEY) == RememberedSpan(56, 4)

    typed = _Recording()
    typed.set(_KEY, RememberedSpan(25, 2))
    typed.sets.clear()
    built = len(engine.built)
    res = await _sweep(cam, foc, step=56, span_memory=typed, span_key=_KEY)
    assert not res.success
    assert engine.built[built]["step_size"] == 56
    assert typed.sets == []
    assert typed.get(_KEY) == RememberedSpan(25, 2)


async def test_the_retry_of_a_failed_held_sweep_runs_as_before_and_is_remembered(
        monkeypatch):
    """A held 50 x 2 sweep (+/-100) fails flat with a wing measured at +/-50.
    The entry is forgotten, then the retry of #1304 runs as it always did, at
    25 steps x 2 (+/-50) around the tip it found, measures, and is remembered
    as any success is."""
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    failing = [("move", 50), ("move", 0), ("failed", "not_enough_spread")]
    ok = [("move", 25), ("move", 0), ("move", -25), ("done", 0)]
    engine = _engine(failing, ok)
    _install(monkeypatch, engine, cam, foc,
             {50: (6.79, 30), 25: (4.2, 30), 0: (3.3, 59), -25: (4.2, 30)},
             start)
    heard = _Heard(monkeypatch)
    memory = _Recording()
    memory.set(_KEY, RememberedSpan(50, 2, 112))
    memory.sets.clear()

    res = await _sweep(cam, foc, span_memory=memory, span_key=_KEY)

    assert res.success, res.message
    assert heard.said("retrying once at 25 steps (+/-50)"), heard.logs
    assert [(b["step_size"], b["offset_steps"]) for b in engine.built] == [
        (50, 2), (25, 2)]
    assert memory.sets == [(_KEY, None), (_KEY, RememberedSpan(25, 2))]


# ------------------------------------------------------------- the engine

@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store, "_path",
                        tmp_path / "astrodeck.json")
    monkeypatch.setattr(hub_module.config_store, "_cfg", None)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _target() -> Target:
    return Target(name="M42", ra_hours=5.5881, dec_deg=-5.3911, center=False,
                  autofocus_first=False,
                  steps=[ExposureStep(filter="L", exposure_s=0.05, count=400)])


async def test_the_engine_passes_its_memory_and_a_key_per_target_and_exposure(
        sim_hub, monkeypatch):
    """The in-run sweep of a target hands the sweep the run's memory and the key
    (target id, exposure, gain, binning), the exposure being the one it is
    sweeping at; a sweep with no target passes neither."""
    calls: list[dict] = []

    class _Result:
        success = True
        message = ""
        position = 1000

    async def fake(cam, foc, **kw):
        calls.append(kw)
        return _Result()

    monkeypatch.setattr(engine_mod, "run_autofocus", fake)
    eng = SequenceEngine(sim_hub)
    target = _target()

    await eng._autofocus("refocus", target=target)
    await eng._autofocus("refocus")

    with_target, without = calls[0], calls[1]
    assert with_target["span_memory"] is eng._span_memory
    assert with_target["span_key"] == (
        target.id, with_target["exposure_s"], with_target["gain"],
        with_target["binning"])
    assert "span_memory" not in without and "span_key" not in without


def _plan() -> SequencePlan:
    """Long enough that the run is still going when it is aborted."""
    return SequencePlan(name="forget-me", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        targets=[_target()])


async def test_start_gives_the_run_a_fresh_memory(sim_hub):
    """A new run forgets what the last one learned about each target's span:
    nothing is carried between runs, and nothing is written to disk."""
    eng = SequenceEngine(sim_hub)
    eng._span_memory.set(_KEY, RememberedSpan(25, 2, 112))
    old = eng._span_memory

    eng.start(_plan())
    try:
        assert eng._span_memory is not old
        assert eng._span_memory.get(_KEY) is None
    finally:
        await eng.abort()


# ------------------------------------------------- the real machine, the 10-19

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


class _Sized:
    """What `resolve_sweep` reads of a focuser: nothing but a key."""
    max_position = 60000


def _plant_the_1019_slope() -> None:
    """The slope the 10-19 sweep was sized from (0.0767 px/step over 2.16 px),
    so `step=None` sizes it at 56 steps as it did on the night."""
    save_focus_calibration(None, FocusCalibration(
        0.0767, 2.16, 1, 10, START, 0.0, "2026-10-19"))
    assert resolve_sweep(_Sized, None, 4).step == 56


def observe(sc: Field, *, span_memory, span_key) -> list:
    """Run `run_native_autofocus` on ``sc`` on a virtual clock, sized by us;
    returns the commanded position at each shutter, offset from the start."""
    exposures: list = []

    async def body():
        bill = fc.Bill()
        focuser = fc.ClockedFocuser(sc.start, sc.cost)
        camera = fc.ClockedCamera(focuser, sc.cost)
        real_expose = camera.expose

        async def expose(*a, **kw):
            exposures.append(focuser.commanded - sc.start)
            return await real_expose(*a, **kw)

        camera.expose = expose
        detect, size_fn, _rust, _size, _measured = fc.measurement_stubs(sc, bill)
        with fc.installed((asyncio, "to_thread", fc.clocked_to_thread(bill)),
                          (N, "focus_size", size_fn),
                          (N._native, "detect_and_measure", detect)):
            result = await N.run_native_autofocus(
                camera, focuser, exposure_s=sc.exposure_s, gain=sc.gain,
                step=None, steps_each_side=sc.steps_each_side,
                binning=sc.binning, span_memory=span_memory,
                span_key=span_key)
        assert result.success, result.message

    fc.run_on_virtual_clock(body)
    return exposures


@pytest.mark.native
def test_the_10_19_field_pays_its_outer_points_once_per_run():
    """The night's field, four sweeps of one target in one run. The first pays
    the two unmeasurable outer points (nine exposures); the second is sized from
    what worked (seven); the third widens once and loses a frame to a cap at
    +100, which is then remembered as out of reach; the fourth is back at seven
    and stays there."""
    _plant_the_1019_slope()
    memory = SpanMemory()
    key = ("10-19", F_1019.exposure_s, F_1019.gain, F_1019.binning)

    sweep1 = observe(F_1019, span_memory=memory, span_key=key)
    sweep2 = observe(F_1019, span_memory=memory, span_key=key)
    sweep3 = observe(F_1019, span_memory=memory, span_key=key)
    sweep4 = observe(F_1019, span_memory=memory, span_key=key)

    assert sweep1 == [0, 224, 112, 50, 25, 0, -25, -50, 0]
    assert sweep2 == [0, 50, 25, 0, -25, -50, 0]
    assert len(sweep2) < len(sweep1)
    assert len(sweep3) > len(sweep2), sweep3
    assert sweep4 == sweep2, sweep4
    assert memory.get(key) == RememberedSpan(25, 2, 100)
