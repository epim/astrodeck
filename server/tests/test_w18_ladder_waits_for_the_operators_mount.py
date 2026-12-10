# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The resume ladder does not slew or sync under an operator who has the mount
(#1445, the ladder side).

2026-12-07: the ladder's blind solve SYNCED the mount between points 1 and 2 of
a live three-point alignment, and the alignment's own goto then ran into the
mount's refusal. The ladder is not a hub lane, so nothing stopped it. Now,
before the steps that sync or slew, it asks whether the operator's polar
alignment or goto/home/park lane is live, waits while one is, and says why;
the same sentence also stops it when an operator's stop or a run arrives
meanwhile.

HARNESS: the real ``ResumeArm`` ladder, the real ``SequenceEngine`` (its start
is recorded) and the real ``Hub.goto_and_center`` on the sim rig; only the solve
is scripted, as in test_1097_resume_from_park.py (copied, not imported).

NAMED MUTANT LADDER-DOES-NOT-WAIT: ``_wait_for_the_operators_mount`` returns
None at once -> test_the_ladder_waits_while_the_operator_has_the_mount.
"""
from __future__ import annotations

import asyncio

import pytest

import astrodeck.sequence.resume_arm as resume_arm_mod
from _simhub import SUN_PROOF_TARGET, sim_hub  # noqa: F401 (fixture import)
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.models import ExposureStep, Target
from astrodeck.sequence.resume_arm import ResumeArm
from astrodeck.sequence.session import Session, session_store

T0 = 1_700_000_000.0
RA, DEC = SUN_PROOF_TARGET


def _plan() -> SequencePlan:
    return SequencePlan(name="w18", guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[Target(
                            name="NEP", ra_hours=RA, dec_deg=DEC,
                            center=False, autofocus_first=False,
                            steps=[ExposureStep(filter="L", exposure_s=0.05,
                                                count=3)])])


@pytest.mark.parametrize("lane", ["polar", "goto"])
async def test_the_ladder_waits_while_the_operator_has_the_mount(
        lane, sim_hub, monkeypatch, bus_lines):
    from astrodeck.devices import fingerprint as _fp
    hub = sim_hub
    monkeypatch.setattr(_fp, "verdict",
                        lambda **kw: _fp.Verdict(focus_trusted=True))
    monkeypatch.setattr(resume_arm_mod, "LADDER_MOUNT_WAIT_POLL_S", 0.01)
    engine = SequenceEngine(hub)
    starts: list = []
    monkeypatch.setattr(engine, "start", lambda plan, **kw: starts.append(kw))

    async def limits(target, *, cfg=None, plan=None, projected=True):
        return None
    monkeypatch.setattr(engine, "check_slew_limits", limits)

    events: list[str] = []
    real_goto = hub.goto_and_center

    async def goto(ra, dec, *a, **kw):
        events.append("goto")
        return await real_goto(ra, dec, *a, **kw)
    monkeypatch.setattr(hub, "goto_and_center", goto)

    async def solve(*a, **kw):
        events.append("solve")
        return {"ra_hours": RA, "dec_deg": DEC}
    monkeypatch.setattr(hub, "solve_and_sync", solve)
    monkeypatch.setattr(ResumeArm, "_window_open", lambda arm, s, t: True)
    monkeypatch.setattr(ResumeArm, "_can_solve", lambda arm: True)
    session_store.save(Session(name="w18", status="dormant", plan=_plan(),
                               auto_resume=True))
    arm = ResumeArm(engine, hub, clock=lambda: T0)

    # The operator's lane: a live task on the hub, as `_spawn` leaves it.
    release = asyncio.Event()
    hub._busy[lane] = asyncio.ensure_future(release.wait())
    ladder = asyncio.ensure_future(arm.tick())
    try:
        await asyncio.sleep(0.15)
        assert not ladder.done(), "the ladder finished under a live lane"
        assert events == [], f"the ladder moved or synced the mount: {events}"
        assert starts == []
        said = [m for lv, m, _s in bus_lines if "the operator has the mount" in m]
        assert len(said) == 1 and lane in said[0], bus_lines

        release.set()
        await asyncio.wait_for(ladder, 10)
        assert "goto" in events and "solve" in events, events
        assert len(starts) == 1, "the ladder did not carry on once the lane cleared"
        assert any("carrying on" in m for _lv, m, _s in bus_lines), bus_lines
    finally:
        release.set()
        if not ladder.done():
            ladder.cancel()
        hub._busy.pop(lane, None)
