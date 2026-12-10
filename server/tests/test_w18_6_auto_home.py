# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The mount homes by itself when its position is unknown (#1464, item 5).

The owner's ruling of 2026-12-09: needing a person at the scope after a power
loss is a defect. The resume ladder (before any solve or slew) and the sun
watch used to HOLD while the position latch was set. With
``safety.auto_home_when_position_unknown`` on (the default) they now send the
mount's own go-home (``find_home``, ``:hC#``) once per episode and go on when
it clears the latch. Home is never a goto: the doubles here count every call,
and a failed home must leave the ladder with no solve-and-centre.

Cases: ON (homed, then solved and centred from a known position), OFF (exactly
the old hold, no home sent), FAILURE (a raise, a timeout and a home that did
not confirm all hold with "Automatic Home failed."), ONCE-ONLY (no second home
in an episode, and a new episode after the position was known homes again),
and the sun watch's ON / OFF / FAILURE.

Mutants (byte backup, run -n0, restored): ``m_on_ladder_never_homes`` (the
``auto_home_if_position_unknown`` call in ``ResumeArm._recover`` removed)
is killed by ``test_ladder_on_homes_before_any_solve_then_goes_ahead``;
``m_once_retries`` (the ``state == _FAILED`` return in
``auto_home_if_position_unknown`` removed) is killed by
``test_a_failed_home_is_not_retried_in_the_same_episode``.
"""
from __future__ import annotations

import asyncio

import pytest

from test_850_resume_sync_refused import (  # noqa: F401 (fixtures too)
    _Connected, _Hub, _arm, _isolated_sessions, _session, fp)
from test_sun_watch import FakeHub, FakeTel, JUNE_TS  # noqa: F401
from test_sun_watch import cfg as _sun_cfg, pinned_sun  # noqa: F401
from test_w14_sun_watch_blind_fallback import _driven, _tick_n

import astrodeck.auto_home as auto_home
import astrodeck.sequence.resume_arm as ra
from astrodeck.config import AppConfig

_CENTRED = {"centered": True, "error_arcmin": 0.3, "attempts": 1}


class _HomeTel:
    """A mount whose position is unknown and which has a go-home. ``mode``
    says what a home does: ``clears`` (the sensor was found), ``unconfirmed``
    (returns, no sensor), ``raises`` or ``hangs``."""
    connected = True
    can_find_home = True
    name = "Mount"

    def __init__(self, calls: list[str], mode: str = "clears"):
        self.calls = calls
        self.mode = mode
        self.home_calls = 0
        self.position_known = False
        self.home_confirmed = None

    async def find_home(self) -> None:
        self.home_calls += 1
        self.calls.append("home")
        if self.mode == "raises":
            raise RuntimeError("the mount stopped answering")
        if self.mode == "hangs":
            await asyncio.sleep(3600)
        if self.mode == "clears":
            self.position_known = True
            self.home_confirmed = True
        else:
            self.home_confirmed = False


def _conf(on: bool = True) -> AppConfig:
    conf = AppConfig()
    conf.safety.auto_home_when_position_unknown = on
    return conf


def _ladder(monkeypatch, mode: str = "clears", *, on: bool = True):
    conf = _conf(on)
    monkeypatch.setattr(ra.config_store, "cfg", lambda: conf)
    hub = _Hub(solve_raises=None, centring=_CENTRED)
    tel = _HomeTel(hub.calls, mode)
    hub.devices["telescope"] = tel
    return hub, tel, _arm(hub, monkeypatch)


async def _try(arm):
    """One ladder attempt as ``tick`` reports it: the ladder's reason with the
    home note ``tick`` adds (``_with_home_note``)."""
    return arm._with_home_note(await arm._recover(_session()))


def test_the_setting_is_on_by_default():
    assert AppConfig().safety.auto_home_when_position_unknown is True


async def test_ladder_on_homes_before_any_solve_then_goes_ahead(
        monkeypatch, bus_lines):
    """ON. The latch is set; the ladder sends the go-home first, the home
    clears it, and the solve and centre then run from a known position, with
    one warning that says why and no position in it. Mutant
    ``m_on_ladder_never_homes``."""
    hub, tel, arm = _ladder(monkeypatch)
    reason = await arm._recover(_session())
    assert reason is None, reason
    assert hub.calls == ["home", "solve", "center"], hub.calls
    said = [m for lvl, m, s in bus_lines if "homing on its own" in m]
    assert len(said) == 1, bus_lines
    assert "power loss" in said[0] and ":hC#" in said[0], said
    assert any("automatic Home finished" in m for _l, m, _s in bus_lines)


async def test_ladder_off_holds_exactly_as_before_and_sends_no_home(
        monkeypatch, bus_lines):
    """OFF. No home is sent: the ladder does what it did before #1464 item 5
    (a driver that still says unknown holds, with the old words and no
    suffix)."""
    hub, tel, arm = _ladder(monkeypatch, on=False)
    reason = await arm._recover(_session())
    assert tel.home_calls == 0 and "home" not in hub.calls, hub.calls
    assert "center" not in hub.calls, hub.calls
    assert reason is not None and "Automatic Home failed" not in reason, reason
    assert not any("homing on its own" in m for _l, m, _s in bus_lines)


@pytest.mark.parametrize("mode", ["unconfirmed", "raises", "hangs"])
async def test_ladder_failure_holds_with_the_old_words_plus_the_note(
        monkeypatch, bus_lines, mode):
    """FAILURE. A home that returns without the sensor, raises, or runs past
    the bound holds, nothing is slewed or centred, and the reason is the old
    words plus "Automatic Home failed."."""
    monkeypatch.setattr(auto_home, "AUTO_HOME_TIMEOUT_S", 0.05)
    hub, tel, arm = _ladder(monkeypatch, mode)
    reason = await _try(arm)
    assert tel.home_calls == 1
    assert "center" not in hub.calls, hub.calls
    assert reason is not None and reason.endswith(" Automatic Home failed."), reason
    assert any("automatic Home failed" in m for _l, m, _s in bus_lines)


async def test_a_failed_home_is_not_retried_in_the_same_episode(
        monkeypatch, bus_lines):
    """ONCE-ONLY. A second ladder try in the same episode sends no second
    home, still holds with the note, and a NEW episode (the position known,
    then latched again) homes again. Mutant ``m_once_retries``."""
    hub, tel, arm = _ladder(monkeypatch, "unconfirmed")
    first = await _try(arm)
    second = await _try(arm)
    assert tel.home_calls == 1, tel.home_calls
    assert first.endswith(" Automatic Home failed.")
    assert second.endswith(" Automatic Home failed."), second
    # The episode ends when the position is seen known; the next latch is new.
    tel.position_known = True
    assert (await auto_home.auto_home_if_position_unknown(
        hub, who="t", reason="r", cfg=_conf())).outcome == auto_home.NOT_NEEDED
    tel.position_known = False
    tel.mode = "clears"
    await arm._recover(_session())
    assert tel.home_calls == 2, tel.home_calls


async def test_a_second_path_during_a_home_in_flight_sends_none(monkeypatch):
    """Two paths seeing the same latch send ONE home."""
    hub, tel, arm = _ladder(monkeypatch, "hangs")
    monkeypatch.setattr(auto_home, "AUTO_HOME_TIMEOUT_S", 0.3)
    first = asyncio.ensure_future(auto_home.auto_home_if_position_unknown(
        hub, who="a", reason="r", cfg=_conf()))
    await asyncio.sleep(0.05)
    other = await auto_home.auto_home_if_position_unknown(
        hub, who="b", reason="r", cfg=_conf())
    assert other.outcome == auto_home.BUSY, other
    await first
    assert tel.home_calls == 1


async def test_a_mount_with_no_go_home_is_left_to_hold(monkeypatch):
    hub, tel, _arm_ = _ladder(monkeypatch)
    tel.can_find_home = False
    out = await auto_home.auto_home_if_position_unknown(
        hub, who="t", reason="r", cfg=_conf())
    assert out.outcome == auto_home.UNAVAILABLE and tel.home_calls == 0


# ============================================================== the sun watch

class _SunHomeTel(FakeTel):
    can_find_home = True
    name = "Mount"

    def __init__(self, mode: str = "clears", **kw):
        super().__init__(**kw)
        self.mode = mode
        self.home_calls = 0
        self.position_known = False
        self.home_confirmed = None

    async def find_home(self) -> None:
        self.home_calls += 1
        self.calls.append("home")
        if self.mode == "clears":
            self.position_known = True
            self.home_confirmed = True
        else:
            self.home_confirmed = False


def _sun_rig(mode: str):
    hub = FakeHub()
    tel = _SunHomeTel(mode, hub=hub, tracking=True)
    hub.devices["telescope"] = tel
    return hub, tel


async def test_sun_watch_on_homes_once_and_carries_on(
        _sun_cfg, pinned_sun, bus_lines):
    hub, tel = _sun_rig("clears")
    w, now = _driven(hub)
    await _tick_n(w, now, 3)
    assert tel.home_calls == 1, tel.home_calls
    assert tel.position_known is True
    assert any("sun watch: the mount's position is unknown" in m
               and "homing on its own" in m for _l, m, _s in bus_lines)
    assert w._unknown_since is None, "the net went on as a normal tick"


async def test_sun_watch_off_sends_no_home(_sun_cfg, pinned_sun, bus_lines):
    _sun_cfg.safety.auto_home_when_position_unknown = False
    hub, tel = _sun_rig("clears")
    w, now = _driven(hub)
    await _tick_n(w, now, 3)
    assert tel.home_calls == 0
    assert tel.position_known is False
    assert not any("Automatic Home failed" in m for _l, m, _s in bus_lines)


async def test_sun_watch_failure_says_so_and_does_not_retry(
        _sun_cfg, pinned_sun, bus_lines):
    hub, tel = _sun_rig("unconfirmed")
    w, now = _driven(hub)
    await _tick_n(w, now, 4)
    assert tel.home_calls == 1, tel.home_calls
    assert tel.park_calls == 0 and "park" not in tel.calls
    assert any(m.endswith(" Automatic Home failed.")
               for _l, m, _s in bus_lines), bus_lines
