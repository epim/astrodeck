# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1495: the AM5 stores its CURRENT pose as its park position (``:Sp01#``),
the read-only park readout, the Alpaca ``SetPark`` mapping and the base-class
refusals.

``:Sp01#``, ``:Gh#`` and ``:Gps#`` and their reply codes are ZWO-documented
(protocol v2.1). ``:Gpa#`` is HARDWARE-PENDING (firmware analysis only), so
every test that reads it also proves a bad or silent read-back never turns a
stored park into a failure. No coordinate appears here (site privacy); the
park table below is fictional motor counts.

Named mutants (production edit that turns the named test red; run by hand and
restored from a byte backup):

* M1 "motion sent" -- ``set_park_here`` sends ``hP`` before ``Sp01``:
  ``test_set_park_here_sends_only_reads_tracking_off_and_sp01``.
* M2 "no homed check" -- ``await self._require_homed_for_park()`` removed:
  ``test_refused_when_the_mount_has_never_homed``.
* M3 "N check reinstated" -- ``if "N" not in await self._request("GU", reply="hash"):``
  refusal put back before ``:Sp01#``:
  ``test_a_status_word_without_N_and_without_G_still_proceeds``.
* M4 "tracking left on" -- the ``_tracking_off_verified`` call removed:
  ``test_tracking_is_stopped_before_sp01``.
* M5 "reply 2 is an error" -- ``"2"`` dropped from ``("1", "2")``:
  ``test_reply_2_is_success_and_says_it_was_already_stored``.
* M6 "reply code swallowed" -- ``SET_PARK_REFUSALS`` emptied:
  ``test_every_documented_refusal_code_is_a_plain_refusal``.
* M7 "readback failure fails the call" -- the ``except Exception`` in
  ``_park_readback`` narrowed to ``LinkError``-less ``pass`` removed:
  ``test_a_silent_readback_does_not_undo_the_success``.
* M8 "readback unparsed trusted" -- ``"verified": False`` made ``True``:
  ``test_the_readback_is_always_flagged_unverified``.
* M9 "park info raises" -- ``_ask``'s ``except Exception`` removed:
  ``test_park_info_gives_none_for_a_failed_command_and_never_raises``.
* M10 "park info writes" -- ``park_info`` sends ``Sp01``:
  ``test_park_info_sends_only_reads``.
* M11 "default can_set_park True" -- ``Telescope.can_set_park = True``:
  ``test_a_backend_without_the_capability_refuses_cleanly``.
* M12 "alpaca ignores CanSetPark" -- the ``if not self.can_set_park`` refusal
  removed: ``test_alpaca_refuses_without_cansetpark``.
"""
from __future__ import annotations

import pytest

import astrodeck.devices.backends.zwo_am5 as am5
from astrodeck.devices.alpaca import AlpacaTelescope
from astrodeck.devices.base import DeviceError, SetParkRefused, Telescope

from test_zwo_am5 import FakeLink, FIXED_UTC, _connect_script  # rootdir-relative
from test_zwo_am5_park_noop import _AsyncioOnClock, _Clock  # rootdir-relative

#: Fictional motor counts: one factory record and one custom record.
TABLE = "2:[0,default,0,-1920000][1,custom,1200,-640000]"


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


class _ParkAm5(FakeLink):
    """An unparked, homed, equatorial, still AM5 whose drive can be on.

    ``sp01`` is what ``:Sp01#`` answers. ``gpa`` is what ``:Gpa#`` answers: a
    string, or None for a mount that stays silent (an unscripted read raises
    ``LinkError`` in ``FakeLink``). ``gu`` is the status word while the drive
    is OFF; with the drive on the leading ``n`` is dropped."""

    def __init__(self, *, sp01: str = "1", gh: str = "1",
                 gu: str = "nNGM000000800", gpa: str | None = TABLE,
                 tracking: bool = False, parked: bool = False,
                 gps: str | None = None, td_stops: bool = True):
        self.tracking = tracking
        self._td_stops = td_stops
        self.parked = parked
        self._gu = gu
        self._gps = gps
        script = _connect_script(
            Gps=self._read_gps, GAT=self._read_gat, GU=self._read_gu,
            Td=self._td, Te="1", Gh=gh, Sp01=sp01, GR="09:15:00",
            GD="+20*30:00")
        if gpa is not None:
            script["Gpa"] = gpa
        super().__init__(script)

    def _read_gps(self, _c):
        return self._gps if self._gps is not None else (
            "2" if self.parked else "0")

    def _read_gat(self, _c):
        return "1" if self.tracking else "0"

    def _read_gu(self, _c):
        return self._gu if not self.tracking else self._gu[1:]

    def _td(self, _c):
        if self._td_stops:
            self.tracking = False
        return "1"


async def _mount(**kw):
    fl = _ParkAm5(**kw)
    tel = am5.ZwoAm5Telescope(fl)
    await tel.connect()
    fl.sent.clear()
    return fl, tel


# ----------------------------------------------------------- the happy path


async def test_set_park_here_sends_only_reads_tracking_off_and_sp01(
        fixed_env, clock):
    """NEVER COMMANDS MOTION: no goto, no park, no home, no slew-class command
    is ever sent, and ``:Sp01#`` is sent exactly once."""
    fl, tel = await _mount(tracking=True)

    out = await tel.set_park_here()

    assert fl.sent.count("Sp01") == 1, fl.sent
    motion = {"hP", "hC", "MS", "Q", "Spu", "Mn", "Ms", "Me", "Mw", "Te"}
    assert not (motion & set(fl.sent)), fl.sent
    assert not any(c.startswith(("Sr", "Sd", "Mg", "R")) for c in fl.sent)
    assert out["status"] == "stored"
    assert out["message"] == "Park position stored by the mount."
    assert out["code"] == "1"


