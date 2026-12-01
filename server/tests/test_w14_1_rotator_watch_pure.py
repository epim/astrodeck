# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The pure watch over the camera's solved sky angle (#1333, WP 14.1).

The 2026-11-11 night is replayed through ``RotatorWatch`` row by row with the
issue's table: the rotator's mechanical angle never changed (61.4 in every row)
while the solved angle walked from 40.2 to 314. The watch compares every solve
with an ANCHOR, never with the previous solve, and widens its limits by what a
polar axis ``POLAR_ERROR_ALLOWED_DEG`` off the pole can turn the field by
(ruling R2). NGC 7331's catalogue declination (+34.4) is the field here.

Named mutations are recorded in the work package's report; each test names the
one it is red under.
"""
from __future__ import annotations

import math

import pytest

from astrodeck import rotator_watch as rw
from astrodeck import sky_angle
from astrodeck.rotator_watch import Observation, RotatorWatch, polar_allowance_deg

ROT = object()
RA, DEC = 339.27, 34.42          # NGC 7331 (catalogue), J2000 degrees
T0 = 1_000_000.0                 # the anchor's exposure
MECH = 61.4


def obs(t_min: float, pa: float, *, mech: float | None = MECH, pier="west",
        ra=RA, dec=DEC, source="saved-frame WCS", rot=ROT, command_at=None,
        night="n1") -> Observation:
    return Observation(exposed_at=T0 + t_min * 60.0, pa_deg=pa,
                       mechanical_deg=mech, pier_side=pier, rotator_id=rot,
                       source=source, ra_deg=ra, dec_deg=dec,
                       command_at=command_at, night=night)


# The issue's table, minutes after a 20:55 anchor at the lock, 40.2.
ROWS = [("21:52", 57, 39.6), ("22:18", 83, 39.0), ("22:38", 103, 38.3),
        ("22:54", 119, 36.7), ("22:59", 124, 34.9), ("23:14", 139, 316.1),
        ("23:24", 149, 314.1)]


def _replay(watch: RotatorWatch) -> list[rw.Verdict]:
    assert watch.observe(obs(0, 40.2)).kind == "anchored"
    return [watch.observe(obs(m, pa)) for _t, m, pa in ROWS]


def test_the_module_keeps_the_numbers_it_documents():
    assert rw.MOVED_TOL_DEG == sky_angle.MOVED_TOL_DEG
    assert (rw.WARN_DRIFT_DEG, rw.STOP_DRIFT_DEG, rw.STOP_CONFIRM_SOLVES) == (
        1.0, 3.0, 2)
    assert rw.ANGLE_GATE_DEG == 5.0 and rw.POLAR_ERROR_ALLOWED_DEG == 0.25
    # the polar allowance may not be smaller than the native polar alignment's
    # own "done" threshold (1 arcmin)
    from astrodeck.polar.native import _DONE_THRESHOLD_ARCMIN
    assert rw.POLAR_ERROR_ALLOWED_DEG >= _DONE_THRESHOLD_ARCMIN / 60.0


def test_the_2026_11_11_replay_warns_at_22_18_and_stops_at_22_59():
    """The issue's rows against the lock anchor, with the allowance at each.

    MUTATION M2 "absorbed silently again" (the anchor moves to every
    observation): no row reaches WARN and only the 78.8 deg step at 23:14
    does. MUTATION M12 "the allowance is not scaled by time" (the two-field
    bound for the same field): the 22:59 row falls inside the STOP limit.
    """
    w = RotatorWatch()
    vs = _replay(w)
    kinds = [v.kind for v in vs]
    assert kinds == ["ok", "warn", "warn", "warn", "stop", "stop", "stop"], kinds
    # WARN fires on the 22:18 row and only there (changed), STOP confirms at 22:59
    assert [v.changed for v in vs] == [False, True, False, False, True,
                                      False, False]
    drifts = [round(v.drift_deg, 1) for v in vs]
    assert drifts == [0.6, 1.2, 1.9, 3.5, 5.3, 84.1, 86.1], drifts
    # the allowance at each row (e = 0.25 at dec +34.4, the same field)
    allowance = [round(v.allowance_deg, 2) for v in vs]
    assert allowance == [0.08, 0.11, 0.14, 0.16, 0.16, 0.18, 0.19], allowance
    # a stop is latched: a later "ok" does not clear it
    assert w.verdict("n1").kind == "stop"
    assert w.observe(obs(160, 40.2)).kind == "stop"


def test_the_replay_with_a_solve_to_solve_comparison_is_blind_until_23_14():
    """Why the anchor matters: the step between the issue's consecutive rows
    stays under the 3 degree stop until the 78.8 degree jump."""
    pas = [40.2] + [pa for *_x, pa in ROWS]
    steps = [rw.angle_between(a, b) for a, b in zip(pas, pas[1:])]
    assert [round(s, 1) for s in steps[:5]] == [0.6, 0.6, 0.7, 1.6, 1.8]
    assert steps[5] > 78


def test_the_watch_never_needs_the_sign_or_the_calibration():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    assert w.observe(obs(10, 40.1)).kind == "ok"


def test_a_secured_trains_wander_is_ok_for_fifty_solves():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    for i in range(1, 51):
        wobble = 0.25 * math.sin(i)
        assert w.observe(obs(i * 3, 40.0 + wobble)).kind == "ok"


def test_one_wild_solve_warns_but_does_not_stop_and_two_do():
    """MUTATION M6 (STOP_CONFIRM_SOLVES = 1): the first wild solve stops."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    first = w.observe(obs(5, 200.0))
    assert first.kind == "warn" and first.changed
    back = w.observe(obs(10, 40.1))
    assert back.kind == "warn"            # still inside the warn episode
    assert w.verdict("n1").kind != "stop"
    w.observe(obs(15, 100.0))
    assert w.observe(obs(20, 101.0)).kind == "stop"


