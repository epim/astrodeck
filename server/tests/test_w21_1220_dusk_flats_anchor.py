# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The DUSK FLATS stage establishes the rotator's sky anchor first (#1220).

THE CLASS: a claim nothing keeps, from the other side. The stage turns the
rotator to each panel's MECHANICAL angle (#783), and turning a sky angle into
a mechanical one needs the rotator's calibration anchor, which is learned from
a plate solve and lives in process memory only. A server restarted since the
last solve has no anchor, and the stage runs before the night's first light,
so on exactly those nights it refused, shot no angle-keyed flats, and said so.

THE RULING (option 1 of the issue): calibrate the rotator against the sky
before the flats, with no persisted anchor. The stage, when the plan's panels
name angles and a rotator is connected whose sign or anchor is unknown, puts
the mount on the first panel's field (centred once, no angle, as the
first-target self-test does), runs the rotator preflight (sign and follow
test) and, if the anchor is still unknown, the sky sync, then names the
angles. Where that cannot run (a bright twilight that will not solve, a
halted mount) it says why in words and the stage refuses exactly as before.

The cases run the REAL hub calibrations against the simulator, so the anchor
the flats are keyed on is the one the solves measured.

Named mutants (the tool's result lines are in the work report):

* ``establish call removed``:
  ``test_a_fresh_process_calibrates_the_rotator_then_shoots_each_angle``.
* ``mount not put on the field``: ``test_the_mount_is_put_on_the_first_panels_
  field_without_an_angle_before_the_calibration``.
* ``failure not said``: ``test_a_calibration_that_cannot_run_says_why_and_the_
  stage_refuses_as_before``.
* ``known anchor not respected``: ``test_a_known_anchor_is_not_calibrated_again``.
* ``failed self-test not respected``: ``test_a_failed_self_test_is_not_asked_
  again_by_the_stage``.
* ``plan with no angle calibrates``: ``test_a_plan_with_no_angle_calibrates_
  nothing``.
* ``sign ignored``: ``test_an_unlearned_sign_is_learned_before_the_flats``.
* ``follow test skipped``: ``test_an_unmeasured_follow_test_is_run_when_the_
  anchor_is_missing``.
* ``sync step removed``: ``test_a_preflight_that_leaves_no_anchor_is_followed_
  by_the_sky_sync``.
* ``sun gate removed``: ``test_a_sky_too_bright_to_solve_is_not_tried_and_
  the_mount_does_not_move``.
* ``halted mount ignored``: ``test_a_mount_halted_on_its_way_is_said_and_
  nothing_is_solved``.
"""
from __future__ import annotations

import pytest
from astropy.io import fits

import astrodeck.hub as hub_module
from astrodeck.devices.base import DeviceError
from astrodeck.hub import Hub
from astrodeck.rotation import mod360, sky_to_mechanical
from astrodeck.sequence import engine as engine_module
from astrodeck.sequence.engine import SequenceEngine
from astrodeck.sequence.models import (DuskFlatsPlan, ExposureStep,
                                       SequencePlan, Target)

ANCHOR_MECH, ANCHOR_OFFSET = 100.0, 10.0


SUN = {"alt": -20.0}


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    # The Sun gate reads the site and the Sun: pinned, so no case depends on
    # the hour the suite runs at (a made-up site, a dark sky unless a case
    # moves ``SUN``).
    import astrodeck.site_gate as site_gate
    SUN["alt"] = -20.0
    monkeypatch.setattr(site_gate, "site_lat_lon", lambda _site: (10.0, 20.0))
    monkeypatch.setattr(engine_module.schedule, "sun_altitude",
                        lambda _lat, _lon, _t: SUN["alt"])
    monkeypatch.setattr(hub_module.config_store.cfg().safety,
                        "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    # A fresh server process: nothing has been solved, and the sign is the
    # one thing a real rotator does not have at connect (the simulator
    # declares +1, so a case that wants it unlearned says so).
    h.last_sky_angle = None
    h._rotation_trusted = None
    yield h
    await h.disconnect_all()


def _anchored(hub, monkeypatch) -> None:
    """The state a night that has solved and synced once is in."""
    rot = hub.devices["rotator"]
    rot.synced = True
    rot.sync_offset_deg = ANCHOR_OFFSET
    monkeypatch.setattr(hub, "last_sky_angle", {
        "pa_deg": 90.0, "exposed_at": 1.0, "solved_at": 1.0,
        "source": "plate solve + sync", "pier_side": None,
        "camera": "Sim Camera", "calibrated": True, "reason": None,
        "mechanical_deg": ANCHOR_MECH, "rotator_before_deg": None,
        "offset_deg": ANCHOR_OFFSET}, raising=False)
    monkeypatch.setattr(hub, "_rotator_sky_sign", 1, raising=False)


def _panel(i: int, sky: float | None) -> Target:
    return Target(name=f"Panel {i}", ra_hours=0.7 + 0.05 * i, dec_deg=41.0,
                  center=False, autofocus_first=False, rotation_deg=sky,
                  steps=[ExposureStep(filter="L", exposure_s=1.0, gain=100,
                                      offset=30, count=2)])


def _plan(skies) -> SequencePlan:
    return SequencePlan(
        name="Mosaic night", guide=False, dither_every=0,
        targets=[_panel(i, s) for i, s in enumerate(skies)],
        dusk_flats=DuskFlatsPlan(method="panel", filters=["L"],
                                 adu_target=8000, count=2))


class Night:
    """What one run of the stage did, in order: the hub calibrations asked
    for, the goto, and every flat with its ROTMECH card."""

    def __init__(self, hub, eng, monkeypatch):
        self.events: list[str] = []
        self.gotos: list[dict] = []
        self.cards: list[float | None] = []
        self.scheduled = 0
        self.lines: list[tuple[str, str]] = []
        for name in ("ensure_rotator_ready", "sync_rotator_to_sky"):
            self._wrap_async(hub, name, monkeypatch)
        real_goto = hub.goto_and_center

        async def goto(ra, dec, **kw):
            self.events.append("goto")
            self.gotos.append({"ra": ra, "dec": dec, **kw})
            return await real_goto(ra, dec, **kw)

        monkeypatch.setattr(hub, "goto_and_center", goto)
        real_capture = hub.capture

        async def capture(exposure_s, gain, offset, binning=1, **kw):
            info = await real_capture(exposure_s, gain, offset, binning, **kw)
            if kw.get("frame_type") == "Flat" and kw.get("save", True):
                self.events.append("flat")
                card = None
                if info.get("saved_path"):
                    card = fits.getheader(info["saved_path"]).get("ROTMECH")
                self.cards.append(card)
            return info

        monkeypatch.setattr(hub, "capture", capture)

        async def scheduled(plan):
            self.scheduled += 1

        monkeypatch.setattr(eng, "_run_scheduled", scheduled)
        real_log = engine_module.bus.log

        def log(level, message, source="hub", **kw):
            self.lines.append((level, message))
            return real_log(level, message, source, **kw)

        monkeypatch.setattr(engine_module.bus, "log", log)

    def _wrap_async(self, hub, name, monkeypatch) -> None:
        real = getattr(hub, name)

        async def spy(*a, **kw):
            self.events.append(name)
            return await real(*a, **kw)

        monkeypatch.setattr(hub, name, spy)

    def said(self, level: str, text: str) -> list[str]:
        return [m for lv, m in self.lines if lv == level and text in m]


def _goto_leaves_no_anchor(hub, monkeypatch) -> None:
    """A goto whose centring solve measures nothing (a twilight sky with no
    stars in it): the mount is placed and the rotator is not calibrated by
    it."""
    async def goto(ra, dec, **kw):
        return {}

    monkeypatch.setattr(hub, "goto_and_center", goto)


async def _run(hub, plan, monkeypatch) -> Night:
    eng = SequenceEngine(hub)
    night = Night(hub, eng, monkeypatch)
    eng.start(plan)
    await eng._task
    return night


def _calibration_cannot_run(hub, monkeypatch) -> None:
    async def no_sky(*a, **kw):
        raise DeviceError("plate solve failed: no stars found")

    monkeypatch.setattr(hub, "ensure_rotator_ready", no_sky)
    monkeypatch.setattr(hub, "sync_rotator_to_sky", no_sky)


def _mech_now(hub, sky: float) -> float:
    """The mechanical angle of sky angle ``sky`` on the anchor the hub holds
    NOW, the way the stage and the calibration-health route convert it."""
    rot = hub.devices["rotator"]
    anchor, offset = hub._rotator_sync_anchor(rot, float("nan"))
    return mod360(sky_to_mechanical(sky, anchor, offset,
                                    hub._rotator_sky_sign))


# ------------------------------------------------------------- the headline

@pytest.mark.asyncio
async def test_a_fresh_process_calibrates_the_rotator_then_shoots_each_angle(
        sim_hub, monkeypatch):
    """No sky solve has happened since the process started. The stage puts
    the mount on the first panel's field (its centring solve calibrates the
    rotator), then shoots one set at each panel's angle, keyed on the anchor
    the solve measured, with ROTMECH on every flat, and the night goes on to
    its lights. The preflight and the sync are not asked for what the goto
    already gave.

    RED before the change: no anchor, so the stage refuses and shoots no flat
    ('has not been calibrated against the sky yet').
    Mutant ``establish call removed``."""
    assert sim_hub.last_sky_angle is None
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.events == ["goto"] + ["flat"] * 4, night.events
    want = [round(_mech_now(sim_hub, 10.0), 1)] * 2 + [
        round(_mech_now(sim_hub, 100.0), 1)] * 2
    assert [round(c, 1) for c in night.cards] == want, night.cards
    assert night.scheduled == 1, "the night did not go on to its lights"
    rec = sim_hub.last_sky_angle
    assert rec is not None and rec["calibrated"] is True


@pytest.mark.asyncio
async def test_the_mount_is_put_on_the_first_panels_field_without_an_angle_before_the_calibration(
        sim_hub, monkeypatch):
    """A solve needs a field, and the mount is wherever the last night left
    it: it is centred once on the first panel, asking for no angle, before the
    rotator is calibrated.

    Mutant ``mount not put on the field``."""
    _goto_leaves_no_anchor(sim_hub, monkeypatch)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.events[0] == "goto", night.events
    assert night.events.index("goto") < night.events.index(
        "ensure_rotator_ready"), night.events
    first = night.gotos[0]
    assert first["rotation_deg"] is None, first
    assert first["max_attempts"] == 1, first
    assert (first["ra"], first["dec"]) == (0.7, 41.0), first


@pytest.mark.asyncio
async def test_an_unlearned_sign_is_learned_before_the_flats(
        sim_hub, monkeypatch):
    """The anchor is known but the sign was never learned (a real rotator at
    connect): that is a measurement the stage was refusing on, so the
    preflight learns it and the flats are shot.

    Mutant ``sign ignored``."""
    _anchored(sim_hub, monkeypatch)
    monkeypatch.setattr(sim_hub, "_rotator_sky_sign", None)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert "ensure_rotator_ready" in night.events, night.events
    assert sim_hub._rotator_sky_sign in (1, -1)
    assert night.events.count("flat") == 4, night.events


@pytest.mark.asyncio
async def test_a_preflight_that_leaves_no_anchor_is_followed_by_the_sky_sync(
        sim_hub, monkeypatch):
    """A rotator whose sign and follow test are already known has no anchor
    to read: the one-solve sky sync is the step that makes it.

    Mutant ``sync step removed``."""
    monkeypatch.setattr(sim_hub, "_rotator_sky_sign", 1)
    monkeypatch.setattr(sim_hub, "_rotation_trusted", True)
    _goto_leaves_no_anchor(sim_hub, monkeypatch)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert "ensure_rotator_ready" not in night.events, night.events
    assert night.events.index("sync_rotator_to_sky") < night.events.index(
        "flat"), night.events
    assert night.events.count("flat") == 4, night.events


@pytest.mark.asyncio
async def test_an_unmeasured_follow_test_is_run_when_the_anchor_is_missing(
        sim_hub, monkeypatch):
    """The sign is known, the follow test never ran, and the goto left no
    anchor: the preflight's follow test is what the first target would run
    anyway, and its solves leave the anchor, so the sync is not needed.

    Mutant ``follow test skipped``."""
    _goto_leaves_no_anchor(sim_hub, monkeypatch)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.events == ["goto", "ensure_rotator_ready"] + ["flat"] * 4, (
        night.events)
    assert sim_hub._rotation_trusted is True


# ------------------------------------------------- where it cannot run

@pytest.mark.asyncio
async def test_a_calibration_that_cannot_run_says_why_and_the_stage_refuses_as_before(
        sim_hub, monkeypatch):
    """Twilight too bright to solve: the calibration raises. The stage says so
    in words, the refusal is today's (no flats, the rotator untouched), and
    the night goes on to its lights.

    Mutant ``failure not said``."""
    _goto_leaves_no_anchor(sim_hub, monkeypatch)
    _calibration_cannot_run(sim_hub, monkeypatch)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.cards == [], night.cards
    assert night.scheduled == 1
    assert sim_hub.devices["rotator"].moves == []
    said = night.said("warning", "the rotator could not be calibrated")
    assert len(said) == 1 and "no stars found" in said[0], night.lines
    assert len(night.said("warning", "DUSK FLATS: no flats are shot")) == 1


@pytest.mark.asyncio
async def test_a_mount_halted_on_its_way_is_said_and_nothing_is_solved(
        sim_hub, monkeypatch):
    """The goto came back aborted (an operator halt): the field on the sensor
    is not the panel's, so nothing is solved on it, and the stage says why.

    Mutant ``halted mount ignored``."""
    async def halted(ra, dec, **kw):
        return {"aborted": True}

    monkeypatch.setattr(sim_hub, "goto_and_center", halted)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert "ensure_rotator_ready" not in night.events, night.events
    assert "sync_rotator_to_sky" not in night.events, night.events
    assert night.cards == []
    assert len(night.said("warning", "stopped on its way")) == 1, night.lines


@pytest.mark.asyncio
async def test_a_sky_too_bright_to_solve_is_not_tried_and_the_mount_does_not_move(
        sim_hub, monkeypatch):
    """With the Sun above -8 degrees (twilight too bright for a short solve)
    the stage does not slew or solve: it says the sky is too bright, without
    a figure, and refuses as before.

    Mutant ``sun gate removed``."""
    SUN["alt"] = -3.0
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.events == [], night.events
    said = night.said("warning", "too bright to solve")
    assert len(said) == 1, night.lines
    assert "-3" not in said[0] and "deg" not in said[0], said
    assert len(night.said("warning", "DUSK FLATS: no flats are shot")) == 1
    assert night.scheduled == 1


# ------------------------------------------------- where it must not run

@pytest.mark.asyncio
async def test_a_known_anchor_is_not_calibrated_again(sim_hub, monkeypatch):
    """The anchor and the sign are known (and the follow test has not been
    asked, as in every night that has solved once): the stage moves nothing
    to measure and asks for no solve.

    Mutant ``known anchor not respected``."""
    _anchored(sim_hub, monkeypatch)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.events == ["flat"] * 4, night.events
    assert night.said("info", "calibrated now") == []


@pytest.mark.asyncio
async def test_a_failed_self_test_is_not_asked_again_by_the_stage(
        sim_hub, monkeypatch):
    """A follow test that FAILED is an answer, and the stage refuses on it as
    it did: no goto, no solve, no flats.

    Mutant ``failed self-test not respected``."""
    monkeypatch.setattr(sim_hub, "_rotation_trusted", False)
    night = await _run(sim_hub, _plan([10.0, 100.0]), monkeypatch)
    assert night.events == [], night.events
    assert night.scheduled == 1


@pytest.mark.asyncio
async def test_a_plan_with_no_angle_calibrates_nothing(sim_hub, monkeypatch):
    """A plan whose panels name no angle needs no anchor: one set at the
    angle the rotator is at, no goto, no solve.

    Mutant ``plan with no angle calibrates``."""
    night = await _run(sim_hub, _plan([None, None]), monkeypatch)
    assert night.events == ["flat"] * 2, night.events
    assert sim_hub.devices["rotator"].moves == []
