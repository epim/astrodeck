# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1467: the transparency gate must not call a focus or seeing dip cloud.

The replay of the 2026-12-09 M37 lights flagged three frames of a clear night:
two G frames at flux ratio 0.63 and 0.64 (a seeing dip) and the first Oiii frame
after the Ha to Oiii change at 0.58 (focus not settled). The cloud frames ran
0.29 to 0.57. Two things in `sequence/transparency.py`, each with a named
mutant:

* the bar: `FLUX_LOW_FRACTION` 0.60, not 0.65. Mutant: set it back to 0.65; RED
  on ``test_the_seeing_dip_ratios_are_not_low_and_the_cloud_onset_is``.
* the settle after a change: the first light after a run of another key is not
  judged. Mutant: replace the `return None` that follows the `_last_key` test in
  `judge` with `pass`; RED on
  ``test_the_first_light_after_a_filter_change_is_not_judged_and_the_next_is``.

(An HFR excuse was tried and removed: the flux is integrated, not a peak, and
the median HFR rises under thin cloud, so it cleared real cloud.)
"""
from __future__ import annotations

import pytest

from astrodeck.sequence import transparency as tr

CLEAR = {"cloudy": False, "score": 0.1, "reason": "clear"}
BASE_FLUX = 30000.0


def _info(flux: float | None, stars: int = 200):
    info: dict = {"stars": stars, "hfr": 2.4, "cloud": dict(CLEAR)}
    if flux is not None:
        info["star_flux_median"] = flux
    return info


def _seeded(key="Ha", n: int = 6):
    base = tr.TransparencyBaseline()
    for _ in range(n):
        base.add(key, _info(BASE_FLUX))
    return base


# ------------------------------------------------------------------ the bar

def test_the_seeing_dip_ratios_are_not_low_and_the_cloud_onset_is():
    base = _seeded()
    for ratio in (0.63, 0.64):
        v = base.judge("Ha", _info(BASE_FLUX * ratio))
        assert v is not None and v.low is False, ratio
    v = base.judge("Ha", _info(BASE_FLUX * 0.57))
    assert v is not None and v.low is True
    assert v.flux_ratio == pytest.approx(0.57)


@pytest.mark.parametrize("ratio", [0.29, 0.35, 0.39, 0.52, 0.57])
def test_the_replays_cloud_frames_are_low(ratio):
    v = _seeded().judge("Ha", _info(BASE_FLUX * ratio))
    assert v is not None and v.low is True


# ------------------------------------------------------- settle after change

def _two_filters():
    base = tr.TransparencyBaseline()
    for _ in range(6):
        base.add("Oiii", _info(BASE_FLUX))
    for _ in range(6):
        base.add("Ha", _info(BASE_FLUX))
    return base


def test_the_first_light_after_a_filter_change_is_not_judged_and_the_next_is():
    base = _two_filters()
    first = _info(BASE_FLUX * 0.58)  # as the first Oiii frame of the replay
    assert base.judge("Oiii", first) is None, "first frame after the change"
    # the engine folds the accepted frame in; the key is now the current one
    base.add("Oiii", first)
    second = base.judge("Oiii", _info(BASE_FLUX * 0.45))
    assert second is not None and second.low is True
    ok = base.judge("Oiii", _info(BASE_FLUX * 0.95))
    assert ok is not None and ok.low is False


def test_the_exemption_is_one_frame_of_a_key_not_a_standing_pass():
    base = _two_filters()
    assert base.judge("Oiii", _info(BASE_FLUX * 0.3)) is None
    base.add("Oiii", _info(BASE_FLUX * 0.3))
    v = base.judge("Oiii", _info(BASE_FLUX * 0.3))
    assert v is not None and v.low is True


def test_filters_interleaved_a_frame_at_a_time_never_switch_the_gate_off():
    base = tr.TransparencyBaseline()
    for _ in range(6):
        base.add("Oiii", _info(BASE_FLUX))
        base.add("Ha", _info(BASE_FLUX))
    v = base.judge("Oiii", _info(BASE_FLUX * 0.3))
    assert v is not None and v.low is True


def test_the_same_key_is_never_exempt():
    v = _seeded().judge("Ha", _info(BASE_FLUX * 0.3))
    assert v is not None and v.low is True


def test_reset_forgets_the_last_key():
    base = _two_filters()
    base.reset()
    for _ in range(6):
        base.add("Oiii", _info(BASE_FLUX))
    v = base.judge("Oiii", _info(BASE_FLUX * 0.3))
    assert v is not None and v.low is True