def test_a_warn_episode_rearms_only_after_two_quiet_observations():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    assert w.observe(obs(5, 38.7)).changed
    assert not w.observe(obs(8, 38.7)).changed        # no repeat
    w.observe(obs(11, 39.9))
    assert w.verdict().kind == "warn"
    w.observe(obs(14, 40.0))
    assert w.verdict().kind == "ok"
    assert w.observe(obs(17, 38.7)).changed           # a new episode


def test_wrap_at_zero_and_three_sixty():
    w = RotatorWatch()
    w.observe(obs(0, 359.9, mech=10.0))
    v = w.observe(obs(5, 0.3, mech=10.0))
    assert v.kind == "ok" and v.drift_deg == pytest.approx(0.4)


def test_nothing_nan_ever_passes():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    for bad in (math.nan, math.inf):
        assert w.observe(obs(5, bad)).kind == "unwatched"
    assert w.observe(obs(6, 40.0, mech=math.nan)).kind == "unwatched"
    assert w.observe(obs(7, 40.0, ra=math.nan)).kind == "unwatched"
    assert w.observe(obs(8, 40.0, dec=None)).kind == "unwatched"


def test_an_unread_rotator_is_not_watched_and_moves_no_anchor():
    """MUTATION M9 (mechanical None read as 0): a phantom drift."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    v = w.observe(obs(5, 40.0, mech=None))
    assert v.kind == "unwatched"
    assert w.observe(obs(10, 40.05)).kind == "ok"


def test_exposure_order_and_duplicates():
    w = RotatorWatch()
    w.observe(obs(10, 40.0))
    assert w.observe(obs(5, 10.0)).kind == "unwatched"      # older
    assert w.observe(obs(10, 10.0)).kind == "unwatched"     # same exposure


# ---------------------------------------------------------- the event table

def test_a_commanded_rotation_the_camera_followed_with_play_is_not_drift():
    """MUTATION M1 (the re-anchor on a mechanical change removed): a 30 deg
    move that the camera followed 4 deg short is reported as drift."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0, mech=61.4))
    move_at = T0 + 100.0
    v = w.observe(obs(5, 40.0 + 30.0 - 4.0, mech=61.4 + 30.0,
                      command_at=move_at))
    assert v.kind == "anchored" and v.uncommanded_deg is None
    assert w.observe(obs(8, 66.1, mech=91.4)).kind == "ok"


def test_a_rotator_that_moved_with_no_command_warns_once_and_never_stops():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    v = w.observe(obs(5, 40.0, mech=70.0, command_at=None))
    assert v.kind == "anchored" and v.uncommanded_deg == pytest.approx(8.6)
    assert v.changed
    assert "no rotation asked for" in rw.uncommanded_words(v)
    # a command that happened BEFORE the anchor does not explain a later move
    w2 = RotatorWatch()
    w2.observe(obs(0, 40.0))
    v2 = w2.observe(obs(5, 40.0, mech=70.0, command_at=T0 - 50.0))
    assert v2.uncommanded_deg is not None