async def test_tracking_is_stopped_before_sp01(fixed_env, clock):
    """The document says the mount must be still (reply 9 is "moving"), so a
    running drive is switched off first, and the answer says so."""
    fl, tel = await _mount(tracking=True)

    out = await tel.set_park_here()

    assert "Td" in fl.sent and fl.sent.index("Td") < fl.sent.index("Sp01")
    assert out["tracking_stopped"] is True
    assert fl.tracking is False


async def test_a_still_mount_with_the_drive_off_is_not_sent_tracking_off(
        fixed_env, clock):
    fl, tel = await _mount(tracking=False)
    out = await tel.set_park_here()
    assert "Td" not in fl.sent
    assert out["tracking_stopped"] is False


async def test_the_readback_is_returned_parsed_and_always_flagged_unverified(
        fixed_env, clock):
    fl, tel = await _mount()
    out = await tel.set_park_here()
    rb = out["readback"]
    assert rb["raw"] == TABLE
    assert rb["parsed"] == {"count": 2, "records": [
        {"id": 0, "name": "default", "ra_counts": 0, "dec_counts": -1920000},
        {"id": 1, "name": "custom", "ra_counts": 1200,
         "dec_counts": -640000}]}
    assert rb["verified"] is False
    assert "not documented by ZWO" in rb["note"]


async def test_the_readback_is_always_flagged_unverified(fixed_env, clock):
    """Even a perfectly parsed table is a reverse-engineered command that no
    one has read on a live mount; ``verified`` stays False until that is done."""
    fl, tel = await _mount(gpa="1:[0,default,0,-1920000]")
    out = await tel.set_park_here()
    assert out["readback"]["parsed"]["count"] == 1
    assert out["readback"]["verified"] is False


async def test_reply_2_is_success_and_says_it_was_already_stored(
        fixed_env, clock):
    fl, tel = await _mount(sp01="2")
    out = await tel.set_park_here()
    assert out["status"] == "already_stored"
    assert out["code"] == "2"
    assert "already holds" in out["message"]


# ---------------------------------------------------------------- the read-back


async def test_a_silent_readback_does_not_undo_the_success(fixed_env, clock):
    """``:Gpa#`` is HARDWARE-PENDING: a mount that never answers it must leave
    the stored park a stored park, with the read-back marked unverified."""
    fl, tel = await _mount(gpa=None)
    out = await tel.set_park_here()
    assert out["status"] == "stored"
    assert out["readback"]["raw"] is None
    assert out["readback"]["parsed"] is None
    assert out["readback"]["verified"] is False
    assert "unverified" in out["readback"]["note"]


async def test_an_unparseable_readback_is_returned_raw_and_the_call_succeeds(
        fixed_env, clock):
    fl, tel = await _mount(gpa="what is this")
    out = await tel.set_park_here()
    assert out["status"] == "stored"
    assert out["readback"]["raw"] == "what is this"
    assert out["readback"]["parsed"] is None
    assert out["readback"]["verified"] is False


# --------------------------------------------------------------- refusals


async def test_refused_when_the_mount_has_never_homed(fixed_env, clock):
    fl, tel = await _mount(gh="0")
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert "not been homed" in ei.value.reason
    assert "Sp01" not in fl.sent, fl.sent


