# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A HOP ASKS THE VETOES BEFORE IT SLEWS TO THE FOCUS PANEL (#1362).

A mosaic hop to a star-poor panel runs its due sweep on the richest panel: the
mount slews there, sweeps, and centres back. Only the no-light veto was asked
before that slew; the trailing-field veto stood inside `_autofocus_sweep`,
after the mount had already gone. And once a veto had declined the sweep, the
hop still centred "back" from a panel the mount never left, and logged "the
focus sweep ran on <panel>".

THE FIX, pinned here. One question, `SequenceEngine._sweep_veto`, answers
"would a sweep started now be declined". `_autofocus_sweep` asks it,
`_autofocus_for_hop` asks it before the slew, and `_setup_target` asks it to
tell whether the mount travelled. A vetoed hop makes the one goto of its own
centring and no other.

THE RIG is test_w5_mosaic_focus.py's `_GroupRig`: a mosaic on the hop rule,
the real sim hub, a virtual clock on the engine, and the centring and the
sweep's measurement stubbed. `rig.gotos` lists the panels the mount was sent
to, in order. No clock, site or Sun is read, and nothing sleeps.
"""
from __future__ import annotations

from _simhub import sim_hub  # noqa: F401 (fixture import)
from test_w5_mosaic_focus import _GroupRig, _panel, RICH, MID, POOR
# An autouse fixture: it must be in this module's namespace to apply.
from test_w9_1c_no_sweep_after_no_light import (  # noqa: F401
    _fail_with, _clean_verdict_memory)

from astrodeck.sequence.models import ExposureStep, Target
from astrodeck.solve import light

TRAILING = (9.0, 5.0, 5.0, True)


def _three_panels(sim_hub, monkeypatch):
    """Panels a, b, c; the hop to c owes a sweep, c is star-poor and b is the
    richest, so a sweep that runs belongs on b."""
    a, b, c = _panel("1-1", 1), _panel("1-2", 2), _panel("1-3", 3)
    rig = _GroupRig(sim_hub, monkeypatch, [a, b, c])
    rig.saw(a, MID), rig.saw(b, RICH), rig.saw(c, POOR)
    return rig, a, b, c


def _stand_trailing(rig, monkeypatch):
    monkeypatch.setattr(rig.engine, "_field_trailing_now",
                        lambda **kw: TRAILING)


async def test_a_trailing_field_hop_to_another_panel_makes_no_trip(
        sim_hub, monkeypatch):
    """Goto list before the change: [c, b, c] (the setup's centring, the
    slew to the focus panel, the centre back). After: [c].

    MUTATION "trailing question dropped from the helper" (`if False and
    self._sweep_needs_tracking(...)` in `_sweep_veto`): the hop travels, the
    goto list is [c, b, c]."""
    rig, a, b, c = _three_panels(sim_hub, monkeypatch)
    _stand_trailing(rig, monkeypatch)
    await rig.hop(c)
    assert rig.gotos == [c.name], (
        f"a hop whose sweep the trailing-field veto declines made a trip: "
        f"{rig.gotos}")
    assert rig.swept_at == []
    assert not rig.said("the focus sweep falls due")
    assert not rig.said("the focus sweep ran on")
    assert rig.said("skipped: guide RMS")
    assert rig.engine._focus_group_key(c) not in (
        rig.engine._focus_groups_acquired), (
        "the vetoed hop's first acquisition was not given back")


async def test_a_no_light_hop_to_another_panel_makes_no_trip(
        sim_hub, monkeypatch):
    """Goto list before the change: [c, c] (the setup's centring and a
    re-centre from a panel the mount never left). After: [c]."""
    rig, a, b, c = _three_panels(sim_hub, monkeypatch)
    await _fail_with(monkeypatch, light.NO_LIGHT, sim_hub)
    await rig.hop(c)
    assert rig.gotos == [c.name], (
        f"a hop whose sweep the no-light veto declines went somewhere it "
        f"need not have: {rig.gotos}")
    assert rig.swept_at == []
    assert not rig.said("the focus sweep falls due")
    assert not rig.said("the focus sweep ran on")
    assert rig.said("light check has just said")
    assert rig.engine._focus_group_key(c) not in (
        rig.engine._focus_groups_acquired)


async def test_the_veto_helper_asks_both_in_one_place(sim_hub, monkeypatch):
    """`_sweep_veto` answers ("no_light", words), ("trailing", tuple) or None,
    and the trailing question is not asked of a calibration target or a Dark
    step (the exemption `_autofocus_sweep` always made); no-light still is.

    MUTATION "everything needs tracking" (`return True or ...` in
    `_sweep_needs_tracking`): the calibration target and the Dark step read
    "trailing"."""
    rig, a, b, c = _three_panels(sim_hub, monkeypatch)
    eng = rig.engine
    dark = ExposureStep(filter="L", exposure_s=1.0, gain=100, count=1,
                        frame_type="Dark")
    cal = Target(name="cal", ra_hours=0.0, dec_deg=0.0, calibration=True,
                 steps=[dark])

    assert eng._sweep_veto(None, c) is None

    _stand_trailing(rig, monkeypatch)
    assert eng._sweep_veto(None, c) == ("trailing", TRAILING)
    assert eng._sweep_veto(None, cal) is None
    assert eng._sweep_veto(dark, c) is None

    await _fail_with(monkeypatch, light.NO_LIGHT, sim_hub)
    assert eng._sweep_veto(None, c) == ("no_light", light.NO_LIGHT_WORDS), (
        "the no-light verdict is asked first, and before the trailing one")
    assert eng._sweep_veto(None, cal) == ("no_light", light.NO_LIGHT_WORDS)
    assert eng._sweep_veto(dark, c) == ("no_light", light.NO_LIGHT_WORDS)


async def test_a_detour_with_no_veto_is_unchanged(sim_hub, monkeypatch):
    """Control, green before and after: with no veto standing the hop still
    goes to the richest panel, sweeps there and centres back on its own.

    MUTATION "no re-centre for a real detour" (`travels` always false) would
    leave the mount on the focus panel."""
    rig, a, b, c = _three_panels(sim_hub, monkeypatch)
    await rig.hop(c)
    assert rig.gotos == [c.name, b.name, c.name]
    assert rig.swept_at == [b.name]
    assert rig.said("the focus sweep ran on M31 1-2")


async def test_an_in_place_sweep_does_not_say_it_ran_elsewhere(
        sim_hub, monkeypatch):
    """Control, green before and after: the hop panel is the rich one, so the
    sweep runs on it and the re-centre after an unguided sweep is the plain
    one. Passing ``swept_on`` for an in-place sweep would make it say "the
    focus sweep ran on M31 1-3" (the goto count alone is the same).

    MUTATION "the `site is not target` operand dropped" (`travels` is only
    `_sweep_veto(...) is None`): the log says the sweep ran on this panel."""
    a, c = _panel("1-1", 1), _panel("1-3", 3)
    rig = _GroupRig(sim_hub, monkeypatch, [a, c])
    rig.saw(a, RICH + 10), rig.saw(c, RICH)
    await rig.hop(c)
    assert rig.swept_at == [c.name]
    assert rig.gotos == [c.name, c.name]
    assert rig.said("the initial autofocus ran")
    assert not rig.said("the focus sweep ran on")


def _scripted_veto(rig, monkeypatch, answers):
    """Answer `_sweep_veto` from ``answers`` in the order it is asked, then
    "clear" for every later ask. Returns the list of asks (one entry each)."""
    asked: list[int] = []
    queue = list(answers)

    def veto(step, target):
        asked.append(len(asked))
        return queue.pop(0) if queue else None

    monkeypatch.setattr(rig.engine, "_sweep_veto", veto)

    # GUIDED THROUGH THE HOP, which is when the plain re-centre after a sweep
    # returns without a goto (a field held still does not drift): only a
    # re-centre that is told the mount travelled brings it back.
    async def guiding():
        return True

    monkeypatch.setattr(rig.engine, "_guiding_active_now", guiding)
    return asked


async def test_a_veto_that_clears_between_two_reads_cannot_strand_the_mount(
        sim_hub, monkeypatch):
    """#1442. The hop used to ask the veto twice: `_setup_target` for whether
    the mount would travel, `_autofocus_for_hop` for whether to slew. A veto
    that answered "vetoed" and then "clear" left the mount on the focus panel
    with the re-centre not told to bring it back (goto list [c, b]).

    The hop now decides once, by what it did: the first answer is the hop's
    own, the mount does not leave the target panel, and nothing is left on b.

    MUTATION "asked twice" (`travels` back to
    `site is not target and self._sweep_veto(None, site) is None`, and the
    veto read once more in `_setup_target`): the goto list is [c, b]."""
    rig, a, b, c = _three_panels(sim_hub, monkeypatch)
    _scripted_veto(rig, monkeypatch, [("trailing", TRAILING), None])
    await rig.hop(c)
    assert b.name not in rig.gotos, (
        f"a hop whose veto stood when it asked went to the focus panel: "
        f"{rig.gotos}")
    assert rig.gotos[-1] == c.name


async def test_a_veto_that_stands_after_the_slew_still_brings_the_mount_back(
        sim_hub, monkeypatch):
    """#1442, the other order: clear when the hop asks, vetoed when the sweep
    asks (the sweep then does not run). The mount was sent to b, so the
    re-centre is told to bring it back: [c, b, c]. Before the change the
    re-centre was told by a read that came first and said "clear", and the
    hop then found the veto standing and never made the trip, so the list was
    [c, c] and the log named a sweep that did not run."""
    rig, a, b, c = _three_panels(sim_hub, monkeypatch)
    _scripted_veto(rig, monkeypatch, [None, ("trailing", TRAILING)])
    await rig.hop(c)
    assert rig.gotos == [c.name, b.name, c.name], rig.gotos
