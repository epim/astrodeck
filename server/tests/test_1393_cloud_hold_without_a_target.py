# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1393: a cloud hold opened with no target read ``target.max_time_min``.

``_hold_for_clear(reason, target: Target | None)`` accepts no target and guards
every other read of it, but its loop asked ``_enforce_stop_boundary(target)`` on
every pass, and that reads ``target.max_time_min``:

    AttributeError: 'NoneType' object has no attribute 'max_time_min'

A target-less hold has no window and no time bound of its own. The stop
boundary is now asked only for a held target; the hold's own ends (the clear
streak, its 45 minute bound and the safety gate) are what end a hold without
one.

WHAT THIS FILE DRIVES. The REAL ``_hold_for_clear`` on a real engine, with the
REAL ``_enforce_stop_boundary`` (the stub of that name is why no earlier test
could see the defect). The rig stubs are the ones
test_the_cloud_hold_does_not_recurse.py uses, plus ``_safety_gate``, which with
no target only says a deferred note and is not what is under test.

No clock is read for a verdict: the closed window of the two controls is set
one second in the past, relative to now, and the hold bounds are patched.
"""
from __future__ import annotations

import time

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.engine import SafetyAbort, WindowClosed
from astrodeck.sequence.models import ExposureStep, Target


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _engine(hub, monkeypatch):
    """A rig with safety armed and no monitor, the mount on target A."""
    hub.mode = "native"
    hub.devices.pop("safety", None)
    eng = SequenceEngine(hub)
    cfg = hub_module.config_store.cfg()
    monkeypatch.setattr(cfg.safety, "enabled", True)
    monkeypatch.setattr(cfg.safety, "sky_fallback_hold", True)
    monkeypatch.setattr(cfg.escalation, "require_safety_monitor", False)
    eng._cfg = cfg
    eng.plan = SequencePlan(
        name="p", safety_check=True, guide=False, cloud_hold_darks=0,
        targets=[Target(name="A", ra_hours=5.5, dec_deg=-5.0, center=False,
                        autofocus_first=False,
                        steps=[ExposureStep(filter="L", exposure_s=0.05,
                                            count=1)])])
    eng._tracked_target = eng.plan.targets[0]
    hub.devices["telescope"].rig.tracking = True
    return eng


class _Sky:
    """The frame-derived verdict: cloudy for ``clear_after`` probes, then clear
    (never clear when ``clear_after`` is None)."""

    def __init__(self, eng, *, clear_after: int | None):
        self.clear_after = clear_after
        self.probes = 0
        eng._clouds.cloudy = self._verdict            # type: ignore[assignment]
        eng._clouds.describe = lambda _now: (         # type: ignore[assignment]
            "cloudy (0 bright stars, low contrast)" if self.cloudy else "clear")

    @property
    def cloudy(self) -> bool:
        return self.clear_after is None or self.probes < self.clear_after

    def _verdict(self, _now):
        return self.cloudy


def _stub_the_rig(eng, monkeypatch, sky: _Sky):
    """Everything the hold loop touches that is not under test. The stop
    boundary and the hold itself are real."""
    async def _none(*a, **k):
        return None

    async def _no_dark(*a, **k):
        return False

    async def _probe(*a, **k):
        sky.probes += 1
        return sky.cloudy

    for name in ("_checkpoint", "_frame_alerts_tick", "_stand_down_guider",
                 "_cooler_gate", "_setup_target", "_restore_beam",
                 "_safety_gate"):
        monkeypatch.setattr(eng, name, _none)
    monkeypatch.setattr(eng, "_hold_darks", _no_dark)
    monkeypatch.setattr(eng, "_cloud_probe", _probe)
    monkeypatch.setattr(eng, "_index_of_target", lambda t: 0)
    monkeypatch.setattr(eng, "_set_state", lambda **kw: None)
    monkeypatch.setattr(engine_mod, "CLOUD_PROBE_EVERY_S", 0.001)


async def test_a_cloud_hold_with_no_target_runs_and_releases(
        sim_hub, monkeypatch):
    eng = _engine(sim_hub, monkeypatch)
    sky = _Sky(eng, clear_after=1)
    _stub_the_rig(eng, monkeypatch, sky)

    await eng._hold_for_clear("clouds", None)

    assert sky.probes >= engine_mod.CLOUD_RESUME_CLEAR_PROBES, (
        "the hold released without the clear streak it requires")
    assert eng._holding_for_clear is False


async def test_a_target_less_hold_still_ends_at_its_bound(
        sim_hub, monkeypatch):
    eng = _engine(sim_hub, monkeypatch)
    sky = _Sky(eng, clear_after=None)
    _stub_the_rig(eng, monkeypatch, sky)
    monkeypatch.setattr(engine_mod, "CLOUD_MAX_HOLD_MIN", 0.001)

    with pytest.raises(SafetyAbort, match="cloud hold exceeded"):
        await eng._hold_for_clear("clouds", None)

    assert eng._holding_for_clear is False


async def _hold_with_a_closed_window(eng, monkeypatch, target):
    """Hold ``target`` under a sky that never clears, its frozen window closed
    a second ago. The hold's bound is patched to about a second so that a hold
    which does not ask the stop boundary ends with ``SafetyAbort`` rather than
    running the real 45 minutes."""
    sky = _Sky(eng, clear_after=None)
    _stub_the_rig(eng, monkeypatch, sky)
    monkeypatch.setattr(engine_mod, "CLOUD_MAX_HOLD_MIN", 0.02)
    eng._frozen[id(target)] = (0.0, time.time() - 1.0)
    await eng._hold_for_clear("clouds", target)


async def test_a_hold_with_a_target_still_asks_the_stop_boundary(
        sim_hub, monkeypatch):
    """Control: the held target's closed window ends the hold on its first
    pass, as it did before the guard."""
    eng = _engine(sim_hub, monkeypatch)

    with pytest.raises(WindowClosed):
        await _hold_with_a_closed_window(eng, monkeypatch,
                                         eng.plan.targets[0])


async def test_a_calibration_hold_still_asks_the_stop_boundary(
        sim_hub, monkeypatch):
    """Control: a calibration target is a target; the guard is about None, not
    about what kind of target is held."""
    eng = _engine(sim_hub, monkeypatch)
    target = eng.plan.targets[0].model_copy(update={"calibration": True})

    with pytest.raises(WindowClosed):
        await _hold_with_a_closed_window(eng, monkeypatch, target)