async def test_an_unreadable_homed_flag_refuses_and_never_quotes_it(
        fixed_env, clock):
    fl, tel = await _mount(gh="12:34:56")
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert "12:34:56" not in str(ei.value)
    assert "Sp01" not in fl.sent


async def test_refused_while_parked(fixed_env, clock):
    fl, tel = await _mount(parked=True)
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert "parked" in ei.value.reason
    assert "Sp01" not in fl.sent


async def test_a_status_word_without_N_and_without_G_still_proceeds(
        fixed_env, clock):
    """The protocol document's own idle example, ``nGM000000005``, has no ``N``,
    and the meaning of ``G``/``Z`` is unconfirmed, so ``:GU#`` is not consulted:
    a word with neither flag still reaches ``:Sp01#``, and the mount's own
    reply codes (4 not equatorial, 9 moving) stay the authority."""
    for word in ("nGM000000005", "nM000000005", "nZM018100994"):
        fl, tel = await _mount(gu=word)
        out = await tel.set_park_here()
        assert fl.sent.count("Sp01") == 1, (word, fl.sent)
        assert out["status"] == "stored", word


async def test_refused_while_this_driver_is_mid_goto(fixed_env, clock):
    fl, tel = await _mount()
    tel._slewing = True
    with pytest.raises(SetParkRefused):
        await tel.set_park_here()
    assert fl.sent == []


async def test_refused_while_a_guide_pulse_is_outstanding(
        fixed_env, clock, monkeypatch):
    fl, tel = await _mount()
    tel._pulses_outstanding = 1
    monkeypatch.setattr(am5, "PULSE_WAIT_S", 0.0)
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert "guide pulse" in ei.value.reason
    assert "Sp01" not in fl.sent


async def test_refused_when_tracking_will_not_stop(fixed_env, clock):
    # the ack comes back but the drive is still reported running
    fl, tel = await _mount(tracking=True, td_stops=False)
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert "tracking would not stop" in ei.value.reason
    assert "Sp01" not in fl.sent


@pytest.mark.parametrize("code,words", [
    ("3", "park table is full"),
    ("4", "not in equatorial mode"),
    ("5", "not been homed"),
    ("9", "moving"),
])
async def test_every_documented_refusal_code_is_a_plain_refusal(
        fixed_env, clock, code, words):
    fl, tel = await _mount(sp01=code)
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert words in ei.value.reason, ei.value.reason
    assert ei.value.code == code
    assert "Gpa" not in fl.sent, "no read-back after a refusal"


@pytest.mark.parametrize("raw", ["e14", "e3", "7"])
async def test_any_other_reply_is_an_error_quoting_the_raw_reply(
        fixed_env, clock, raw):
    fl, tel = await _mount(sp01=raw)
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert f"'{raw}'" in str(ei.value), str(ei.value)


async def test_a_reply_shaped_like_a_coordinate_is_not_quoted(fixed_env, clock):
    fl, tel = await _mount(sp01="12:34:56")
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert "12:34:56" not in str(ei.value)
    assert "unrecognised" in str(ei.value)


async def test_a_dead_link_during_sp01_says_it_is_not_known_if_it_stored(
        fixed_env, clock):
    fl, tel = await _mount()
    del fl.script["Sp01"]                    # unscripted: raises LinkError
    with pytest.raises(DeviceError) as ei:
        await tel.set_park_here()
    assert not isinstance(ei.value, SetParkRefused)
    assert "NOT known whether" in str(ei.value)
    assert fl.sent.count("Sp01") == 1, "never re-sent after a failure"


# ---------------------------------------------------------------- park info


async def test_park_info_sends_only_reads(fixed_env, clock):
    fl, tel = await _mount()
    await tel.park_info()
    assert sorted(fl.sent) == ["Gh", "Gpa", "Gps"], fl.sent


async def test_park_info_returns_raw_and_parsed(fixed_env, clock):
    fl, tel = await _mount(gps="2")
    info = await tel.park_info()
    assert info["can_set_park"] is True
    assert info["homed_raw"] == "1" and info["homed"] is True
    assert info["park_state_raw"] == "2"
    assert info["park_state"] == 2
    assert info["park_state_words"] == "park complete"
    assert info["park_table_raw"] == TABLE
    assert info["park_table"]["count"] == 2
    assert "not documented by ZWO" in info["park_table_note"]


