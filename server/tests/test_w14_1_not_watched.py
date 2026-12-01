# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Every state with no measurement of the camera's angle is written down as
NOT WATCHED, never implied safe (#1333, WP 14.1, the brief's limit 2).

A guard that rides a measurement stops guarding when the measurement stops.
The only measurement of the camera's sky angle is a plate solve, so: no
rotator, saved-frame solving off, a run of solves that never land, a rotator
that cannot be read, a solve with no centre, and a field near the pole are each
said, once, in words, on the real engine or the real watch.
"""
from __future__ import annotations

import math

import pytest

from _group_harness import (T0, Night, group_hub, group_store,  # noqa: F401
                            ra_at)
from astrodeck import rotator_watch as rw
from astrodeck.sequence.models import ExposureStep, SequencePlan, Target
from astrodeck.sequence.session import session_store

SWEEP = {"guide": False, "dither_every": 0, "autofocus_every": 0,
         "meridian_flip": False, "park_when_done": False,
         "warm_cooler_when_done": False, "recover_guiding": False}


def plan(count: int) -> SequencePlan:
    t = Target(id="m33", name="M33", ra_hours=ra_at(-2.5), dec_deg=30.0,
               center=True, autofocus_first=False,
               steps=[ExposureStep(id="m33-L", filter="L", exposure_s=30.0,
                                   count=count)])
    return SequencePlan(name="nw", targets=[t], **SWEEP)


async def _run(hub, monkeypatch, p, **kw) -> Night:
    night = Night(hub, monkeypatch, **kw)
    try:
        night.done = await night.run(p)
    finally:
        await night.close()
    return night


def _rotator(night, level) -> list[str]:
    return [e["data"].get("message", "") for e in night.events
            if e["type"] == "log" and e["data"].get("source") == "rotator"
            and e["data"].get("level") == level]


def _stamping(monkeypatch, on: bool):
    # imported here: the group fixtures swap the module's store, and a name
    # bound at import would be the real one
    from astrodeck.config import config_store
    cfg = config_store.cfg()
    monkeypatch.setattr(cfg, "solve_saved_lights", on)
    monkeypatch.setattr(cfg, "solve_saved_lights_by_hand", True)


async def test_saved_frame_solving_off_is_said_once(group_hub, monkeypatch):
    """MUTATION (``_say_what_is_not_watched`` removed): nothing is said."""
    _stamping(monkeypatch, False)
    night = await _run(group_hub, monkeypatch, plan(4))
    said = [m for m in _rotator(night, "info") if "saved frames are not solved" in m]
    assert len(said) == 1 and "setup and re-centres" in said[0], said


async def test_saved_frame_solving_on_says_nothing_of_the_kind(group_hub,
                                                               monkeypatch):
    _stamping(monkeypatch, True)
    night = await _run(group_hub, monkeypatch, plan(4),
                       sky=lambda who, n: 40.2)
    assert not [m for m in _rotator(night, "info") if "not solved" in m]
    assert not [m for m in _rotator(night, "info") if "no rotator" in m]


async def test_a_short_gap_is_not_a_stale_notice(group_hub, monkeypatch):
    """24 frames of 30 s is 12 minutes: under `STALE_OBSERVATION_S` (15)."""
    _stamping(monkeypatch, True)
    night = await _run(group_hub, monkeypatch, plan(24),
                       sky=lambda who, n: 40.2)
    assert not [m for m in _rotator(night, "warning")
                if "has not been measured" in m]


async def test_a_long_gap_says_so_once(group_hub, monkeypatch):
    _stamping(monkeypatch, True)
    night = await _run(group_hub, monkeypatch, plan(40),
                       sky=lambda who, n: 40.2)
    stale = [m for m in _rotator(night, "warning") if "has not been measured" in m]
    assert len(stale) == 1 and "not being watched" in stale[0], stale


def test_an_observation_with_nothing_to_judge_is_not_watched():
    w = rw.RotatorWatch()
    ok = dict(exposed_at=1.0, pa_deg=10.0, mechanical_deg=5.0, pier_side="west",
              rotator_id=1, source="x", ra_deg=1.0, dec_deg=1.0)
    assert w.observe(rw.Observation(**{**ok, "mechanical_deg": None})
                     ).kind == "unwatched"
    assert w.observe(rw.Observation(**{**ok, "ra_deg": None})
                     ).kind == "unwatched"
    assert w.observe(rw.Observation(**{**ok, "dec_deg": math.nan})
                     ).kind == "unwatched"
    assert w.observe(rw.Observation(**{**ok, "pa_deg": None})
                     ).kind == "unwatched"
    assert w.verdict().kind == "ok"        # and nothing was anchored
    assert w.observe(rw.Observation(**ok)).kind == "anchored"


def test_a_field_near_the_pole_is_said_not_watched_and_never_a_stop():
    assert "not watched for turning on this field" in rw.NEAR_POLE_WORDS
    w = rw.RotatorWatch()
    base = dict(mechanical_deg=5.0, pier_side="west", rotator_id=1,
                source="x", ra_deg=10.0, dec_deg=88.0, night="n")
    w.observe(rw.Observation(exposed_at=0.0, pa_deg=10.0, **base))
    for i in range(1, 10):
        v = w.observe(rw.Observation(exposed_at=i * 3600.0,
                                     pa_deg=10.0 + 40.0 * i, **base))
        assert v.kind != "stop"
    assert w.verdict("n").kind != "stop"
