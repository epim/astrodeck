# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1464: AM5 Home sends the mount's own go-home (``:hC#``), ends on the
home sensor (``H`` in the ``:GU#`` status word), and is not refused while the
position is unknown.

MEASURED on the real AM5N, 2026-12-09: ``:hC#`` is fire-and-forget and homes
the mount from an arbitrary orientation; the ``:GU#`` word read
``nNGM000000800`` before (no ``H``), moved through ``nGM018100994`` and
others, and ended ``nNHGM040400880`` (``H`` set); 25 s in all. The words below
are those measured ones. NOT MEASURED, so not pinned here: ``H`` after a
power-up with the tube already at home, a home from the worst orientation, and
what ``:hC#`` does with tracking on.

ALL ON FAKE TIME (the clock of ``test_zwo_am5_park_noop``): a 240 s timeout
costs nothing. No assertion puts a tight lower bound on an elapsed time
(Windows timers return early). All coordinates are fictional (site privacy).

Named mutants (byte backups, restored, sha256 compared):

* M1 "home sends park" -- ``find_home`` sends ``hP`` instead of ``hC``:
  ``test_find_home_sends_hC_and_never_hP``.
* M2 "success without H" -- the ``"H" in word`` condition dropped from the
  success test: ``test_no_h_means_no_success_and_the_latch_stays``.
* M3 "home refused again" -- ``_refuse_if_position_unknown(tel)`` back on the
  home route: ``test_home_is_not_refused_while_the_position_is_unknown``.
* M4 "park ungated too" -- ``_refuse_if_position_unknown(tel)`` removed from
  park: ``test_park_and_goto_are_still_refused_while_the_position_is_unknown``.
* M5 "homed without asking the driver" -- the route's ``getattr(t,
  "home_confirmed", None) is not False`` condition dropped:
  ``test_mount_homed_needs_home_confirmed_not_false_even_when_position_known``.
