# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP-103 (#144, server half): a reset mount does not know where it is.

THE STATE THESE PIN. After a power cycle the AM5 reports its HOME position
(counterweight down, pointing at the pole) wherever the tube physically is. It
has no brake, and the report does not consult its home sensor, so it is the
mount's belief and not a measurement, and everything that reads "where the
mount points" and then computes from it is computing from a guess: a nudge adds
an offset to it, the solar-cone check on a manual jog measures the Sun's
distance from it, and ``:hP#`` (PARK, which this file once took for "home") on
it moves nothing because the mount thinks it is already there (#133's second
finding, reproduced by power-cycling the mount on 2026-09-23). Since #1464
Home is the mount's own ``:hC#``, which does find the sensor.

``Telescope.position_known`` is the capability that says so. ``POST
/api/mount/nudge`` has refused on it since WP-20, but no driver ever set it
False, so the guard was inert. These cases pin the whole chain with the REAL
AM5 driver and the REAL routes: the reopen reads the pole, the driver latches
the flag, ``status.mount`` publishes it, nudge answers 409 ``position_unknown``,
the manual move declines to compute the solar cone from the pole, and only a
sync (or the operator's attestation) clears it. Never a goto: a goto from a
wrong model proves nothing.

The UI half (locking the step controls, picking the ceiling rung, the
TRUST POSITION button) and the ``/api/mount/trust-position`` route that button
needs are separate work packages. ``trust_position()`` exists on the driver so
that route has something to reach.

PRIVACY. The home position IS the pole, so its declination is the site latitude's
hemisphere signature and an altitude read of it IS the latitude (#140). Nothing
here prints, logs or asserts an alt/az; the log-line cases assert that no digit
reaches the log at all. Every coordinate below is made up.

Named mutants, each run from a byte backup inside the worktree and restored
byte-identically (sha256 compared, and the mutant text grepped out of the
restored file); every one turned at least one case red. The first failing
assertion is quoted, with the case that raised it.

* m1_latch_forced_false -- ``zwo_am5.py`` ``_note_reset_signature``:
  ``at_pole = False and abs(abs(dec) - 90.0) <= POLE_SIGNATURE_DEG``. 17 cases
  fail, among them ``test_the_status_frame_publishes_position_known_false_for_a_reset_mount``
  and ``test_nudge_answers_409_position_unknown_for_a_real_reset_am5``. First:
  ``test_a_reopen_that_reads_the_home_pole_latches_position_unknown``,
  ``AssertionError: position_known must read False after a (re)open that read
  the home pole, and it read True``.
* m2_sync_does_not_clear -- ``zwo_am5.py`` ``sync``: the
  ``self._position_untrusted = False`` after a successful sync deleted.
  ``test_a_sync_clears_it``, ``AssertionError: position_known must read True
  after a sync the mount accepted, and it read False`` (and two more).
* m3_goto_clears -- ``zwo_am5.py`` ``slew``: ``self._position_untrusted =
  False`` added where the settle poll returns. ``test_a_goto_does_not_clear_it``,
  ``AssertionError: position_known must read False after a goto that settled,
  and it read True``.
* m4_solar_check_left_in_unknown_branch -- ``app.py`` ``/api/mount/move``:
  ``elif rate != 0.0 and callable(check_solar):`` made ``if``.
  ``test_manual_move_does_not_compute_the_solar_cone_from_an_unknown_position``,
  ``AssertionError: the solar cone was computed from an unknown position (1
  call(s))`` (and ``test_a_sync_puts_the_cone_check_back``).
* m5_latch_assigned_from_reading -- ``zwo_am5.py``: ``self._position_untrusted
  = was_untrusted or at_pole`` made ``= at_pole``.
  ``test_the_latch_outlives_a_reopen_that_reads_somewhere_else``,
  ``AssertionError: position_known must read False after a reopen that read
  somewhere else (a latch, not a reading), and it read True``.
* m6_window_widened -- ``POLE_SIGNATURE_DEG`` 0.05 to 0.5.
  ``test_a_read_just_outside_the_pole_signature_does_not_latch``,
  ``AssertionError: position_known must read True after a read 0.10 deg short
  of the pole, and it read False``.
* m7_window_narrowed -- ``POLE_SIGNATURE_DEG`` 0.05 to 0.005.
  ``test_a_read_just_inside_the_pole_signature_latches``, ``AssertionError:
  position_known must read False after a read 0.04 deg short of the pole, and
  it read True``.
* m8_throttle_removed -- ``app.py`` ``/api/mount/move``: the 60 s test
  ``or now - move_unknown_warned_at[0] >= 60.0`` made ``or True``.
  ``test_the_unknown_position_warning_is_once_a_minute``, ``AssertionError:
  three jogs inside a minute wrote 3 warning lines, not one``.
* m9_status_always_true -- ``hub.py`` status mount block: ``"position_known"``
  published as the constant ``True``.
  ``test_the_status_frame_publishes_position_known_false_for_a_reset_mount``,
  ``AssertionError: status.mount.position_known must be False for a reset
  mount``.
* m10_home_warning_deleted -- ``zwo_am5.py`` ``find_home``: the no-``H``
  warning (``bus.log("warning", ... "did not report its home sensor"``)
  deleted (#1464 reworded it; it was ``if self._position_untrusted:`` made
  ``if False:`` before).
  ``test_home_that_sees_no_home_sensor_says_the_position_stays_unknown``.
* m11_stop_takes_unknown_branch -- ``app.py`` ``/api/mount/move``: ``rate !=
  0.0 and`` dropped from ``position_unknown``.
  ``test_a_stop_is_untouched_by_an_unknown_position``, ``AssertionError: a stop
  answers as it always did``.
* m12_base_default_false -- ``base.py``: ``position_known: bool = True`` made
  ``False``. ``test_a_driver_that_says_nothing_is_taken_to_know_where_it_is``
  (and two more).
* m13_trust_position_does_not_clear -- ``zwo_am5.py`` ``trust_position``: the
  clear deleted. ``test_trust_position_clears_it``, ``AssertionError:
  position_known must read True after the operator's attestation, and it read
  False``.
* m14_refused_sync_clears -- ``zwo_am5.py`` ``sync``: the clear moved ahead of
  the refusal's ``raise``. ``test_a_refused_sync_does_not_clear_it``,
  ``AssertionError: position_known must read False after a sync the mount
  refused, and it read True``.
* m15_handshake_reads_both_axes -- ``zwo_am5.py``: ``dec = lx200.parse_dec(await
  self._get("GD"))`` made ``dec = (await self.get_position())[1]``.
  ``test_the_handshake_asks_the_declination_only``, ``AssertionError: the
  handshake read the RA it has no use for``.
* m16_unreadable_handshake_latches -- ``zwo_am5.py``: the advisory read's
  ``except`` also sets ``_position_untrusted = True``.
  ``test_a_handshake_that_cannot_read_the_position_does_not_latch``,
  ``AssertionError: position_known must read True when the handshake could not
  read the position, and it read False``.
* m17_north_pole_only -- ``zwo_am5.py``: ``abs(abs(dec) - 90.0)`` made
  ``abs(dec - 90.0)``. ``test_the_south_pole_is_the_same_signature``,
  ``AssertionError: position_known must read False after a (re)open that read
  the south pole, and it read True``.
* m18_latch_line_every_reopen -- ``zwo_am5.py``: ``if self._position_untrusted
  and not was_untrusted:`` made ``if self._position_untrusted:``.
  ``test_a_second_reopen_at_the_pole_does_not_say_it_again``, ``AssertionError:
  a second reopen at the pole wrote the latch line again (2 in all)``.
* m19_unknown_move_reply_has_no_key -- ``app.py`` ``/api/mount/move``: the
  unknown-position answer made plain ``{"ok": True}``.
  ``test_manual_move_does_not_compute_the_solar_cone_from_an_unknown_position``,
  ``AssertionError: the answer must say the move ran without the cone check``.

Four more, found by the independent verifier as SURVIVORS of the sweep above
and killed by the cases that now follow them:

* m20_throttle_never_expires -- ``app.py`` ``/api/mount/move``: ``now -
  move_unknown_warned_at[0] >= 60.0`` made ``>= 1e9``. It survived because each
  batch of jogs built its own ``create_app()`` (the limiter's state is in the
  route's closure), so "a minute later" always started from a clean slate. Now
  one app spans the minute; ``test_the_unknown_position_warning_is_once_a_minute``,
  ``AssertionError: a jog a minute later must say it again: 1 line(s) in all``.
* m21_status_default_false -- ``hub.py`` status mount block:
  ``getattr(tel, "position_known", True)`` made ``..., False)``. Survived because
  ``SimTelescope`` inherits the class default, so no double in the suite lacked
  the attribute. ``test_the_status_frame_says_true_for_a_driver_that_has_no_such_flag``
  now uses a double that really has none, ``AssertionError: a driver with no such
  flag must publish position_known True, not False``.
* m22_move_default_false -- ``app.py`` ``/api/mount/move``: the same default
  flipped. ``test_a_driver_with_no_flag_is_taken_to_know_where_it_is_on_a_jog``,
  ``AssertionError: a driver with no flag must answer a jog exactly as it always
  did``.
* m23_deadman_not_armed -- ``app.py`` ``/api/mount/move``: ``hub.note_move(...)``
  made ``pass``. The fixture recorded the arming but nothing asserted it, so a
  jog on an unknown position (the one jog nobody is checking) could have lost
  its deadman unseen. ``test_manual_move_does_not_compute_the_solar_cone_from_an_unknown_position``,
  ``AssertionError: a jog on an unknown position must still arm the deadman``.

Six more for #850 round 4, which reworded both position-unknown lines to the
safety rule: no goto advice while the position is unknown (a goto is aimed
from the position the mount believes), Trust position if the tube really is
at home, otherwise bring it home by eye first, and the no-sync-at-home fact
said as seen with the tube at home. Each run from a byte backup, restored and
sha256-checked:

* m24_round3_latch_line -- the round-3 latch line put back. Four cases fail,
  among them ``test_neither_line_advises_a_goto`` (it says "slewing away").
* m25_round3_home_line -- the round-3 ``find_home`` line put back. Three
  cases fail, among them ``test_both_lines_give_the_safe_action_whole``.
* m26_latch_action_after_explanation -- the reset explanation moved in front
  of the action. ``test_both_lines_give_the_safe_action_whole``.
* m27_latch_fact_unqualified -- "the mount refuses every sync at home" put
  back in the latch line.
  ``test_the_no_sync_at_home_fact_is_qualified_as_seen_with_the_tube_at_home``.
* m28_home_line_advises_a_slew -- "Or slew away first." added to the home
  line. ``test_neither_line_advises_a_goto``.
* m29_home_condition_weakened -- "really" dropped from the home line's
  condition. ``test_both_lines_give_the_safe_action_whole``.

#850 round 5 shortened the front of both lines so the WHOLE safe action (Trust
position if the tube really is at home; if not, hold a pad key to bring it home
by eye, then Trust position) ends inside the cut, pinned both lines exactly,
and widened the goto ban to the UI's ``GOTO_ADVICE`` plus "head to" and
"star". The round-4 review's two survivors, re-run from a byte backup:

* s5_latch_go_to_paraphrase -- the latch line's "After that, a sync from a
  solved frame away from the pole refines the pointing." made "Or use a go-to
  to a star away from the pole and sync there."
  ``test_neither_line_advises_a_goto`` and
  ``test_both_lines_are_pinned_exactly``.
* s5b_home_head_to_star -- the home line's "then Trust position." made "then
  Trust position, or head to a bright star away from the pole and sync from a
  solved frame there." ``test_neither_line_advises_a_goto``,
  ``test_both_lines_are_pinned_exactly`` and
  ``test_both_lines_give_the_safe_action_whole``.
* m30_latch_front_lengthened -- "the mount reports home." put back in front
  of the latch line's action, which pushes its end to char 159.
  ``test_both_lines_give_the_safe_action_whole`` and
  ``test_both_lines_are_pinned_exactly``.

Since #1024 the UI no longer cuts at 137 characters (it keeps 400), so the two
mutants above that only pushed the action's end past char 137 (m26 and m30)
are red on ``test_both_lines_are_pinned_exactly`` alone; the safe-action test
holds the action in one piece in a line that fits ``CLIP_AT``.
"""
from __future__ import annotations

import re
import time as real_time

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
import astrodeck.devices.backends.zwo_am5 as am5
import astrodeck.events as events_mod
from astrodeck.devices.sim import SimTelescope
from _simhub import sim_hub  # noqa: F401  (fixture import)
from _humanizer_mirror import shown_whole
from test_zwo_am5 import (FakeLink, _connect_script, _humanizer_rewrites,  # noqa: F401
                          fixed_env)

#: A made-up mid-latitude declination; not anybody's site and not the pole.
_AWAY = "+40*00:00"
_POLE = "+90*00:00"


def _tel(link: FakeLink) -> am5.ZwoAm5Telescope:
    # A name with no digit in it, so the "no digit reaches the log" assertions
    # below are about coordinates and not about the model number.
    return am5.ZwoAm5Telescope(link, name="Mount")


async def _connect(dec: str, **over) -> tuple[FakeLink, am5.ZwoAm5Telescope]:
    link = FakeLink(_connect_script(GD=dec, **over))
    tel = _tel(link)
    await tel.connect()
    return link, tel


def _record_logs(monkeypatch) -> list[tuple[str, str, str]]:
    lines: list[tuple[str, str, str]] = []

    def record(level, message, source="hub", **_kw):
        lines.append((level, message, source))
    monkeypatch.setattr(events_mod.bus, "log", record)
    return lines


def _accept_and_move(link: FakeLink, ra: str = "10:00:00",
                     dec: str = "+40*00:00") -> None:
    """Script a sync the AM5 TAKES: target acks, ``:CM#`` answers ``N/A`` and
    the reported position then reads the synced coordinates, which is what the
    driver's read-back checks since #850 (the 2026-10-08 bench, away from the
    pole). Made-up coordinates."""
    def cm(_cmd):
        link.script["GR"] = ra
        link.script["GD"] = dec
        return "N/A"
    link.script.update({f"Sr{ra}": "1", f"Sd{dec}": "1", "CM": cm})


def _unknown(tel, why: str) -> None:
    assert tel.position_known is False, (
        f"position_known must read False {why}, and it read True")


def _known(tel, why: str) -> None:
    assert tel.position_known is True, (
        f"position_known must read True {why}, and it read False")


# ===========================================================================
# the capability
# ===========================================================================


def test_a_driver_that_says_nothing_is_taken_to_know_where_it_is():
    """The base default is True, so every backend and every test double that
    predates the flag behaves exactly as it did. Read on an instance: the
    base flag is a property since the rig-level latch (#851 integration
    review), whose default, with nothing marked, is still True."""
    assert SimTelescope("plain").position_known is True, (
        "a driver that never set the flag must read True")


async def test_trust_position_is_a_no_op_on_a_driver_with_nothing_to_trust():
    """A driver with no reason to doubt its frame has nothing to clear, so the
    base method must not raise (the route it backs is offered to every mount)."""
    class _Bare(SimTelescope):
        pass
    tel = _Bare("bare")
    await tel.trust_position()
    _known(tel, "on a driver that never doubted its frame")


# ===========================================================================
# the AM5 latch
# ===========================================================================


async def test_a_reopen_that_reads_the_home_pole_latches_position_unknown(
        fixed_env):
    """THE LATCH (m1). A mount that has just powered up answers GD with its
    home declination, and the driver cannot tell that from a mount really
    pointing there, so it says it does not know."""
    link, tel = await _connect(_POLE)

    _unknown(tel, "after a (re)open that read the home pole")


async def test_a_mount_that_reads_somewhere_else_is_taken_at_its_word(
        fixed_env):
    """No evidence of a reset is no latch: the flag is for a mount with a
    reason to doubt, not a default of doubt."""
    link, tel = await _connect(_AWAY)

    _known(tel, "after a (re)open that read somewhere other than the pole")


async def test_the_south_pole_is_the_same_signature(fixed_env):
    """Home is the celestial pole of the mount's hemisphere. A southern rig
    reads -90, and a latch keyed on +90 alone would never fire there."""
    link, tel = await _connect("-90*00:00")

    _unknown(tel, "after a (re)open that read the south pole")


async def test_a_read_just_inside_the_pole_signature_latches(fixed_env):
    """m7 (the window narrowed to 0.005 deg). 89 deg 57 min 36 s is 0.04 deg
    short of the pole, inside the 0.05 deg window the reset read sits in."""
    link, tel = await _connect("+89*57:36")

    _unknown(tel, "after a read 0.04 deg short of the pole")


async def test_a_read_just_outside_the_pole_signature_does_not_latch(
        fixed_env):
    """m6 (the window widened to 0.5). 89 deg 54 min is 0.10 deg short of the
    pole: a real pointing close to the pole, not the home read."""
    link, tel = await _connect("+89*54:00")

    _known(tel, "after a read 0.10 deg short of the pole")


async def test_the_latch_logs_one_line_that_carries_no_coordinates(
        fixed_env, monkeypatch):
    """The home position IS the pole, and an altitude read of it is the site
    latitude (#140). The line says what the driver concluded and what clears
    it; it names no angle."""
    logs = _record_logs(monkeypatch)

    link, tel = await _connect(_POLE)

    said = [(lvl, m) for (lvl, m, _src) in logs if "position" in m
            and "unknown" in m]
    assert len(said) == 1, f"the latch wrote {len(said)} lines, not one"
    level, message = said[0]
    assert level == "warning"
    assert "sync" in message and "at home" in message, (
        f"the line must say what clears it: {message!r}")
    assert "Trust position" in message and "home by eye" in message, (
        "the line must give the safe way out (#850): Trust position if the "
        "tube really is at home, otherwise bring it home by eye first: "
        f"{message!r}")
    assert not any(ch.isdigit() for ch in message), (
        f"a coordinate reached the log: {message!r}")
    assert not _humanizer_rewrites(message), (
        "the UI would replace this line with its own sentence (#850 F1.6), "
        f"so the operator would never read it: {message!r}")


async def test_a_second_reopen_at_the_pole_does_not_say_it_again(
        fixed_env, monkeypatch):
    """One line per latch, not one per reopen: a mount that keeps dropping its
    link must not bury the night log in the same sentence."""
    logs = _record_logs(monkeypatch)
    link, tel = await _connect(_POLE)
    link.drop()
    await tel.connect()          # the reopen the dawn-park net makes

    said = [m for (_l, m, _s) in logs if "position is unknown" in m]
    assert len(said) == 1, (
        f"a second reopen at the pole wrote the latch line again ({len(said)} in all)")


async def test_the_relink_path_latches_too(fixed_env):
    """A reset is noticed as a dropped link, and the reopen that follows is
    ``_relink``, which shares ``_open_and_handshake`` with ``connect``. A mount
    that was trusted, lost its link and came back at the pole is exactly the
    2026-09-23 power cycle."""
    link, tel = await _connect(_AWAY)
    _known(tel, "before the reset (precondition)")
    link.script["GD"] = _POLE        # the mount restarted while the link was down
    link.drop()

    await tel.get_position()         # any command: the reopen is automatic

    assert link.opens >= 1, "the link was never reopened, so nothing was read"
    _unknown(tel, "after the reopen that followed a reset")


async def test_the_latch_outlives_a_reopen_that_reads_somewhere_else(
        fixed_env):
    """m5. The flag is a LATCH, set by the pole read and cleared only by a sync
    or an attestation. A goto from the wrong model moved the tube somewhere, a
    later reopen reads that somewhere, and nothing about it has been proven."""
    link, tel = await _connect(_POLE)
    link.script["GD"] = _AWAY
    link.drop()

    await tel.connect()

    _unknown(tel, "after a reopen that read somewhere else (a latch, not a reading)")


async def test_a_handshake_that_cannot_read_the_position_does_not_latch(
        fixed_env):
    """No answer is no evidence either way. The connect must still succeed (the
    read is advisory), and a mount nobody could ask is not accused of a reset."""
    script = _connect_script()
    script.pop("GD")                 # unscripted: the double raises on the read
    link = FakeLink(script)
    tel = _tel(link)

    await tel.connect()

    assert tel.connected is True
    _known(tel, "when the handshake could not read the position")


async def test_the_handshake_asks_the_declination_only(fixed_env):
    """The signature is one axis, so one read: a second command in every
    handshake is wire traffic with no use, and a read that also consumed the RA
    would disturb a halt window the reopen has nothing to do with."""
    link, tel = await _connect(_POLE)

    assert link.sent.count("GD") == 1, (
        f"the handshake read GD {link.sent.count('GD')} times, not once")
    assert "GR" not in link.sent, "the handshake read the RA it has no use for"


# --------------------------------------------------------------- what clears it


async def test_a_sync_clears_it(fixed_env):
    """m2. A plate-solved sync is the one measurement of where the tube really
    points, so it is what re-establishes the frame."""
    link, tel = await _connect(_POLE)
    _accept_and_move(link)
    _unknown(tel, "before the sync (precondition)")

    await tel.sync(10.0, 40.0)

    _known(tel, "after a sync the mount accepted")


async def test_a_refused_sync_does_not_clear_it(fixed_env):
    """A sync the mount refused established nothing."""
    link, tel = await _connect(_POLE)
    link.script.update({"Sr10:00:00": "1", "Sd+40*00:00": "1", "CM": "e14"})

    with pytest.raises(Exception):
        await tel.sync(10.0, 40.0)

    _unknown(tel, "after a sync the mount refused")


async def test_e11_at_home_leaves_the_position_unknown(fixed_env):
    """#850, the 2026-10-08 bench: at the home position the AM5 refused every
    sync, all but one with ``e11``, and took nothing, sync-to-self included
    (the one exception answered ``N/A`` and did not move). The driver
    reads that as a refusal (``SyncRefused``), and a sync that was refused
    proves nothing about where the tube points, so the latch stays."""
    from astrodeck.devices.base import SyncRefused
    link, tel = await _connect(_POLE)
    link.script.update({"Sr10:00:00": "1", "Sd+40*00:00": "1", "CM": "e11"})

    with pytest.raises(SyncRefused) as exc:
        await tel.sync(10.0, 40.0)

    assert exc.value.code == "e11"
    _unknown(tel, "after the mount answered e11 at home")


async def test_an_n_a_that_does_not_move_leaves_the_position_unknown(
        fixed_env, monkeypatch):
    """The bench's other home-position answer: ``N/A`` once, and the report
    did not move. The reply is not the proof, so the latch stays."""
    from astrodeck.devices.base import SyncRefused
    monkeypatch.setattr(am5, "SYNC_READBACK_RETRY_S", 0.0)
    link, tel = await _connect(_POLE)
    link.script.update({"Sr10:00:00": "1", "Sd+40*00:00": "1", "CM": "N/A"})

    with pytest.raises(SyncRefused):
        await tel.sync(10.0, 40.0)

    _unknown(tel, "after an N/A the read-back disproved")


async def test_trust_position_clears_it(fixed_env):
    """The operator's attestation that the tube is physically at home."""
    link, tel = await _connect(_POLE)

    await tel.trust_position()

    _known(tel, "after the operator's attestation")


async def test_a_goto_does_not_clear_it(fixed_env, monkeypatch):
    """m3. A goto from a wrong model lands wherever the wrong model sends it,
    and the settle poll then reads the mount's own opinion of the arrival. That
    is the weakest witness on the rig, and it proves nothing."""
    monkeypatch.setattr(am5, "SETTLE_POLL_S", 0.01)
    link, tel = await _connect(_POLE)
    link.script.update({"Sr11:00:00": "1", "Sd+45*00:00": "1", "MS": "0",
                        "GR": "11:00:00", "GD": "+45*00:00"})

    await tel.slew(11.0, 45.0)

    _unknown(tel, "after a goto that settled")


# ===========================================================================
# find_home on a mount that does not know where it is
# ===========================================================================


def _fast_home(monkeypatch) -> None:
    """``find_home`` polls once a second and waits out a quiet interval; the
    constants are the only thing patched, so the test costs milliseconds."""
    monkeypatch.setattr(am5, "PARK_POLL_S", 0.001)
    monkeypatch.setattr(am5, "HOME_NO_FLAG_QUIET_S", 0.005)
    monkeypatch.setattr(am5, "HOME_QUIET_S", 0.003)


#: ``:GU#`` words measured 2026-12-09: before a home, and on the sensor.
_W_NOT_AT_HOME = "nNGM000000800"
_W_AT_HOME = "nNHGM040400880"


async def test_home_that_sees_no_home_sensor_says_the_position_stays_unknown(
        fixed_env, monkeypatch):
    """m10 (#1464). A mount that reports home but never sets ``H`` after
    ``:hC#`` did not home: the driver says so, once, with the last status word
    and the by-eye way out, and the position stays unknown. No coordinate."""
    _fast_home(monkeypatch)
    logs = _record_logs(monkeypatch)
    link, tel = await _connect(_POLE, Gps="0", GU=_W_NOT_AT_HOME)

    await tel.find_home()

    said = [m for (lvl, m, _s) in logs
            if lvl == "warning" and "did not report its home sensor" in m]
    assert len(said) == 1, (
        f"a home with no H wrote {len(said)} warnings, not one: {logs!r}")
    assert not re.search(r"\d\.\d|\d:\d", said[0]), said[0]
    assert not _humanizer_rewrites(said[0]), (
        f"the UI would replace this line with its own sentence: {said[0]!r}")
    assert "Trust position" in said[0] and "home by eye" in said[0], (
        "the line must give the safe way out (#850): bring the tube home by "
        f"eye first, then Trust position: {said[0]!r}")
    _unknown(tel, "after a home that never saw the home sensor")


async def test_home_that_reaches_the_sensor_says_no_warning_and_knows_the_position(
        fixed_env, monkeypatch):
    _fast_home(monkeypatch)
    logs = _record_logs(monkeypatch)
    link, tel = await _connect(_POLE, Gps="0", GU=_W_AT_HOME)
    _unknown(tel, "after a reopen that read the pole")
    logs.clear()            # the latch's own line, written at connect

    await tel.find_home()

    assert [m for (lvl, m, _s) in logs if lvl == "warning"] == [], logs
    _known(tel, "after a home that ended on the home sensor (#1464)")


async def _no_op() -> None:
    return None


# ===========================================================================
# #850 round 4: what the two position-unknown lines tell the operator to do
# ===========================================================================

#: Goto advice, as the UI's ``GOTO_ADVICE`` bans it
#: (w16MountPositionUnknown.test.tsx), plus "head to". A star is checked as a
#: word on its own, so "restart" is not mistaken for one.
_GOTO_WORDS = ("slew", "go to a target", "goto", "go-to",
               "target away from the pole", "head to")


async def _both_position_unknown_lines(monkeypatch, name=None) -> list[str]:
    """The latch line and the find_home warning, from the real driver. With no
    ``name`` the driver keeps its default ("ZWO AM5")."""
    logs = _record_logs(monkeypatch)
    _fast_home(monkeypatch)
    link = FakeLink(_connect_script(GD=_POLE, Gps="0", GU=_W_NOT_AT_HOME))
    tel = (am5.ZwoAm5Telescope(link) if name is None
           else am5.ZwoAm5Telescope(link, name=name))
    await tel.connect()
    await tel.find_home()
    latch = [m for (lvl, m, _s) in logs
             if lvl == "warning" and "position is unknown" in m]
    home = [m for (lvl, m, _s) in logs
            if lvl == "warning" and "did not report its home sensor" in m]
    assert len(latch) == 1 and len(home) == 1, (
        f"expected one latch line and one home line, got {logs!r}")
    return [latch[0], home[0]]


#: The whole safe action, in order (#850 round 5): the condition that guards
#: Trust position, and HOW to bring the tube home when it is not there.
_SAFE_ACTION = ("tube really at home: trust position. if not, hold a pad key "
                "to bring it home by eye, then trust position.")


async def test_both_lines_give_the_safe_action_whole(
        fixed_env, monkeypatch):
    """THE SAFETY RULE (#850 rounds 4 and 5). With the position unknown the
    way out is Trust position if the tube really is at home, and otherwise
    holding a pad key to bring it home by eye, then Trust position. All of it
    has to reach the operator, in one piece, in a line the UI keeps whole
    with the default device name: the condition that guards Trust position
    (or the operator reads "Trust position" without the "if"), the pad key (or
    "bring it home" reads as the Home button), and the second Trust position.

    Since #1464 the latch line gives the whole action; the home warning is
    only ever written after a home that did NOT reach the sensor, so Trust
    position is not offered until the tube is brought home by eye."""
    latch, home = await _both_position_unknown_lines(monkeypatch)
    assert _SAFE_ACTION in shown_whole(latch).lower(), (
        f"the line does not give the safe action: {latch!r}")
    assert ("bring the tube home by eye with a pad key, then trust position."
            in shown_whole(home).lower()), (
        f"the line does not give the by-eye fallback whole: {home!r}")


async def test_neither_line_advises_a_goto(fixed_env, monkeypatch):
    """A goto is aimed from the position the mount believes. With the tube not
    really at home it lands somewhere unknown, which is how a tube meets a
    pier, so neither line may tell the operator to slew or go to a target.
    The list is the UI's ``GOTO_ADVICE`` (w16MountPositionUnknown.test.tsx)
    plus "head to" and "star" (#850 round 5; mutants s5 and s5b)."""
    for name in (None, "Mount"):
        for line in await _both_position_unknown_lines(monkeypatch, name):
            low = line.lower()
            for banned in _GOTO_WORDS:
                assert banned not in low, (
                    f"the line advises a goto ({banned!r}) while the position "
                    f"is unknown: {line!r}")
            assert not re.search(r"\bstars?\b", low), (
                f"the line sends the operator to a star while the position is "
                f"unknown: {line!r}")
            assert not _humanizer_rewrites(line), (
                f"the UI would replace this line with its own sentence: "
                f"{line!r}")


def _latch_line(name: str) -> str:
    return (f"{name}: position is unknown. Press Home to find home. If that "
            "fails, tube really at home: Trust "
            "position. If not, hold a pad key to bring it home by eye, then "
            "Trust position. After that, a sync from a solved frame away from "
            "the pole refines the pointing. A reset makes the mount report "
            "home after (re)connecting, wherever the tube is; with the tube "
            "at home it refused every sync on the bench")


def _home_line(name: str) -> str:
    return (f"{name}: home was sent but the mount did not report its home "
            f"sensor (status word {_W_NOT_AT_HOME!r}); the position stays "
            "unknown. Bring the tube home by eye with a pad key, then Trust "
            "position.")


@pytest.mark.parametrize("name", [None, "Mount"])
async def test_both_lines_are_pinned_exactly(fixed_env, monkeypatch, name):
    """#850 round 5, the way the UI pins its three strings: any rewording of
    either position-unknown line has to come through here, so goto advice
    cannot slip in under words the ban list does not know."""
    latch, home = await _both_position_unknown_lines(monkeypatch, name)
    shown = name or "ZWO AM5"
    assert latch == _latch_line(shown), latch
    assert home == _home_line(shown), home


async def test_the_no_sync_at_home_fact_is_qualified_as_seen_with_the_tube_at_home(
        fixed_env, monkeypatch):
    """The bench refused every sync WITH THE TUBE AT HOME. A mount that merely
    reports home may have its tube anywhere, so the lines say what was seen
    and do not state a rule about the report."""
    latch, home = await _both_position_unknown_lines(monkeypatch, name="Mount")
    for line in (latch,):
        assert "with the tube at home" in line and "refused every sync" in line, (
            f"the no-sync-at-home fact must be said as seen with the tube at "
            f"home: {line!r}")
        assert "refuses every sync" not in line, (
            f"the line states a categorical rule about a mount that reports "
            f"home: {line!r}")
        assert not any(ch.isdigit() for ch in line), (
            f"a coordinate reached the log: {line!r}")
    assert "refuses every sync" not in home and "refused every sync" not in home
    assert not re.search(r"\d\.\d|\d:\d", home), (
        f"a coordinate reached the log: {home!r}")


# ===========================================================================
# the routes, with the real driver behind them
# ===========================================================================


class _Clock:
    """``app.time`` with a monotonic clock the test owns; everything else is the
    real module, so nothing else in the request notices."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def __getattr__(self, name):
        return getattr(real_time, name)


@pytest.fixture
def jog(monkeypatch, fixed_env):
    """The shipped ``/api/mount/move`` with ``hub.require`` answering a real
    AM5 driver, and the two hub touches the route makes recorded."""
    solar: list[tuple[float, float]] = []
    armed: list[tuple[str, float]] = []
    logs = _record_logs(monkeypatch)
    clock = _Clock()
    monkeypatch.setattr(app_module, "time", clock)
    monkeypatch.setattr(app_module.hub, "note_move",
                        lambda axis, rate: armed.append((axis, rate)))
    monkeypatch.setattr(app_module.hub, "_check_solar",
                        lambda ra, dec, **kw: solar.append((ra, dec)))

    class Rig:
        pass
    rig = Rig()
    rig.solar, rig.armed, rig.logs, rig.clock = solar, armed, logs, clock

    async def connect(dec):
        rig.link, rig.tel = await _connect(dec)
        monkeypatch.setattr(app_module.hub, "require", lambda role: rig.tel)
        return rig.tel
    rig.connect = connect
    return rig


def _post_move(rate: float, axis: str = "ra"):
    with TestClient(app_module.create_app()) as c:
        return c.post("/api/mount/move", json={"axis": axis, "rate_deg_s": rate})


def _post_moves(client, rates):
    return [client.post("/api/mount/move",
                        json={"axis": "ra", "rate_deg_s": r}) for r in rates]


async def test_manual_move_does_not_compute_the_solar_cone_from_an_unknown_position(
        jog):
    """m4. The cone check measures the Sun's distance from where the mount says
    it points. On a reset mount that is the pole, so the answer is a precise
    number about nothing, and a refusal built on it (or worse, a pass) is a
    lie the operator would trust. The route says it cannot vouch, and moves."""
    tel = await jog.connect(_POLE)

    r = _post_move(0.3)

    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "position_known": False}, (
        "the answer must say the move ran without the cone check")
    assert jog.solar == [], (
        "the solar cone was computed from an unknown position "
        f"({len(jog.solar)} call(s))")
    assert ("R7" in jog.link.sent) and ("Me" in jog.link.sent), (
        "the jog itself must still go to the mount")
    assert jog.armed == [("ra", 0.3)], (
        "a jog on an unknown position must still arm the deadman, the one "
        f"thing that stops an axis nobody is watching; armed: {jog.armed}")


async def test_manual_move_still_checks_the_cone_when_the_position_is_known(
        jog):
    """The control for the case above: with a known position nothing changes,
    and the answer carries no extra key."""
    tel = await jog.connect(_AWAY)

    r = _post_move(0.3)

    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}, "a known position adds no key to the answer"
    assert len(jog.solar) == 1, (
        f"a known position must be checked against the cone once, "
        f"it was checked {len(jog.solar)} time(s)")


class _OldDriver:
    """A telescope double that predates ``position_known``: it does not have the
    attribute at all, not even by inheriting ``Telescope``'s class default, so it
    is the ``getattr`` default (and nothing else) that answers for it."""

    max_rate_deg_s = None

    def __init__(self) -> None:
        self.moves: list[tuple[str, float]] = []

    async def get_position(self) -> tuple[float, float]:
        return (10.0, 40.0)         # made up; not the pole, not anybody's site

    async def move_axis(self, axis: str, rate: float) -> None:
        self.moves.append((axis, rate))



async def test_a_driver_with_no_flag_is_taken_to_know_where_it_is_on_a_jog(
        jog, monkeypatch):
    """Absent means known (the contract ``Telescope.position_known`` states), so
    the cone is still checked and the answer carries no extra key. Every real
    driver inherits the class default, so only a double like this one reaches
    the ``getattr`` default: a default flipped to False would stop checking the
    cone for any mount that cannot say, and nothing else in the suite would
    notice."""
    old = _OldDriver()
    assert not hasattr(old, "position_known"), "precondition: no such attribute"
    monkeypatch.setattr(app_module.hub, "require", lambda role: old)

    r = _post_move(0.3)

    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}, (
        "a driver with no flag must answer a jog exactly as it always did")
    assert len(jog.solar) == 1, (
        "a driver with no flag must be checked against the cone once, it was "
        f"checked {len(jog.solar)} time(s)")
    assert old.moves == [("ra", 0.3)], "the jog itself must still go to the mount"


async def test_a_sync_puts_the_cone_check_back(jog):
    """The check is gated on the flag, not removed: once a sync has cleared the
    latch the very next jog is checked again."""
    tel = await jog.connect(_POLE)
    _accept_and_move(jog.link)
    _post_move(0.3)
    assert jog.solar == [], "the unknown-position jog computed the cone (precondition)"

    await tel.sync(10.0, 40.0)
    r = _post_move(0.3)

    assert r.json() == {"ok": True}, "after a sync the jog answers as it always did"
    assert len(jog.solar) == 1, (
        f"after a sync the cone is checked again, once; it was checked "
        f"{len(jog.solar)} time(s)")


async def test_a_stop_is_untouched_by_an_unknown_position(jog):
    """m11. A rate-0 stop is always allowed, never logged about, and answers as
    it always has."""
    tel = await jog.connect(_POLE)

    r = _post_move(0.0)

    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True}, "a stop answers as it always did"
    assert jog.solar == []
    assert [m for (_l, m, _s) in jog.logs if "solar-cone" in m] == [], (
        "a rate-0 stop wrote the unknown-position warning")
    assert ("Qe" in jog.link.sent) and ("Qw" in jog.link.sent)


async def test_the_unknown_position_warning_is_once_a_minute(jog):
    """m8. The hold-to-move pad re-asserts its rate about every 600 ms, so a line
    per jog is a hundred identical lines a minute. One a minute says it and
    leaves the log readable; the next minute says it again for the next jog."""
    await jog.connect(_POLE)

    # ONE app for the whole case: the rate limit's state lives in the route's
    # closure, so a fresh ``create_app()`` per batch would hand the later batch a
    # clean slate and the "a minute later" half could not fail (a throttle that
    # never expired passed it).
    with TestClient(app_module.create_app()) as c:
        _post_moves(c, [0.3, 0.3, 0.3])
        first = [m for (_l, m, _s) in jog.logs if "solar-cone" in m]
        assert len(first) == 1, (
            f"three jogs inside a minute wrote {len(first)} warning lines, "
            "not one")

        jog.clock.now += 59.0
        _post_moves(c, [0.3])
        still = [m for (_l, m, _s) in jog.logs if "solar-cone" in m]
        assert len(still) == 1, (
            f"a jog 59 s later wrote the warning again ({len(still)} in all)")

        jog.clock.now += 2.0
        _post_moves(c, [0.3, 0.3])
        again = [m for (_l, m, _s) in jog.logs if "solar-cone" in m]
        assert len(again) == 2, (
            f"a jog a minute later must say it again: {len(again)} line(s) in all")


async def test_the_unknown_position_warning_says_what_to_do_and_names_no_angle(
        jog):
    await jog.connect(_POLE)

    _post_move(0.3)

    lines = [(lvl, m) for (lvl, m, _s) in jog.logs if "solar-cone" in m]
    assert len(lines) == 1, jog.logs
    level, message = lines[0]
    assert level == "warning"
    assert "position is unknown" in message
    assert "watch the tube" in message
    assert not any(ch.isdigit() for ch in message), message


async def test_nudge_answers_409_position_unknown_for_a_real_reset_am5(jog):
    """m1, end to end. The route's guard was correct and inert: nothing set the
    flag. With the real driver latched by the pole read, the same request is
    refused with the code the pad keys on, before any position is read."""
    tel = await jog.connect(_POLE)

    handshake = len(jog.link.sent)
    with TestClient(app_module.create_app()) as c:
        r = c.post("/api/mount/nudge", json={"axis": "ra", "arcmin": 10.0})

    assert r.status_code == 409, (
        f"a nudge from a reset mount answered {r.status_code}, not 409: {r.text[:200]}")
    assert r.json()["detail"]["code"] == "position_unknown"
    assert jog.link.sent[handshake:] == [], (
        "the nudge read a position it cannot trust: "
        f"{jog.link.sent[handshake:]}")


# ===========================================================================
# the status frame
# ===========================================================================


async def test_the_status_frame_publishes_position_known_false_for_a_reset_mount(
        sim_hub, fixed_env):
    """m1 and m9. Both UIs lock the step controls and pick the ceiling rung off
    this key, so it is always present in the mount block, and it follows the
    driver both ways (a sync takes it back)."""
    link, tel = await _connect(_POLE)
    _accept_and_move(link)
    sim_hub.devices["telescope"] = tel

    before = (await sim_hub.poll_status())["mount"]
    assert before["position_known"] is False, (
        "status.mount.position_known must be False for a reset mount")

    await tel.sync(10.0, 40.0)
    after = (await sim_hub.poll_status())["mount"]
    assert after["position_known"] is True, (
        "status.mount.position_known must follow the driver back after a sync")


class _FlagBlind:
    """The sim telescope with ``position_known`` taken away entirely: the
    attribute does not exist on it, by instance or by inheritance, which is what
    a driver written before the flag looks like to the status poll."""

    def __init__(self, inner) -> None:
        self._inner = inner

    def __getattr__(self, name):
        if name == "position_known":
            raise AttributeError(name)
        return getattr(self._inner, name)


async def test_the_status_frame_says_true_for_a_driver_that_has_no_such_flag(
        sim_hub):
    """The key is ALWAYS present: a double that predates the capability reads
    True through the same ``getattr`` the nudge route uses, so a client never
    has to tell 'absent' from 'known'. The double really has no such attribute
    (``SimTelescope`` alone would not do: it inherits the class default, so a
    ``getattr`` default flipped to False could not be seen through it)."""
    tel = _FlagBlind(sim_hub.devices["telescope"])
    assert not hasattr(tel, "position_known"), "precondition: no such attribute"
    sim_hub.devices["telescope"] = tel

    m = (await sim_hub.poll_status())["mount"]

    assert m.get("position_known") is True, (
        "a driver with no such flag must publish position_known True, "
        f"not {m.get('position_known', 'nothing')!r}")