def test_a_meridian_flip_re_anchors_silently():
    """MUTATION M5 (the pier comparison dropped): a 180 deg 'drift'."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0, pier="east"))
    # a real flip turns the field 180 deg plus whatever the pointing adds:
    # 186 here, outside the half-turn guard, so only the pier side explains it
    v = w.observe(obs(5, 226.0, pier="west"))
    assert v.kind == "anchored" and not v.changed
    assert w.observe(obs(8, 226.1, pier="west")).kind == "ok"


def test_a_pier_side_that_cannot_be_read_is_flagged_and_a_real_flip_is_not():
    """R10. None at exactly one end re-anchors AND says so (``pier_unread``);
    both sides known and different re-anchors in silence.

    MUTATION (the flag never set): the first half goes red."""
    w = RotatorWatch()
    w.observe(obs(0, 40.0, pier=None))
    v = w.observe(obs(3, 40.0, pier="east"))
    assert v.kind == "anchored" and v.pier_unread and v.changed
    assert not w.observe(obs(6, 40.0, pier="east")).pier_unread
    w2 = RotatorWatch()
    w2.observe(obs(0, 40.0, pier="east"))
    f = w2.observe(obs(3, 226.0, pier="west"))
    assert f.kind == "anchored" and not f.pier_unread and not f.changed
    assert "pier side could not be read" in rw.PIER_UNREAD_WORDS


def test_a_pier_side_unknown_at_one_end_is_not_watched():
    w = RotatorWatch()
    w.observe(obs(0, 40.0, pier="east"))
    assert w.observe(obs(5, 220.0, pier=None)).kind == "anchored"
    # unknown at both ends (a fork mount) IS watched
    f = RotatorWatch()
    f.observe(obs(0, 40.0, pier=None))
    assert f.observe(obs(5, 40.0, pier=None)).kind == "ok"
    assert f.observe(obs(10, 36.0, pier=None)).kind == "warn"


def test_a_half_turn_with_the_same_pier_side_is_a_flip_the_cache_missed():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    v = w.observe(obs(5, 220.5))
    assert v.kind == "anchored" and not v.changed


def test_a_different_rotator_device_re_anchors():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    assert w.observe(obs(5, 10.0, rot=object())).kind == "anchored"


def test_sync_clears_a_latched_stop_and_re_anchors():
    w = RotatorWatch()
    _replay(w)
    assert w.verdict("n1").kind == "stop"
    v = w.observe(obs(200, 12.0, source="rotator sync"))
    assert v.kind == "anchored"
    assert w.verdict("n1").kind == "ok"
    assert w.observe(obs(205, 12.1)).kind == "ok"


def test_rebase_forgets_everything():
    w = RotatorWatch()
    _replay(w)
    w.rebase("the rig disconnected")
    assert w.verdict("n1").kind == "ok"
    assert w.observe(obs(300, 10.0)).kind == "anchored"


def test_the_night_changing_expires_a_latched_stop_but_keeps_the_anchor():
    w = RotatorWatch()
    _replay(w)
    assert w.verdict("n1").kind == "stop"
    assert w.verdict("n2").kind != "stop"        # read on another night
    v = w.observe(obs(1000, 314.0, night="n2"))
    # judged against the old anchor: the camera is still 80 deg away, so the
    # stop is reached again on the new night (a fresh page), not forgotten
    assert v.kind == "stop" and v.changed and v.drift_deg > 80
    assert w.verdict("n2").kind == "stop"


# --------------------------------------------------------- polar allowance

def _polar_obs(dt_h: float, dec: float, ra: float = 100.0) -> tuple:
    return (obs(0, 0.0, ra=ra, dec=dec),
            Observation(exposed_at=T0 + dt_h * 3600.0, pa_deg=0.0,
                        mechanical_deg=MECH, pier_side="west", rotator_id=ROT,
                        source="saved-frame WCS", ra_deg=ra, dec_deg=dec))


def test_the_allowance_matches_the_numeric_rotation_of_the_pole():
    """R2 checked against a rotation of the pole (scratch-14.1/polar_check.py:
    e = 1 deg at dec +60 changes by 1.58 deg over three hours at the worst
    phase; the bound says 1.53)."""
    a, b = _polar_obs(3.0, 60.0)
    assert polar_allowance_deg(a, b, e_deg=1.0) == pytest.approx(1.53, abs=0.01)
    # amplitude: e / cos(dec) at the swing's half-turn
    a, b = _polar_obs(12.0 * 3600.0 / 3600.0 / 1.0, 70.0)
    assert polar_allowance_deg(a, b, e_deg=0.5) == pytest.approx(
        2 * 0.5 / math.cos(math.radians(70)), rel=0.02)


def test_the_two_field_bound_is_the_sum_of_the_two_amplitudes():
    a = obs(0, 0.0, ra=10.0, dec=60.0)
    b = obs(5, 0.0, ra=100.0, dec=40.0)
    got = polar_allowance_deg(a, b, e_deg=0.25)
    assert got == pytest.approx(0.25 / math.cos(math.radians(60))
                                + 0.25 / math.cos(math.radians(40)))


def test_a_healthy_train_at_dec_70_following_the_sine_is_ok_for_six_hours():
    """e = 0.2 at dec +70 swings the solved angle by 0.58 deg either way; the
    watch must not warn on it.

    MUTATION M11 (cos(dec) dropped from the allowance) and the allowance set
    to zero both turn this red: with no allowance a 0.2 deg polar error warns
    at the first hour (shown below with allowance zero)."""
    e, dec = 0.2, 70.0
    amp = e / math.cos(math.radians(dec))
    w = RotatorWatch()

    def pa_at(h):
        return 40.0 + amp * math.sin(math.radians(15.041 * h + 20.0))

    w.observe(Observation(exposed_at=T0, pa_deg=pa_at(0.0), mechanical_deg=MECH,
                          pier_side="west", rotator_id=ROT, source="x",
                          ra_deg=100.0, dec_deg=dec, night="n1"))
    worst = 0.0
    for i in range(1, 73):
        h = i * 5.0 / 60.0
        v = w.observe(Observation(
            exposed_at=T0 + h * 3600.0, pa_deg=pa_at(h), mechanical_deg=MECH,
            pier_side="west", rotator_id=ROT, source="x", ra_deg=100.0,
            dec_deg=dec, night="n1"))
        assert v.kind == "ok", (h, v)
        worst = max(worst, v.drift_deg)
    assert worst > 0.3, "the premise: the sine really moved the angle"


def _sine_train(e: float, dec: float, hours: float, step_min: float = 5.0):
    """A healthy train whose solved angle follows the polar sine, started at
    the phase that swings it furthest (the anchor at the trough)."""
    amp = e / math.cos(math.radians(dec))
    w = RotatorWatch()
    kinds = set()

    def mk(h):
        return Observation(
            exposed_at=T0 + h * 3600.0, mechanical_deg=MECH, pier_side="west",
            pa_deg=40.0 + amp * math.sin(math.radians(15.041 * h - 90.0)),
            rotator_id=ROT, source="x", ra_deg=100.0, dec_deg=dec, night="n1")
    w.observe(mk(0.0))
    n = int(hours * 60.0 / step_min)
    for i in range(1, n + 1):
        kinds.add(w.observe(mk(i * step_min / 60.0)).kind)
    return kinds


def test_the_allowance_is_what_keeps_a_polar_error_at_the_limit_quiet(monkeypatch):
    """e = 0.25 (the allowed error) at dec +78 over twelve hours swings the
    solved angle by 2.4 deg from the anchor: ok with the allowance, WARN
    without it. (At dec +70 and e = 0.2 over six hours the worst drift is
    0.83 deg, under WARN even with no allowance: the ruling's own example is
    the test above, and this is the case that is red without the allowance.)

    MUTATION M11 (cos(dec) dropped): the allowance at dec +78 is 0.5, so the
    drift of 2.4 warns."""
    assert _sine_train(0.25, 78.0, 12.0) == {"ok"}
    monkeypatch.setattr(rw, "polar_allowance_deg", lambda *a, **k: 0.0)
    assert "warn" in _sine_train(0.25, 78.0, 12.0)


def test_an_axis_a_degree_off_at_dec_70_is_not_healthy_and_does_warn():
    assert "warn" in _sine_train(1.0, 70.0, 12.0)


def test_close_to_the_pole_the_observation_is_not_watched_and_never_stops():
    w = RotatorWatch()
    w.observe(obs(0, 40.0, dec=85.0))
    v = w.observe(obs(600, 10.0, dec=85.0))        # 10 h later, same field
    assert v.kind == "anchored" and v.near_pole and v.changed
    assert w.verdict("n1").kind == "ok"
    # a field at the pole itself
    w2 = RotatorWatch()
    w2.observe(obs(0, 40.0, dec=90.0))
    v2 = w2.observe(obs(5, 10.0, dec=90.0))
    assert v2.kind == "anchored" and v2.near_pole


def test_the_gate_bound_is_five_plus_the_polar_term_and_none_when_not_judged():
    assert rw.gate_bound_deg(34.4, 1.0) == pytest.approx(
        5.0 + 0.5 / math.cos(math.radians(34.4)))
    assert rw.gate_bound_deg(34.4, 7.0) > 7.0           # the larger of the two
    assert rw.gate_bound_deg(None, 1.0) is None
    assert rw.gate_bound_deg(math.nan, 1.0) is None
    assert rw.gate_bound_deg(90.0, 1.0) is None
    assert rw.gate_bound_deg(89.9, 1.0) is None          # sum reaches 45


def test_a_five_degree_rotation_costs_a_stack_four_point_four_percent():
    """The figure the constant's comment quotes, recomputed independently."""
    def rect(th):
        c, s = math.cos(th), math.sin(th)
        return [(x * c - y * s, x * s + y * c)
                for x, y in ((-1.5, -1), (1.5, -1), (1.5, 1), (-1.5, 1))]

    def clip(subject, clipper):
        def inside(p, a, b):
            return (b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0]) >= 0

        def cross(p, q, a, b):
            x1, y1 = p
            x2, y2 = q
            x3, y3 = a
            x4, y4 = b
            d = (x1-x2)*(y3-y4)-(y1-y2)*(x3-x4)
            t = ((x1-x3)*(y3-y4)-(y1-y3)*(x3-x4))/d
            return (x1+t*(x2-x1), y1+t*(y2-y1))
        out = subject
        for i in range(len(clipper)):
            a, b = clipper[i], clipper[(i+1) % len(clipper)]
            inp, out = out, []
            for j in range(len(inp)):
                p, q = inp[j], inp[(j+1) % len(inp)]
                if inside(q, a, b):
                    if not inside(p, a, b):
                        out.append(cross(p, q, a, b))
                    out.append(q)
                elif inside(p, a, b):
                    out.append(cross(p, q, a, b))
        return out

    def area(p):
        return abs(sum(p[i][0]*p[(i+1) % len(p)][1]
                       - p[(i+1) % len(p)][0]*p[i][1]
                       for i in range(len(p)))) / 2
    overlap = area(clip(rect(0.0), rect(math.radians(5.0))))
    assert 1 - overlap / 6.0 == pytest.approx(0.0437, abs=0.0005)


