# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 (#1446, the part left open): an AM5 refusal says what the mount's
own status word read, and the driver does not send a motion command while a
guide pulse is outstanding.

On 2026-12-07 the mount answered ``e3`` to a goto and ``0`` to an unpark while
the native guider was pulsing, and the log held nothing that explained either.
Two changes:

* every refusal the MOUNT gives (a goto's ``eNN``, ``e14``, a sync's ``eNN``)
  is followed by a log line carrying the ``:GU#`` status word, as a word and
  nothing else (no position is read);
* ``slew``, ``unpark`` and ``find_home`` raise, before a byte is sent, while a
  pulse has entered ``pulse_guide`` and not left it.
"""
from __future__ import annotations

import asyncio
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import astrodeck.devices.backends.zwo_am5 as am5
import astrodeck.events as _events_mod
from astrodeck.devices.base import DeviceError, GotoRefused, SyncRefused

from _deadline import wait_until
from test_zwo_am5 import FakeLink, FIXED_UTC, _connect_script  # noqa: E402


@pytest.fixture
def fixed_env(monkeypatch):
    monkeypatch.setattr(am5, "_utcnow", lambda: FIXED_UTC)
    monkeypatch.setattr(am5, "_site_latlon",
                        lambda: (40.0, -(100 + 30 / 60 + 30 / 3600)))


def _lines(monkeypatch) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    monkeypatch.setattr(_events_mod.bus, "log",
                        lambda level, message, source="hub", **_kw:
                        out.append((level, message)))
    return out


async def _tel(script, cls=FakeLink):
    fl = cls(script)
    tel = am5.ZwoAm5Telescope(fl)
    await tel.connect()
    fl.sent.clear()
    return fl, tel


def _status_lines(lines) -> list[str]:
    return [m for _lvl, m in lines if "status word at the" in m]


# ------------------------------------------------------------ the status word


async def test_a_goto_refusal_logs_the_status_word(fixed_env, monkeypatch):
    lines = _lines(monkeypatch)
    s = _connect_script(GU="nNHGM040400880")
    s["Sr11:00:00"] = "1"
    s["Sd+45*00:00"] = "1"
    s["MS"] = "e3"
    fl, tel = await _tel(s)
    with pytest.raises(GotoRefused) as exc:
        await tel.slew(11.0, 45.0)
    assert exc.value.code == "e3"
    said = _status_lines(lines)
    assert len(said) == 1, said
    assert "nNHGM040400880" in said[0]
    assert "goto" in said[0] and "e3" in said[0]
    assert "GU" in fl.sent, "the status word was never asked for"


async def test_an_e14_goto_refusal_logs_the_status_word(fixed_env,
                                                       monkeypatch):
    lines = _lines(monkeypatch)
    s = _connect_script(GU="nGM000000005")
    s["Sr11:00:00"] = "1"
    s["Sd+45*00:00"] = "1"
    s["MS"] = "e14"
    fl, tel = await _tel(s)
    with pytest.raises(GotoRefused):
        await tel.slew(11.0, 45.0)
    said = _status_lines(lines)
    assert len(said) == 1 and "nGM000000005" in said[0], said


async def test_a_sync_refusal_logs_the_status_word(fixed_env, monkeypatch):
    lines = _lines(monkeypatch)
    s = _connect_script(GU="nGMxyz")
    s["Sr10:00:00"] = "1"
    s["Sd+40*00:00"] = "1"
    s["CM"] = "e12"
    fl, tel = await _tel(s)
    with pytest.raises(SyncRefused):
        await tel.sync(10.0, 40.0)
    said = _status_lines(lines)
    assert len(said) == 1, said
    assert "sync" in said[0] and "nGMxyz" in said[0] and "e12" in said[0]


@pytest.mark.parametrize("raw", [None, "n\x00G", "x" * 60, "", "a b"])
async def test_a_status_word_that_cannot_be_quoted_is_called_unreadable(
        fixed_env, monkeypatch, raw):
    """A silent mount, an empty reply and bytes are never quoted (#863)."""
    lines = _lines(monkeypatch)
    s = _connect_script()
    s["Sr11:00:00"] = "1"
    s["Sd+45*00:00"] = "1"
    s["MS"] = "e3"
    fl, tel = await _tel(s)
    if raw is None:
        del fl.script["GU"]            # unscripted: the mount does not answer
    else:
        fl.script["GU"] = raw
    with pytest.raises(GotoRefused):
        await tel.slew(11.0, 45.0)
    said = _status_lines(lines)
    assert len(said) == 1 and said[0].endswith(": unreadable"), said
    if raw:
        assert raw not in said[0]


async def test_an_accepted_goto_asks_for_no_status_word(fixed_env,
                                                       monkeypatch):
    """The word is asked for on a refusal only: an accepted goto adds no
    command to the wire."""
    monkeypatch.setattr(am5, "SETTLE_POLL_S", 0.001)
    s = _connect_script()
    s["Sr11:00:00"] = "1"
    s["Sd+45*00:00"] = "1"
    s["MS"] = "0"
    s["GR"] = "11:00:00"
    s["GD"] = "+45*00:00"
    fl, tel = await _tel(s)
    await tel.slew(11.0, 45.0)
    assert "GU" not in fl.sent


# ------------------------------------------------- no motion beside a pulse


class _PulseBlockedLink(FakeLink):
    """A link whose thread-side pulse START waits for the test to release it,
    so a real ``pulse_guide`` stays outstanding for as long as the test wants."""

    def __init__(self, script=None):
        super().__init__(script)
        self.release = threading.Event()
        self.in_pulse = threading.Event()

    def request_sync(self, cmd, *, reply="hash", timeout=1.5):
        if cmd == am5._PULSE_MOVE["n"]:
            self.in_pulse.set()
            self.release.wait(5.0)
        return super().request_sync(cmd, reply=reply, timeout=timeout)


async def _with_a_pulse_outstanding(fixed_env_script):
    fl, tel = await _tel(fixed_env_script, _PulseBlockedLink)
    pulse = asyncio.create_task(tel.pulse_guide("n", 50))
    assert await wait_until(lambda: fl.in_pulse.is_set(), timeout_s=3.0)
    return fl, tel, pulse


async def _finish(fl, pulse):
    fl.release.set()
    await pulse


async def test_a_goto_is_refused_when_a_pulse_outlasts_the_wait(fixed_env, monkeypatch):
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 0.05)
    s = _connect_script()
    s["Sr11:00:00"] = "1"
    s["Sd+45*00:00"] = "1"
    s["MS"] = "e6"
    fl, tel, pulse = await _with_a_pulse_outstanding(s)
    try:
        sent_before = list(fl.sent)
        with pytest.raises(GotoRefused) as exc:
            await tel.slew(11.0, 45.0)
        assert exc.value.reason == am5.GOTO_PULSE_REASON
        assert "pulse" in str(exc.value)
        assert fl.sent == sent_before, "a byte of the goto went out"
    finally:
        await _finish(fl, pulse)
    # not sticky: the pulse has ended, and the mount's own answer comes back
    with pytest.raises(GotoRefused) as after:
        await tel.slew(11.0, 45.0)
    assert after.value.code == "e6"


