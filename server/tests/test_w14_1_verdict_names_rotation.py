# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The eccentricity warning names rotation when the solved angle moved between
frames (#1333, WP 14.1, item 3 of the issue).

On 2026-11-11 thirteen frames from 22:56 said "defocus or trailing" with the
guide RMS at about 3 arcsec while the solved sky angle moved 1.6 and 1.8 deg
between the solves before them. The frame being judged has not been solved yet
(its solve lands during the next exposure), so the sentence names the solved
frames before it. With no solve to compare, or only noise between them, it is
byte for byte what it always was.
"""
from __future__ import annotations

import pytest

from _wall_clock import _WallClock
from astrodeck import rotator_watch as rw
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine
from astrodeck.sequence.models import SequencePlan

ROT = object()
T0 = 2_000_000.0
INFO = {"ecc": 0.69, "star_list": [{"ecc": 0.9}] * 10 + [{"ecc": 0.3}] * 4,
        "stars": 87}
TODAY = ('frame eccentricity median 0.69 above ceiling 0.65, 71% of 14 stars '
         'above 0.80 - defocus or trailing; guide RMS 3.0"')


def _engine() -> SequenceEngine:
    eng = SequenceEngine(Hub())
    eng.plan = SequencePlan(name="p", targets=[])
    return eng


def _obs(minutes: float, pa: float, **kw) -> rw.Observation:
    base = dict(exposed_at=T0 + minutes * 60.0, pa_deg=pa, mechanical_deg=61.4,
                pier_side="west", rotator_id=ROT, source="saved-frame WCS",
                ra_deg=339.0, dec_deg=34.4, night="n1")
    base.update(kw)
    return rw.Observation(**base)


def _reason(eng, now_minutes: float, monkeypatch, info=None) -> str:
    """The sentence the policy gives at ``now_minutes`` after T0, with the
    engine's clock a virtual one (never the real ``time`` module patched)."""
    import astrodeck.sequence.engine as engine_mod
    monkeypatch.setattr(engine_mod, "time", _WallClock(
        T0 + now_minutes * 60.0, real_monotonic=True))
    return eng._policy.eccentricity_reject_reason(
        INFO if info is None else info, guide_rms=3.0,
        turn=eng._turn_evidence())


def test_with_no_observation_the_sentence_is_unchanged(monkeypatch):
    eng = _engine()
    assert _reason(eng, 5, monkeypatch) == TODAY
    assert eng._policy.eccentricity_reject_reason(INFO, guide_rms=3.0) == TODAY


def test_one_observation_and_a_step_inside_the_noise_say_nothing_new(monkeypatch):
    eng = _engine()
    w = eng.hub.rotator_watch
    w.observe(_obs(0, 40.0))
    assert _reason(eng, 5, monkeypatch) == TODAY                      # one observation
    w.observe(_obs(3, 39.8))                             # 0.2 deg, under 0.3
    assert _reason(eng, 5, monkeypatch) == TODAY


def test_a_step_above_the_noise_names_rotation_with_the_figures(monkeypatch):
    """MUTATION M8 (the engine passes no ``turn``, or the policy ignores it):
    the sentence still says defocus or trailing."""
    eng = _engine()
    w = eng.hub.rotator_watch
    w.observe(_obs(0, 40.2))
    w.observe(_obs(5, 38.6))
    reason = _reason(eng, 8, monkeypatch)
    assert reason.startswith("frame eccentricity median 0.69 above ceiling "
                             "0.65, 71% of 14 stars above 0.80 - ")
    assert "the camera's sky angle moved 1.6 deg in the last 5 min between " \
           "solved frames (1.6 deg since its reference solve) while the " \
           "rotator did not move, so the field is rotating" in reason
    assert reason.endswith('; guide RMS 3.0"')
    assert "defocus or trailing" not in reason
    assert len(reason) < 400 and reason.isascii()


def test_a_drift_under_one_degree_leaves_out_the_reference_clause(monkeypatch):
    eng = _engine()
    w = eng.hub.rotator_watch
    w.observe(_obs(0, 40.0))
    w.observe(_obs(3, 39.5))
    reason = _reason(eng, 5, monkeypatch)
    assert "moved 0.5 deg" in reason and "reference solve" not in reason


def test_the_fraction_rule_names_it_too(monkeypatch):
    eng = _engine()
    w = eng.hub.rotator_watch
    w.observe(_obs(0, 40.0))
    w.observe(_obs(4, 38.0))
    marks = ([{"ecc": 0.90}] * 6) + ([{"ecc": 0.30}] * 6)
    reason = _reason(eng, 6, monkeypatch, info={"ecc": 0.60, "star_list": marks})
    assert "under the 0.65 ceiling" in reason and "so the field is rotating" in reason


def test_a_step_across_a_rotator_move_or_a_flip_does_not_name_rotation(monkeypatch):
    """The step is taken under ONE anchor: a re-anchor in between (a move, a
    flip) leaves nothing to compare."""
    eng = _engine()
    w = eng.hub.rotator_watch
    w.observe(_obs(0, 40.0))
    w.observe(_obs(3, 10.0, mechanical_deg=91.4, command_at=T0 + 60.0))
    assert _reason(eng, 5, monkeypatch) == TODAY
    w.observe(_obs(6, 190.0, pier_side="east"))
    assert _reason(eng, 8, monkeypatch) == TODAY


def test_an_old_pair_does_not_name_rotation(monkeypatch):
    eng = _engine()
    w = eng.hub.rotator_watch
    w.observe(_obs(0, 40.0))
    w.observe(_obs(3, 38.0))
    assert _reason(eng, 3 + 16, monkeypatch) == TODAY       # newer than 900 s ago no longer


def test_a_bare_engine_with_no_hub_watch_is_unchanged():
    eng = _engine()
    eng.hub = object()
    assert eng._turn_evidence() is None
    assert eng._watch_verdict() is None


def test_check_quality_uses_the_evidence_end_to_end(monkeypatch):
    """The whole path: ``_check_quality`` rejects on eccentricity and its
    warning line carries the rotation words."""
    from astrodeck.events import bus
    eng = _engine()
    eng.hub.rotator_watch.observe(_obs(0, 40.0))
    eng.hub.rotator_watch.observe(_obs(3, 38.0))
    import astrodeck.sequence.engine as engine_mod
    monkeypatch.setattr(engine_mod, "time", _WallClock(T0 + 5 * 60.0,
                                                       real_monotonic=True))
    said = []
    monkeypatch.setattr(bus, "log", lambda lv, m, s="", **k: said.append(m))
    ok = eng._check_quality(dict(INFO), record=False)
    assert ok is False
    assert any("so the field is rotating" in m for m in said), said