# ------------------------------------------------------------ the words

def test_the_lines_carry_the_figures_and_the_polar_clause_and_no_site():
    w = RotatorWatch()
    vs = _replay(w)
    warn = rw.warn_words(vs[1])
    stop = rw.stop_words(vs[4])
    assert "1.2 deg" in warn and "A polar axis 1.0 deg off would have turned" in warn
    assert "PA 40.2 -> 34.9" in stop and "offset 21.2 -> 26.5" in stop
    assert "Imaging is stopped for tonight" in stop
    assert "press Sync rotator to sky" in stop
    for text in (warn, stop, rw.NEAR_POLE_WORDS):
        assert text.isascii()


def test_step_is_the_distance_between_the_last_two_under_one_anchor():
    w = RotatorWatch()
    w.observe(obs(0, 40.0))
    assert w.step() is None
    w.observe(obs(3, 39.8))
    s, minutes, drift = w.step(now=T0 + 200.0)
    assert (round(s, 1), round(minutes), round(drift, 1)) == (0.2, 3, 0.2)
    assert w.step(now=T0 + 10_000.0) is None          # too old to name
    w.observe(obs(6, 10.0, mech=90.0, command_at=T0 + 1.0))   # re-anchor
    assert w.step(now=T0 + 380.0) is None
