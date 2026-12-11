# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A guide scope with its cap on is named, not retried in silence (#1488).

OBSERVED, astrotown, night 2026-12-10 (0.3.51). The guide scope's lens cap was
on. Every guiding start and recovery ended "lost the calibration star" (guide
frames with no star, snr 0), while the main camera's sky reading said "the sky
reads clear (200 bright stars, 101x noise); recovering guiding". The run
retried for about four hours of clear sky and nothing told the operator.

THE FIX. A guiding attempt (start, recovery, restart) that found or held no
star counts in a run of them, told by its TYPE (`GuideStarNotFound`, raised by
the native guider where the guide frames show no star), never by message text.
At `GUIDE_NOSTAR_ATTEMPTS` of them in a row, with the main camera's most
recent sky verdict clear AND counting stars, the engine logs
`GUIDE_SCOPE_OBSTRUCTED_MSG` at error on the bus and puts it in the run state
(`guide_scope_obstructed`, and `detail`), once per episode. A guided frame
banked ends the episode. The run keeps retrying as before.

Every case drives the real engine on the rig of test_w14_sky_before_recovery
(a simulator hub in "native" mode, the probe frames scripted, the wheel and
guider doubles recording).

NAMED MUTANTS, each applied from a byte backup and restored byte-identically;
the observed failure is quoted in each case's docstring.
"""
from __future__ import annotations

import pytest

import astrodeck.sequence.engine as engine_mod
from astrodeck.api.app import _sequence_envelope
from astrodeck.devices.base import DeviceError, GuideStarNotFound

from test_w14_sky_before_recovery import (CLEAR, CLEAR_NO_STARS, CLOUDY, _rig,
                                          sim_hub)  # noqa: F401

MSG = ("Guide scope obstructed. Main camera sees stars, but the guide scope "
       "can't see anything")

NO_STAR = ("native guider: lost the calibration star - 0 pulse(s), the star "
           "walked 0.0px from where it started, and the last 14 frame(s) "
           "found no star. A longer guide exposure or more gain is the usual "
           "fix")
BAD_GEOMETRY = ("native guider: calibration failed (the axes are not square: "
                "RA and Dec are 41 degrees apart)")


def _starts(hub, monkeypatch, *excs) -> list[int]:
    """``start_guiding`` raises ``excs`` in order (the last repeats)."""
    calls: list[int] = []

    async def start():
        n = len(calls)
        calls.append(1)
        raise excs[min(n, len(excs) - 1)]

    monkeypatch.setattr(hub.guider, "start_guiding", start)
    return calls


def _raised(bus_lines) -> list[str]:
    return [m for lvl, m, src in bus_lines
            if lvl == "error" and src == "sequence" and m == MSG]


# ----------------------------------------------- the type, not the sentence

def test_the_message_is_the_owners_words_verbatim():
    assert engine_mod.GUIDE_SCOPE_OBSTRUCTED_MSG == MSG
    assert engine_mod.GUIDE_NOSTAR_ATTEMPTS == 2


@pytest.mark.native
async def test_the_native_guider_raises_the_type_when_its_frames_show_no_star(
        monkeypatch):
    """The detector reads the exception's type, so the guider must raise it:
    a calibration walk whose star vanishes ends in `GuideStarNotFound`, with
    the sentence the operator already reads unchanged.

    Mutant "the guider raises a plain DeviceError" (``raise
    GuideStarNotFound(`` made ``raise DeviceError(`` at the "lost the
    calibration star" site of `_calibrate`): RED -
        astrodeck.devices.base.DeviceError: native guider: lost the
        calibration star ... (a plain DeviceError escapes pytest.raises)
    """
    import astrodeck.guide.native as native_mod
    from test_native_guider_cal_starless import _blank_after_pulses, _guider
    monkeypatch.setattr(native_mod, "_CAL_STARLESS_S", 1.0)
    monkeypatch.setattr(native_mod, "_CAL_TIMEOUT_S", 120.0)

    g, cam, tel = await _guider("1488")
    _blank_after_pulses(g, cam, tel, 3)
    with pytest.raises(GuideStarNotFound) as excinfo:
        await g.start_guiding()
    assert "lost the calibration star" in str(excinfo.value)
    await g.stop_guiding()


# ------------------------------------------------------- (a) the incident

async def test_a_two_no_star_attempts_under_a_clear_sky_raise_it_once(
        sim_hub, monkeypatch, bus_lines):
    """(a) Two recoveries in a row, each ending "lost the calibration star",
    each under a clear sky that counted 200 stars: the message is raised with
    the exact words, once, at error on the bus, and the status the UI reads
    (`GET /api/sequence/state`'s envelope) carries it. The attempts are still
    made (the run is not aborted), and a third no-star failure in the same
    episode does not say it again.

    Mutant "the clear-sky condition removed" (``if not (clear and
    saw_stars):`` made ``if False:`` in `_maybe_raise_guide_scope_obstructed`):
    caught by (b), not here.
    Mutant "threshold of one" (``GUIDE_NOSTAR_ATTEMPTS = 2`` made ``1``): RED
    on the first-attempt assertion below (observed) -
        AssertionError: raised after ONE no-star attempt
    (it also reds the constant check and four other cases)
    Mutant "raised every time" (the ``_guide_obstructed_alerted`` guard
    removed): RED on the once-per-episode assertion (observed) -
        AssertionError: [MSG, MSG, ...] (the line is said again)
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    calls = _starts(sim_hub, monkeypatch, GuideStarNotFound(NO_STAR))
    t = eng.plan.targets[0]

    await eng._maybe_recover_guiding(t)
    assert not _raised(bus_lines), "raised after ONE no-star attempt"
    assert "guide_scope_obstructed" not in eng.state

    await eng._maybe_recover_guiding(t)
    assert len(calls) == 2, "the run must keep retrying"
    assert _raised(bus_lines) == [MSG], _raised(bus_lines)
    assert eng.state["guide_scope_obstructed"]["message"] == MSG
    assert eng.state["detail"] == MSG
    served = _sequence_envelope(eng)
    assert served["guide_scope_obstructed"]["message"] == MSG, served

    # The episode goes on: a third and fourth failure do not say it again.
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    assert len(_raised(bus_lines)) == 1, (
        f"said {len(_raised(bus_lines))} times in one episode")


async def test_a_guider_that_started_then_lost_its_star_counts_too(
        sim_hub, monkeypatch, bus_lines):
    """(a, second shape) The night's first attempts REUSED a calibration: the
    start returned, the star was lost seconds later, and nothing raised. A
    start that returned and then a guider whose phase reads "lost" is one
    failure to hold a star; the recovery's own no-star failure is the second.

    Mutant "the lost phase is not counted" (the body of `_note_guide_star_lost`
    replaced by ``return``): RED (observed) -
        AssertionError: a start that returned and then lost its star, then a
        recovery that found none, did not raise
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    _starts(sim_hub, monkeypatch, GuideStarNotFound(NO_STAR))
    monkeypatch.setattr(eng, "_guider_phase", lambda: "lost")
    eng._note_guide_started()
    await eng._maybe_recover_guiding(eng.plan.targets[0])
    assert _raised(bus_lines) == [MSG], (
        "a start that returned and then lost its star, then a recovery that "
        "found none, did not raise")


# ----------------------------------------------------------- (b) the cloud

async def test_b_a_cloudy_sky_keeps_the_cloud_behaviour_and_raises_nothing(
        sim_hub, monkeypatch, bus_lines):
    """(b) The first reading is clear, the reading after the failed recovery
    is cloudy: the latest verdict is cloud, so two no-star failures are cloud's
    business (the existing hold), not a capped guide scope.

    Mutant "the clear-sky condition removed" (``if not (clear and
    saw_stars):`` made ``if False:``): RED (observed) -
        AssertionError: a cloudy sky was blamed on the guide scope: [...]
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR, CLOUDY])
    _starts(sim_hub, monkeypatch, GuideStarNotFound(NO_STAR))
    t = eng.plan.targets[0]
    await eng._maybe_recover_guiding(t)
    await eng._maybe_recover_guiding(t)
    assert rig.holds, "premise: the cloudy reading entered the cloud hold"
    assert not _raised(bus_lines), (
        f"a cloudy sky was blamed on the guide scope: {_raised(bus_lines)}")
    assert "guide_scope_obstructed" not in eng.state


async def test_b_a_clear_sky_that_counted_no_stars_is_not_enough(
        sim_hub, monkeypatch, bus_lines):
    """The message says the main camera sees stars. A clear verdict over a
    frame with none (the detector's "clear (0 bright stars)") does not.

    Mutant "stars not required" (``saw_stars`` dropped from the ``clear and
    saw_stars`` test): RED (observed) -
        AssertionError: raised without the main camera seeing a star
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR_NO_STARS])
    _starts(sim_hub, monkeypatch, GuideStarNotFound(NO_STAR))
    t = eng.plan.targets[0]
    await eng._maybe_recover_guiding(t)
    await eng._maybe_recover_guiding(t)
    assert not _raised(bus_lines), (
        "raised without the main camera seeing a star")


async def test_b_no_sky_verdict_at_all_raises_nothing(sim_hub, monkeypatch,
                                                      bus_lines):
    """No reading (the sky check is off) is no evidence the sky is clear."""
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR], fallback=False)
    _starts(sim_hub, monkeypatch, GuideStarNotFound(NO_STAR))
    t = eng.plan.targets[0]
    await eng._maybe_recover_guiding(t)
    await eng._maybe_recover_guiding(t)
    assert rig.probes == [], "premise: no sky reading was taken"
    assert not _raised(bus_lines)


async def test_b_a_stale_clear_verdict_does_not_count(sim_hub, monkeypatch,
                                                      bus_lines):
    """A clear reading older than the window is not "the same window".

    Mutant "no age limit" (the ``GUIDE_OBSTRUCTED_SKY_MAX_AGE_S`` test
    removed): RED (observed) -
        AssertionError: a clear reading hours old was used
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    eng._note_guide_sky_verdict(clear=True, saw_stars=True)
    clear, saw, at = eng._guide_sky_verdict
    eng._guide_sky_verdict = (clear, saw, at - 3 * 3600.0)
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    assert not _raised(bus_lines), "a clear reading hours old was used"


# ------------------------------------------------- (c) another kind of failure

async def test_c_a_failure_that_is_not_a_missing_star_raises_nothing(
        sim_hub, monkeypatch, bus_lines):
    """(c) Guiding failing twice under a clear sky for a reason that is not a
    missing star (a calibration whose axes are not square: the star WAS found)
    is a different fault, and the message would send the operator to a lens
    cap that is not there.

    Mutant "every failure counts" (``isinstance(exc, GuideStarNotFound)``
    made ``True`` in `_note_guide_start_failed`): RED (observed) -
        AssertionError: a calibration fault was called a guide-scope fault
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    calls = _starts(sim_hub, monkeypatch, DeviceError(BAD_GEOMETRY))
    t = eng.plan.targets[0]
    await eng._maybe_recover_guiding(t)
    await eng._maybe_recover_guiding(t)
    assert len(calls) == 2, "premise: both recoveries ran"
    assert not _raised(bus_lines), (
        "a calibration fault was called a guide-scope fault")
    assert "guide_scope_obstructed" not in eng.state


async def test_c_a_different_failure_between_two_no_star_ones_breaks_the_run(
        sim_hub, monkeypatch, bus_lines):
    """Two no-star failures with another kind between them are not two in a
    row.

    Mutant "the run is never broken" (the ``else:`` branch that zeroes the
    streak in `_note_guide_start_failed` deleted): RED (observed) -
        AssertionError: non-consecutive failures were counted as a run
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    eng._note_guide_sky_verdict(clear=True, saw_stars=True)
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    eng._note_guide_start_failed(DeviceError(BAD_GEOMETRY))
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    assert not _raised(bus_lines), (
        "non-consecutive failures were counted as a run")


# ------------------------------------------------------------ (d) the reset

async def test_d_a_guided_frame_ends_the_episode_and_a_later_one_raises_again(
        sim_hub, monkeypatch, bus_lines):
    """(d) Guiding held (a guided frame banked through the real
    `_record_frame`): the alert leaves the status, and a LATER episode raises
    it again, once. A frame banked UNGUIDED, or a calibration frame, does not
    end the episode.

    Mutant "never reset" (the call to `_reset_guide_obstruction` removed from
    `_record_frame`): RED (observed) -
        AssertionError: the alert outlived the guiding that cleared it
    Mutant "an unguided frame resets" (the call moved out of ``if guided:``):
    RED (observed) -
        AssertionError: an unguided frame ended the episode
    """
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    _starts(sim_hub, monkeypatch, GuideStarNotFound(NO_STAR))
    t = eng.plan.targets[0]
    step = t.steps[0]
    key = f"{t.id}:{step.id}"
    await eng._maybe_recover_guiding(t)
    await eng._maybe_recover_guiding(t)
    assert len(_raised(bus_lines)) == 1

    eng._record_frame(key, 0, t, step, {}, accepted=False, guided=False)
    assert "guide_scope_obstructed" in eng.state, (
        "an unguided frame ended the episode")

    eng._record_frame(key, 1, t, step, {}, guided=True)
    assert "guide_scope_obstructed" not in eng.state, (
        "the alert outlived the guiding that cleared it")
    assert eng._guide_nostar_streak == 0

    # A later episode: two more no-star attempts under a clear sky.
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    assert len(_raised(bus_lines)) == 1, "one attempt is not an episode"
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    assert len(_raised(bus_lines)) == 2, (
        "a later episode did not raise again after guiding held")
    assert eng.state["guide_scope_obstructed"]["message"] == MSG


async def test_d_a_new_run_starts_with_a_clean_episode(sim_hub, monkeypatch,
                                                       bus_lines):
    """The tracking is a run's own: after the reset a no-star attempt left over
    from an earlier run does not join this run's."""
    eng, rig = _rig(sim_hub, monkeypatch, [CLEAR])
    eng._note_guide_sky_verdict(clear=True, saw_stars=True)
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    eng._reset_guide_obstruction_tracking()
    eng._note_guide_sky_verdict(clear=True, saw_stars=True)
    eng._note_guide_start_failed(GuideStarNotFound(NO_STAR))
    assert not _raised(bus_lines)