async def test_unpark_is_refused_when_a_pulse_outlasts_the_wait(fixed_env, monkeypatch):
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 0.05)
    s = _connect_script()          # Gps "2": parked, so unpark would send Spu
    s["Spu"] = "1"
    fl, tel, pulse = await _with_a_pulse_outstanding(s)
    try:
        sent_before = list(fl.sent)
        with pytest.raises(DeviceError) as exc:
            await tel.unpark()
        assert "pulse" in str(exc.value) and "unpark" in str(exc.value)
        assert fl.sent == sent_before
        assert "Spu" not in fl.sent
    finally:
        await _finish(fl, pulse)


async def test_home_is_refused_when_a_pulse_outlasts_the_wait(fixed_env, monkeypatch):
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 0.05)
    s = _connect_script()
    s["Spu"] = "1"
    fl, tel, pulse = await _with_a_pulse_outstanding(s)
    try:
        sent_before = list(fl.sent)
        with pytest.raises(DeviceError) as exc:
            await tel.find_home()
        assert "pulse" in str(exc.value) and "home" in str(exc.value)
        assert fl.sent == sent_before
        assert "hC" not in fl.sent
        assert tel.home_confirmed is not True
    finally:
        await _finish(fl, pulse)


def _release_soon(fl, after_s: float = 0.05) -> None:
    """End the blocked pulse ``after_s`` from now, from inside the wait."""
    asyncio.get_running_loop().call_later(after_s, fl.release.set)


async def test_a_goto_goes_through_when_the_pulse_ends_inside_the_wait(
        fixed_env, monkeypatch):
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 3.0)
    s = _connect_script()
    s["Sr11:00:00"] = "1"
    s["Sd+45*00:00"] = "1"
    s["MS"] = "e6"
    fl, tel, pulse = await _with_a_pulse_outstanding(s)
    _release_soon(fl)
    with pytest.raises(GotoRefused) as exc:
        await tel.slew(11.0, 45.0)
    assert exc.value.code == "e6", "the goto was refused by the driver"
    assert "MS" in fl.sent, "the goto never reached the mount"
    await pulse


async def test_unpark_goes_through_when_the_pulse_ends_inside_the_wait(
        fixed_env, monkeypatch):
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 3.0)
    s = _connect_script()
    s["Spu"] = "1"
    fl, tel, pulse = await _with_a_pulse_outstanding(s)
    _release_soon(fl)
    await tel.unpark()
    assert "Spu" in fl.sent
    await pulse


async def test_the_wait_is_bounded_by_pulse_wait_s(fixed_env, monkeypatch):
    """A pulse that never ends is refused after the bound, not waited on for
    ever: the refusal comes back within a small multiple of the bound."""
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 0.2)
    s = _connect_script()
    s["Spu"] = "1"
    fl, tel, pulse = await _with_a_pulse_outstanding(s)
    loop = asyncio.get_running_loop()
    began = loop.time()
    try:
        with pytest.raises(DeviceError):
            await tel.unpark()
        assert loop.time() - began >= 0.2
    finally:
        await _finish(fl, pulse)


async def test_the_count_returns_to_zero_after_every_kind_of_pulse_end(
        fixed_env):
    """Normal end, a refused start and a cancel all leave nothing
    outstanding, or the driver would refuse a goto for ever."""
    s = _connect_script()
    s["Gps"] = "0"
    fl, tel = await _tel(s)
    await tel.pulse_guide("n", 1)
    assert tel._pulses_outstanding == 0

    with pytest.raises(DeviceError):
        await tel.pulse_guide("x", 1)       # a bad direction never counts
    assert tel._pulses_outstanding == 0

    fl2, tel2, pulse = await _with_a_pulse_outstanding(_connect_script(Gps="0"))
    assert tel2._pulses_outstanding == 1
    pulse.cancel()
    fl2.release.set()
    with pytest.raises(asyncio.CancelledError):
        await pulse
    assert tel2._pulses_outstanding == 0
