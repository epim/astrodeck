# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 14.3 (#1283): a NINA guide step is stamped once, when it is first seen.

NINA's /equipment/guider/graph returns a rolling window of steps with no time
of their own. The guider used to restamp the whole window with the poll time on
every poll, so a step from before an exposure read as inside it. Here the
guider's clock is a test double the test moves; nothing sleeps.
"""
from types import SimpleNamespace

import pytest

from astrodeck.devices import nina
from astrodeck.devices.nina import NinaGuider
from astrodeck.sequence.engine import guide_verdict


class _Clock:
    def __init__(self, now: float):
        self.now = now

    def time(self) -> float:
        return self.now


class _Bus:
    def __init__(self):
        self.logged: list[tuple[str, str]] = []

    def log(self, level, message, *_):
        self.logged.append((level, message))

    def publish(self, *_a, **_k):
        return None


@pytest.fixture
def clock(monkeypatch):
    c = _Clock(990.0)
    monkeypatch.setattr(nina, "time", c)
    return c


@pytest.fixture
def bus(monkeypatch):
    b = _Bus()
    monkeypatch.setattr(nina, "bus", b)
    return b


def _steps(values):
    """NINA step dicts; one value per step, RA = value, DEC = -value."""
    return [{"RADistanceRawDisplay": v, "DECDistanceRawDisplay": -v}
            for v in values]


def _guider(clock) -> NinaGuider:
    """A guider whose guiding began at the clock's time (990)."""
    g = NinaGuider(client=None)
    g._guiding = True
    g._pixel_scale_known = True
    g._begin_session()
    return g


def _poll(g, clock, at, values):
    clock.now = at
    g._absorb_steps(_steps(values))


def _stamps(g: NinaGuider) -> list[tuple[float, float]]:
    return [(s["t"], s["ra"]) for s in g._recent]


def _verdict(g, lo, hi):
    stats = SimpleNamespace(recent=list(g._recent), is_arcsec=True,
                            image_scale=1.0)
    return guide_verdict(stats, lo, hi, 3.0)


def _run(start, n=6):
    return [float(i) for i in range(start, start + n)]


def _unaligned(bus):
    return [m for lvl, m in bus.logged
            if lvl == "warning" and "do not line up" in m]


def test_two_polls_stamp_each_step_once(clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1))
    _poll(g, clock, 1010.0, _run(3))
    # 1.0 and 2.0 fell off the window, 3.0 to 6.0 keep their first stamp, 7.0
    # and 8.0 arrived between the polls and carry the second poll's time.
    assert [t for t, _ in _stamps(g)] == [990.0] * 4 + [1010.0] * 2
    assert [r for _, r in _stamps(g)] == _run(3)


def test_equal_values_are_matched_by_sequence_not_by_value(clock, bus):
    g = _guider(clock)
    window = [0.5, 0.5, 0.5, 0.7, 0.5, 0.5]
    _poll(g, clock, 1000.0, window)
    _poll(g, clock, 1002.0, window[2:] + [0.5, 0.9])
    assert [t for t, _ in _stamps(g)] == [990.0] * 4 + [1002.0] * 2


def test_an_unchanged_window_is_neither_restamped_nor_counted(clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1))
    _poll(g, clock, 1010.0, _run(3))
    first = _stamps(g)
    for at in (1020.0, 1030.0, 1040.0, 1050.0):
        _poll(g, clock, at, _run(3))
    assert _stamps(g) == first
    assert _unaligned(bus) == []


def test_first_poll_steps_carry_the_moment_guiding_began(clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1))
    assert {t for t, _ in _stamps(g)} == {990.0}


def test_an_empty_window_then_a_full_one_dates_the_steps_at_the_empty_look(
        clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, [])
    _poll(g, clock, 1010.0, _run(1))
    assert {t for t, _ in _stamps(g)} == {1000.0}
    # The empty look was datable: the next overlapping poll dates its arrivals.
    _poll(g, clock, 1020.0, _run(3))
    assert [t for t, _ in _stamps(g)] == [1000.0] * 4 + [1020.0] * 2