"""
from __future__ import annotations

import re
import time

import pytest
from starlette.testclient import TestClient

import astrodeck.api.app as app_module
import astrodeck.devices.backends.zwo_am5 as am5
from astrodeck.auth import (principal_for_role, reset_active_provider,
                            set_active_provider)
from astrodeck.devices import lx200
from astrodeck.devices.base import DeviceError

from test_api_mount import FakeAuthProvider  # rootdir-relative
from test_zwo_am5 import FakeLink, FIXED_UTC, _connect_script  # rootdir-relative
from test_zwo_am5_park_noop import _AsyncioOnClock, _Clock  # rootdir-relative

#: The status words measured on the real mount, 2026-12-09.
W_BEFORE = "nNGM000000800"       # not at home, not moving
W_MOVING = ["nGM018100994", "nGM010300994", "nGM830000994"]
W_AT_HOME = "nNHGM040400880"     # H set: on the home sensor

#: Fictional positions: where the tube starts, and the mount's home report.
START = (9.25, 20.5)
HOME = (6.0, 80.5)


@pytest.fixture
def fixed_env(monkeypatch):
    monkeypatch.setattr(am5, "_utcnow", lambda: FIXED_UTC)
    monkeypatch.setattr(am5, "_site_latlon",
                        lambda: (40.0, -(100 + 30 / 60 + 30 / 3600)))


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr(am5, "asyncio", _AsyncioOnClock(c))
    return c


class _HomingAm5(FakeLink):
    """An AM5 on the fake clock whose answer to ``:hC#`` is chosen by ``mode``.

    * ``homes``: the word and position go through the measured movement for
      ``move_s``, then rest at HOME with ``H`` set.
    * ``no_h``: ``:hC#`` is taken and nothing happens (a mount that did not
      home): the word never has ``H`` and the position never moves.
    * ``h_before``: ``H`` is set BEFORE ``:hC#`` and gone after, nothing moves:
      an ``H`` read before the command must not count.
    * ``never``: the position keeps walking for ever, so the home never ends.
    """

    def __init__(self, clock: _Clock, mode: str, *, move_s: float = 10.0):
        self.clock = clock
        self.mode = mode
        self.move_s = move_s
        self.hc_at: float | None = None
        script = _connect_script(Gps=self._gps, GAT="0", Td="1", Spu="1",
                                 GU=self._gu, GR=self._gr, GD=self._gd)
        super().__init__(script)

    def _exchange(self, cmd: str, reply: str):
        out = super()._exchange(cmd, reply)
        if cmd == "hC" and self.hc_at is None:
            self.hc_at = self.clock.t
        return out

    def _gps(self, _cmd: str) -> str:
        return "0" if "Spu" in self.sent else "2"

    def _frac(self) -> float:
        if self.hc_at is None or self.mode != "homes":
            return 0.0
        return min(1.0, (self.clock.t - self.hc_at) / self.move_s)

    def _gu(self, _cmd: str) -> str:
        if self.mode == "h_before":
            return W_AT_HOME if self.hc_at is None else W_BEFORE
        if self.mode == "homes" and self.hc_at is not None:
            f = self._frac()
            if f >= 1.0:
                return W_AT_HOME
            return W_MOVING[min(len(W_MOVING) - 1, int(f * len(W_MOVING)))]
        return W_BEFORE

    def _pos(self) -> tuple[float, float]:
        if self.mode == "never" and self.hc_at is not None:
            return START[0] + 0.5 * (self.clock.t - self.hc_at), START[1]
        f = self._frac()
        return (START[0] + (HOME[0] - START[0]) * f,
                START[1] + (HOME[1] - START[1]) * f)

    def _gr(self, _cmd: str) -> str:
        return lx200.format_ra(self._pos()[0] % 24.0)

    def _gd(self, _cmd: str) -> str:
        return lx200.format_dec(self._pos()[1])


async def _unknown_mount(clock: _Clock, mode: str, **kw):
    fl = _HomingAm5(clock, mode, **kw)
    tel = am5.ZwoAm5Telescope(fl)
    await tel.connect()
    # A mount that lost power and reports home: both latches set, as at
    # connect on the rig and as the engine marks them.
    tel._position_untrusted = True
    tel.mark_position_unknown("test: position unknown")
    assert tel.position_known is False
    fl.sent.clear()
    return fl, tel


def _lines(bus_lines, level: str) -> list[str]:
    return [m for (lvl, m, _s) in bus_lines if lvl == level]


# --------------------------------------------------------------------------
# the driver
# --------------------------------------------------------------------------


async def test_find_home_sends_hC_and_never_hP(fixed_env, clock):
    """The command is the mount's own go-home. ``:hP#`` is park and moves a
    mount that lost its position nowhere (#725, #857). Unpark first (a parked
    mount refuses motion), tracking off first, and unparked at the end."""
    fl, tel = await _unknown_mount(clock, "homes")

    await tel.find_home()

    assert fl.sent.count("hC") == 1, fl.sent
    assert "hP" not in fl.sent, fl.sent
    assert fl.sent.index("Spu") < fl.sent.index("hC"), fl.sent
    assert fl.sent.count("Spu") >= 1
    assert await tel.is_parked() is False


async def test_success_on_H_and_rest_clears_both_latches_and_says_so(
        fixed_env, clock, bus_lines):
    fl, tel = await _unknown_mount(clock, "homes")

    await tel.find_home()

    assert tel._position_untrusted is False
    assert tel._position_doubt is None
    assert tel.position_known is True
    info = _lines(bus_lines, "info")
    ok = [m for m in info if "homed on its own home sensor" in m]
    assert len(ok) == 1, bus_lines
    assert re.fullmatch(r"ZWO AM5: homed on its own home sensor \(\d+ s\); "
                        r"the position is known", ok[0]), ok[0]
    seq = [m for m in info if "status words" in m]
    assert len(seq) == 1 and W_BEFORE in seq[0] and W_AT_HOME in seq[0], seq
    assert _lines(bus_lines, "warning") == [], bus_lines
    # the mount is not parked, so no park record is written (#1075)
    assert not any(c in fl.sent for c in ("hP",)), fl.sent


async def test_an_H_read_before_the_command_does_not_count(
        fixed_env, clock, bus_lines):
    """``H`` is set before ``:hC#`` and gone after it, with nothing moving:
    the pre-send read is not evidence, so this is a home that did not home."""
    fl, tel = await _unknown_mount(clock, "h_before")

    await tel.find_home()

    assert tel.position_known is False
    assert [m for m in _lines(bus_lines, "info")
            if "homed on its own home sensor" in m] == []
    assert len(_lines(bus_lines, "warning")) == 1, bus_lines


async def test_no_h_means_no_success_and_the_latch_stays(
        fixed_env, clock, bus_lines):
    """Everything quiet for HOME_NO_FLAG_QUIET_S and no ``H``: the command did
    not home the mount. It returns (no raise), the latch is as it was, and one
    warning says what to do instead, with the last status word and no
    coordinate."""
    fl, tel = await _unknown_mount(clock, "no_h")

    await tel.find_home()                      # must not raise

    assert tel._position_untrusted is True
    assert tel._position_doubt is not None
    assert tel.position_known is False
    assert [m for m in _lines(bus_lines, "info")
            if "homed on its own home sensor" in m] == []
    warn = _lines(bus_lines, "warning")
    assert warn == [
        f"ZWO AM5: home was sent but the mount did not report its home sensor "
        f"(status word {W_BEFORE!r}); the position stays unknown. Bring the "
        f"tube home by eye with a pad key, then Trust position."], warn
    assert "Q" not in fl.sent, "a quiet mount is not told to stop"
    assert await tel.is_parked() is False


async def test_a_home_that_never_ends_is_stopped_and_raises_words_only(
        fixed_env, clock, bus_lines):
    fl, tel = await _unknown_mount(clock, "never")

    with pytest.raises(DeviceError) as ei:
        await tel.find_home()

    assert "Q" in fl.sent[fl.sent.index("hC"):], fl.sent
    msg = str(ei.value)
    assert "180 s" in msg and W_BEFORE in msg, msg
    assert not re.search(r"\d\.\d", msg), f"a coordinate-shaped number: {msg!r}"
    assert not re.search(r"\d+:\d+", msg), msg
    assert tel.position_known is False
    assert tel.home_confirmed is False, "a home that raised is not confirmed"
    assert [m for m in _lines(bus_lines, "info")
            if "homed on its own home sensor" in m] == []


def test_the_drivers_home_bound_expires_before_the_engines():
    """The resume ladder calls ``find_home`` inside ``_bounded(...,
    PARK_TIMEOUT_S)``. The driver's own bound must expire FIRST, so a home
    that never ends is stopped with ``:Q#`` by the driver and not cancelled
    by the engine with no stop. Both imported, so they cannot drift back
    together."""
    from astrodeck.sequence.engine import PARK_TIMEOUT_S
    assert am5.HOME_WAIT_S < PARK_TIMEOUT_S, (am5.HOME_WAIT_S, PARK_TIMEOUT_S)


async def test_home_confirmed_follows_the_outcome_of_the_last_home(
        fixed_env, clock):
    fl, tel = await _unknown_mount(clock, "homes")
    assert tel.home_confirmed is None, "no home yet"
    await tel.find_home()
    assert tel.home_confirmed is True

    fl2, tel2 = await _unknown_mount(clock, "no_h")
    await tel2.find_home()
    assert tel2.home_confirmed is False


async def test_no_h_from_a_known_position_does_not_say_it_is_unknown(
        fixed_env, clock, bus_lines):
    """The position was known before the home and no ``H`` came: the warning
    says what was seen and nothing about the position or Trust position, and
    the latch stays clear. Written on 2026-12-09 for a mount whose ``H`` after
    a power-up at home is not measured."""
    fl = _HomingAm5(clock, "no_h")
    tel = am5.ZwoAm5Telescope(fl)
    await tel.connect()
    assert tel.position_known is True, "premise: START is not at the pole"
    fl.sent.clear()
    bus_lines.clear()

    await tel.find_home()

    assert tel.position_known is True
    assert tel.home_confirmed is False
    assert _lines(bus_lines, "warning") == [
        f"ZWO AM5: home was sent but the mount did not report its home sensor "
        f"(status word {W_BEFORE!r})"], bus_lines
    for line in _lines(bus_lines, "warning"):
        assert "position stays unknown" not in line, line
        assert "Trust position" not in line, line


# --------------------------------------------------------------------------
# the route
# --------------------------------------------------------------------------


@pytest.fixture
def client():
    app = app_module.create_app()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=False)
def operator():
    set_active_provider(FakeAuthProvider(principal_for_role("operator")))
    yield
    reset_active_provider()


class _Tel:
    connected = True
    can_find_home = True

    def __init__(self, **flags):
        self.did: list[str] = []
        for k, v in flags.items():
            setattr(self, k, v)

    async def find_home(self) -> None:
        self.did.append("home")

    async def park(self) -> None:
        self.did.append("park")

    async def slew(self, ra, dec) -> None:
        self.did.append("slew")


def _wait_done(hub, tel, what: str) -> None:
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        task = hub._busy.get("goto")
        if tel.did and (task is None or task.done()):
            return
        time.sleep(0.01)
    raise AssertionError(f"{what} never reached the driver: {tel.did}")


def test_home_is_not_refused_while_the_position_is_unknown(
        client, operator, monkeypatch):
    tel = _Tel(position_known=False)
    monkeypatch.setattr(app_module.hub, "require", lambda role: tel)

    r = client.post("/api/mount/home")

    assert r.status_code == 200, (r.status_code, r.text)
    _wait_done(app_module.hub, tel, "home")
    assert tel.did == ["home"], tel.did


def test_mount_homed_is_written_only_when_the_position_is_known_after(
        client, operator, monkeypatch, bus_lines):
    """The line stays honest (#725): a home that returned without proving the
    position (the AM5 saw no ``H``) writes no "mount homed"; one that cleared
    the latch writes it."""
    hub = app_module.hub

    class _Proves(_Tel):
        async def find_home(self) -> None:
            self.did.append("home")
            self.position_known = True

    for tel, expect in ((_Tel(position_known=False), 0), (_Proves(position_known=False), 1)):
        bus_lines.clear()
        monkeypatch.setattr(hub, "require", lambda role, t=tel: t)
        assert client.post("/api/mount/home").status_code == 200
        _wait_done(hub, tel, "home")
        time.sleep(0.1)
        said = [m for (_l, m, _s) in bus_lines if m == "mount homed"]
        assert len(said) == expect, (expect, bus_lines)


def test_mount_homed_needs_home_confirmed_not_false_even_when_position_known(
        client, operator, monkeypatch, bus_lines):
    """#725's class, the known-position case: a home from a KNOWN position
    that the mount did not confirm (``home_confirmed`` False) writes no
    "mount homed"; confirmed, or a driver with no such attribute, writes it."""
    hub = app_module.hub

    class _Unconfirmed(_Tel):
        home_confirmed = False

    class _Confirmed(_Tel):
        home_confirmed = True

    cases = ((_Unconfirmed(position_known=True), 0),
             (_Confirmed(position_known=True), 1),
             (_Tel(position_known=True), 1))
    for tel, expect in cases:
        bus_lines.clear()
        monkeypatch.setattr(hub, "require", lambda role, t=tel: t)
        assert client.post("/api/mount/home").status_code == 200
        _wait_done(hub, tel, "home")
        time.sleep(0.1)
        said = [m for (_l, m, _s) in bus_lines if m == "mount homed"]
        assert len(said) == expect, (type(tel).__name__, expect, bus_lines)


def test_park_and_goto_are_still_refused_while_the_position_is_unknown(
        client, operator, monkeypatch):
    """Pins that the gate came off Home ONLY."""
    from astrodeck.mount_offset import POSITION_UNKNOWN_CODE
    tel = _Tel(position_known=False)
    monkeypatch.setattr(app_module.hub, "require", lambda role: tel)

    goto = {"ra_hours": 7.25, "dec_deg": 30.0, "center": False, "force": True}
    for path, body in (("/api/mount/park", None), ("/api/mount/goto", goto)):
        r = client.post(path, json=body)
        assert r.status_code == 409, (path, r.status_code, r.text)
        assert r.json()["detail"]["code"] == POSITION_UNKNOWN_CODE, r.text
    time.sleep(0.2)
    assert tel.did == [], tel.did
