# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1467, the two shapes the first change left.

Shape 3: a refocus that fails for lack of stars, on a target whose earlier
sweeps began with many, counts as cloud evidence for the cloud state. The
2026-12-09 night's refocus failed on 2 stars on a field whose first sweep began
with 7125; the run carried on and shot sixteen lights through the cloud.

Shape 4: when a cloud hold opens, the lights banked on its target in the
preceding minutes are marked suspect in the session's ledger
(``SessionFrame.suspect``): a field, never a deletion, so the gallery and the
stacker can show it.

Named mutants:

* "the sweep result is never weighed" (the ``_weigh_sweep_stars`` call in
  `_autofocus_sweep` removed):
  ``test_a_refocus_that_fails_for_lack_of_stars_is_cloud_evidence_in_the_real_sweep``.
* "any failure votes" (the star-count comparison dropped):
  ``test_control_a_failure_with_plenty_of_stars_is_not_cloud_evidence``.
* "the hold marks nothing" (the ``_mark_recent_lights_suspect`` call in
  `_hold_for_clear` removed):
  ``test_a_real_cloud_hold_marks_the_lights_shot_just_before_it``.
* "the window is ignored" (``sf.ts >= cutoff`` removed):
  ``test_only_recent_accepted_lights_of_the_held_target_are_marked``.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target
from astrodeck.sequence.session import Session, SessionFrame, session_store

pytestmark = pytest.mark.asyncio