def test_no_overlap_polls_stamp_the_last_datable_look_and_warn_once(
        clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1))
    at = 1000.0
    for i in range(1, 11):
        at += 10.0
        _poll(g, clock, at, _run(100 * i))
        # Every step carries the last datable look (guiding began at 990), and
        # an exposure that began after it reads the guider as silent.
        assert {t for t, _ in _stamps(g)} == {990.0}
        assert _verdict(g, at - 5.0, at + 2.0).silent is True
        assert len(_unaligned(bus)) == (1 if i >= 3 else 0)
    # An overlap dates new steps again, and does not re-arm the warning.
    _poll(g, clock, 1200.0, _run(1002))
    assert [t for t, _ in _stamps(g)][-2:] == [1200.0] * 2
    for i in range(1, 5):
        _poll(g, clock, 1200.0 + 10.0 * i, _run(5000 * i))
    assert len(_unaligned(bus)) == 1
    # A new guiding session re-arms it.
    clock.now = 1300.0
    g._begin_session()
    _poll(g, clock, 1305.0, _run(8000))
    for i in range(1, 6):
        _poll(g, clock, 1305.0 + 10.0 * i, _run(9000 * i))
    assert len(_unaligned(bus)) == 2
    assert all("1002" not in m and "9000" not in m for m in _unaligned(bus))


def test_newest_first_windows_stamp_each_step_once(clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, [6.0, 5.0, 4.0, 3.0, 2.0, 1.0])
    _poll(g, clock, 1010.0, [8.0, 7.0, 6.0, 5.0, 4.0, 3.0])
    # The arrivals (8.0, 7.0) are at the head, stamped at the poll they first
    # appeared in; the others keep their first stamp.
    assert _stamps(g) == [(1010.0, 8.0), (1010.0, 7.0), (990.0, 6.0),
                          (990.0, 5.0), (990.0, 4.0), (990.0, 3.0)]
    # An exposure covering the arrival is judged on exactly the arrivals.
    verdict = _verdict(g, 1005.0, 1012.0)
    assert verdict.samples == 2
    assert verdict.rms == pytest.approx(
        (((8.0 ** 2 + 8.0 ** 2) + (7.0 ** 2 + 7.0 ** 2)) / 2) ** 0.5)
    assert _unaligned(bus) == []


def test_exposure_begun_after_a_no_overlap_poll_is_not_judged_on_older_steps(
        clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1))
    _poll(g, clock, 1010.0, _run(101))
    # The exposure opened at 1005, after those steps may well have happened.
    assert _verdict(g, 1005.0, 1012.0).silent is True


def test_exposure_covering_an_arrival_is_judged_on_it(clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1))
    _poll(g, clock, 1010.0, _run(2))
    verdict = _verdict(g, 1005.0, 1012.0)
    assert verdict.rms is not None and verdict.samples == 1


def _published(g):
    return g.stats().recent


def _verdict_published(g, lo, hi):
    stats = g.stats()
    return guide_verdict(stats, lo, hi, 3.0)


def _long_newest_first(top, n=150):
    return [float(v) for v in range(top, top - n, -1)]


def test_newest_first_history_longer_than_120_publishes_the_newest_120(
        clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _long_newest_first(150))
    _poll(g, clock, 1010.0, _long_newest_first(152))
    recent = _published(g)
    assert len(recent) == 120
    assert [s["ra"] for s in recent] == _long_newest_first(152, 120)
    assert [(s["t"], s["ra"]) for s in recent[:2]] == [(1010.0, 152.0),
                                                       (1010.0, 151.0)]
    verdict = _verdict_published(g, 1005.0, 1012.0)
    assert verdict.samples == 2
    assert verdict.rms == pytest.approx(
        (((152.0 ** 2) * 2 + (151.0 ** 2) * 2) / 2) ** 0.5)


def test_oldest_first_history_longer_than_120_publishes_the_newest_120(
        clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _run(1, 150))
    _poll(g, clock, 1010.0, _run(3, 150))
    recent = _published(g)
    assert len(recent) == 120
    assert [s["ra"] for s in recent] == _run(33, 120)
    assert [(s["t"], s["ra"]) for s in recent[-2:]] == [(1010.0, 151.0),
                                                        (1010.0, 152.0)]
    verdict = _verdict_published(g, 1005.0, 1012.0)
    assert verdict.samples == 2
    assert verdict.rms == pytest.approx(
        (((151.0 ** 2) * 2 + (152.0 ** 2) * 2) / 2) ** 0.5)


def test_an_unchanged_window_does_not_flip_the_observed_direction(clock, bus):
    g = _guider(clock)
    _poll(g, clock, 1000.0, _long_newest_first(150))
    _poll(g, clock, 1010.0, _long_newest_first(152))
    _poll(g, clock, 1020.0, _long_newest_first(152))
    # Still the head that is published, right after the unchanged poll.
    assert [s["ra"] for s in _published(g)] == _long_newest_first(152, 120)
    _poll(g, clock, 1030.0, _long_newest_first(154))
    recent = _published(g)
    assert [(s["t"], s["ra"]) for s in recent[:2]] == [(1030.0, 154.0),
                                                       (1030.0, 153.0)]
    assert _verdict_published(g, 1025.0, 1032.0).samples == 2