async def test_park_info_gives_none_for_a_failed_command_and_never_raises(
        fixed_env, clock):
    fl, tel = await _mount(gpa=None)
    del fl.script["Gh"]
    info = await tel.park_info()
    assert info["homed_raw"] is None and info["homed"] is None
    assert info["park_table_raw"] is None and info["park_table"] is None
    assert info["park_state"] == 0          # Gps still answered


async def test_park_info_unhomed_is_false_not_none(fixed_env, clock):
    fl, tel = await _mount(gh="0")
    assert (await tel.park_info())["homed"] is False


async def test_the_park_table_never_reaches_the_night_log(
        fixed_env, clock, bus_lines):
    """Raw ``:Gpa#`` carries the park pose in motor counts: it is returned to
    the caller and never logged by the driver."""
    fl, tel = await _mount()
    await tel.set_park_here()
    await tel.park_info()
    for _lvl, msg, _src in bus_lines:
        assert "1920000" not in msg and "640000" not in msg, msg


# -------------------------------------------------- capability, other backends


def test_the_am5_declares_the_capability():
    assert am5.ZwoAm5Telescope.can_set_park is True


async def test_a_backend_without_the_capability_refuses_cleanly():
    """The base class: False, and both verbs refuse with a plain reason."""
    assert Telescope.can_set_park is False

    class _Plain(Telescope):
        async def connect(self): ...
        async def disconnect(self): ...
        async def get_position(self): return (0.0, 0.0)
        async def slew(self, ra, dec): ...
        async def sync(self, ra, dec): ...
        async def set_tracking(self, on): ...
        async def get_tracking(self): return False
        async def park(self): ...
        async def unpark(self): ...
        async def is_parked(self): return False
        async def move_axis(self, axis, rate): ...
        async def is_slewing(self): return False
        async def stop(self): ...

    t = _Plain("Fictional")
    with pytest.raises(SetParkRefused) as ei:
        await t.set_park_here()
    assert "cannot store a park position" in ei.value.reason
    with pytest.raises(DeviceError):
        await t.park_info()


class _Conn:
    """The Alpaca connection double (``test_tppa_clean_arc._Conn`` pattern)."""

    def __init__(self, **responses):
        self.host, self.port = "10.0.0.9", 11111
        self.calls: list[tuple[str, str, dict]] = []
        self.responses = {"slewing": False, "atpark": False,
                          "cansetpark": True, "tracking": True,
                          "trackingrates": [0], "canpulseguide": False,
                          "canfindhome": False, "canmoveaxis": False}
        self.responses.update(responses)

    async def get(self, dev_type, dev_num, method, **params):
        self.calls.append(("get", method, params))
        return self.responses.get(method)

    async def put(self, dev_type, dev_num, method, **params):
        self.calls.append(("put", method, params))
        return None


async def test_alpaca_probes_cansetpark_at_connect_and_puts_setpark():
    conn = _Conn()
    tel = AlpacaTelescope(conn, 0, "Fictional Alpaca Mount")
    await tel.connect()
    assert tel.can_set_park is True
    out = await tel.set_park_here()
    assert ("put", "setpark", {}) in conn.calls
    assert out["status"] == "stored"
    assert out["readback"]["raw"] is None


async def test_alpaca_refuses_without_cansetpark():
    conn = _Conn(cansetpark=False)
    tel = AlpacaTelescope(conn, 0, "Fictional Alpaca Mount")
    await tel.connect()
    assert tel.can_set_park is False
    with pytest.raises(SetParkRefused):
        await tel.set_park_here()
    assert not any(c[1] == "setpark" for c in conn.calls)


@pytest.mark.parametrize("state,words", [
    ({"slewing": True}, "slewing"), ({"atpark": True}, "parked")])
async def test_alpaca_refuses_while_slewing_or_parked(state, words):
    conn = _Conn(**state)
    tel = AlpacaTelescope(conn, 0, "Fictional Alpaca Mount")
    await tel.connect()
    with pytest.raises(SetParkRefused) as ei:
        await tel.set_park_here()
    assert words in ei.value.reason
    assert not any(c[1] == "setpark" for c in conn.calls)


def test_the_gpa_parser_rejects_anything_but_the_documented_shape():
    assert am5._parse_park_table(None) is None
    assert am5._parse_park_table("") is None
    assert am5._parse_park_table("1:[0,default,x,y]") is None
    assert am5._parse_park_table("garbage") is None
    assert am5._parse_park_table("0:") == {"count": 0, "records": []}