SETTINGS = (6.0, 100, 1)
SUSPECT_CLOUD_HOLD = "cloud_hold"


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    cfg = hub_module.config_store.cfg()
    monkeypatch.setattr(cfg.safety, "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _target(name="A", *, calibration=False) -> Target:
    if calibration:
        return Target(name=name, ra_hours=0, dec_deg=0, calibration=True,
                      autofocus_first=False,
                      steps=[ExposureStep(exposure_s=0.05, count=3,
                                          frame_type="Dark")])
    return Target(name=name, ra_hours=5.5881, dec_deg=-5.3911, center=False,
                  autofocus_first=False,
                  steps=[ExposureStep(filter="L", exposure_s=0.05, count=6)])


def _sweep(success, stars, *, gated=False):
    return SimpleNamespace(success=success, start_stars=stars, gated=gated,
                           sparse_field=False, message="", best_position=0)


# --------------------------------------------------------------- shape 3

async def test_a_refocus_that_fails_for_lack_of_stars_is_cloud_evidence(
        sim_hub):
    """One successful sweep that began with 7125 stars, then a failed one that
    began with 2: the cloud state has a cloudy vote, and one frame's cloudy
    verdict after it opens the state (two consecutive votes). The same frame
    alone does not: the evidence counts as one vote, the debounce is
    unchanged."""
    t = _target()
    e = SequenceEngine(sim_hub)
    e._weigh_sweep_stars(t, SETTINGS, _sweep(True, 7125))
    now = time.time()
    assert e._clouds.cloudy(now) is None and e._clouds.age_s(now) is None, (
        "premise: a good sweep says nothing about cloud")

    e._weigh_sweep_stars(t, SETTINGS, _sweep(False, 2))
    assert e._clouds.last_cloudy is True
    assert "refocus began with 2 stars" in e._clouds.last_reason
    assert e._clouds.cloudy(time.time()) is None, "one vote is not a verdict"
    e._observe_clouds({"cloud": {"cloudy": True, "score": 0.9,
                                 "reason": "cloudy (3 bright stars)"}})
    assert e._clouds.cloudy(time.time()) is True

    alone = SequenceEngine(sim_hub)
    alone._observe_clouds({"cloud": {"cloudy": True, "score": 0.9,
                                     "reason": "cloudy (3 bright stars)"}})
    assert alone._clouds.cloudy(time.time()) is None, (
        "premise: one frame alone does not open the state")


@pytest.mark.parametrize("earlier, result, why", [
    (None, _sweep(False, 2), "no earlier sweep on this target tonight"),
    (30, _sweep(False, 2), "the earlier sweeps began with few stars"),
    (7125, _sweep(False, 2000), "the failure began with plenty of stars"),
    (7125, _sweep(False, 2, gated=True), "a declined probe is not a failure"),
    (7125, _sweep(True, 2), "a sweep that worked says nothing"),
    (7125, SimpleNamespace(success=False, gated=False), "no count measured"),
])
async def test_control_a_failure_with_plenty_of_stars_is_not_cloud_evidence(
        sim_hub, earlier, result, why):
    """CONTROLS, green before and after: each says nothing to the cloud state.

    MUTANT "any failure votes": RED on the 2000-star case."""
    t = _target()
    e = SequenceEngine(sim_hub)
    if earlier is not None:
        e._weigh_sweep_stars(t, SETTINGS, _sweep(True, earlier))
    e._weigh_sweep_stars(t, SETTINGS, result)
    assert e._clouds.age_s(time.time()) is None, why


async def test_a_calibration_target_sweep_is_not_cloud_evidence(sim_hub):
    e = SequenceEngine(sim_hub)
    dark = _target("Darks", calibration=True)
    e._weigh_sweep_stars(dark, SETTINGS, _sweep(True, 7125))
    e._weigh_sweep_stars(dark, SETTINGS, _sweep(False, 2))
    assert e._clouds.age_s(time.time()) is None


async def test_a_refocus_that_fails_for_lack_of_stars_is_cloud_evidence_in_the_real_sweep(
        sim_hub, monkeypatch):
    """The wiring: `_autofocus_sweep` itself weighs what `run_autofocus` returns.
    The first sweep succeeds with 7125 stars at its start, the second fails with
    2 (a plain failure, ``sparse_field`` False, so no retry).

    MUTANT "the sweep result is never weighed": RED, no cloud vote."""
    results = iter([_sweep(True, 7125), _sweep(False, 2)])

    async def run_autofocus(*a, **kw):
        return next(results)

    async def no_temp_anchor():
        return None                      # it writes the process-wide config

    monkeypatch.setattr(engine_mod, "run_autofocus", run_autofocus)
    e = SequenceEngine(sim_hub)
    monkeypatch.setattr(e, "_capture_focus_temp", no_temp_anchor)
    e.plan = SequencePlan(name="w202af", guide=False, targets=[_target()])
    t = e.plan.targets[0]
    assert await e._autofocus_sweep("initial autofocus", target=t) is True
    assert e._clouds.age_s(time.time()) is None
    assert await e._autofocus_sweep("refocus", target=t) is False
    assert e._clouds.last_cloudy is True, (
        "a refocus that failed on 2 stars after a sweep on 7125 was not "
        "read as cloud evidence")


# --------------------------------------------------------------- shape 4

def _session_with(target, specs):
    """A saved session whose ledger holds one frame per ``(age_s, step,
    auto_accepted, override)`` spec, ``age_s`` seconds old."""
    now = time.time()
    s = Session(name="w202suspect")
    for age_s, step, auto, override in specs:
        s.frames.append(SessionFrame(
            ts=now - age_s, target_id=target.id, step_id=step.id,
            auto_accepted=auto, override=override))
    session_store.save(s)
    return s


async def test_only_recent_accepted_lights_of_the_held_target_are_marked(
        sim_hub):
    """MUTANT "the window is ignored": RED, the hour-old light is marked."""
    t = _target()
    other = _target("B")
    light = t.steps[0]
    dark = ExposureStep(exposure_s=0.05, count=1, frame_type="Dark")
    t.steps.append(dark)
    s = _session_with(t, [
        (60.0, light, True, None),                          # 0 marked
        (engine_mod.CLOUD_SUSPECT_WINDOW_S - 60, light, True, None),   # 1 marked
        (engine_mod.CLOUD_SUSPECT_WINDOW_S + 60, light, True, None),   # 2 too old
        (30.0, light, False, None),                         # 3 rejected
        (30.0, light, False, "accept"),                     # 4 operator accepted
        (30.0, light, True, "reject"),                      # 5 operator rejected
        (30.0, dark, True, None),                           # 6 not a light
    ])
    s.frames.append(SessionFrame(ts=time.time() - 30, target_id=other.id,
                                 step_id=other.steps[0].id))   # 7 other target
    e = SequenceEngine(sim_hub)
    e._session = s

    assert e._mark_recent_lights_suspect(t) == 3
    marks = [f.suspect for f in s.frames]
    assert marks == [SUSPECT_CLOUD_HOLD, SUSPECT_CLOUD_HOLD, None, None,
                     SUSPECT_CLOUD_HOLD, None, None, None], marks
    assert all(f.effective() == f0 for f, f0 in zip(
        s.frames, [True, True, True, False, True, False, True, True])), (
        "marking changed what the ledger counts as accepted")
    reread = session_store.load(s.id)
    assert [f.suspect for f in reread.frames] == marks, "the mark was not saved"
    # The field is left out of an entry that lacks it (the ledger's byte cost).
    assert '"suspect"' not in s.frames[2].model_dump_json()
    assert e._mark_recent_lights_suspect(t) == 0, "a frame is marked once"


async def test_control_a_calibration_target_or_no_session_marks_nothing(
        sim_hub):
    """CONTROL, green before and after."""
    e = SequenceEngine(sim_hub)
    dark = _target("Darks", calibration=True)
    assert e._mark_recent_lights_suspect(dark) == 0      # no session
    assert e._mark_recent_lights_suspect(None) == 0
    e._session = _session_with(dark, [(30.0, dark.steps[0], True, None)])
    assert e._mark_recent_lights_suspect(dark) == 0
    assert e._session.frames[0].suspect is None


async def _wait(pred, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return False


async def test_a_real_cloud_hold_marks_the_lights_shot_just_before_it(
        sim_hub, monkeypatch):
    """A real run, a real `_hold_for_clear` opened at the third frame boundary
    (where the safety gate opens one). The lights banked before it carry the
    mark; the lights shot after it do not.

    MUTANT "the hold marks nothing": RED."""
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.05)
    eng = SequenceEngine(sim_hub)
    looks = {"n": 0}

    async def probe(target):
        looks["n"] += 1
        return looks["n"] == 1                               # True = cloudy

    monkeypatch.setattr(eng, "_cloud_probe", probe)
    seen = {"calls": 0, "banked": None}
    real_gate = eng._safety_gate

    async def gate(**kw):
        seen["calls"] += 1
        if seen["calls"] == 3 and seen["banked"] is None:
            seen["session"] = eng._session
            seen["banked"] = len(eng._session.frames)
            await eng._hold_for_clear("clouds", eng.plan.targets[0])
        return await real_gate(**kw)

    monkeypatch.setattr(eng, "_safety_gate", gate)
    plan = SequencePlan(name="w202hold", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        cloud_hold_darks=0, targets=[_target()])
    eng.start(plan)
    assert await _wait(lambda: eng.state.get("state") in
                       ("complete", "error", "aborted"))
    assert eng.state.get("state") == "complete", eng.state
    banked = seen["banked"]
    assert banked, "premise: frames were banked before the hold opened"
    frames = seen["session"].frames
    assert len(frames) > banked, "premise: the run shot on after the hold"
    assert [f.suspect for f in frames[:banked]] == [SUSPECT_CLOUD_HOLD] * banked
    assert [f.suspect for f in frames[banked:]] == [None] * (
        len(frames) - banked)
    assert all(f.effective() for f in frames), "the frames stay accepted"
