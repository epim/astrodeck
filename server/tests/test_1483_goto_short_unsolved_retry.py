# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1483: a goto that stops short and whose field then fails to solve is sent
once more before the target is given up.

On the night of 2026-12-09/10 the guide-star recovery's centring goto stopped
about 1.5 deg short, the one solve of the field where it stopped failed, and
the engine read the missing figure as "the mount did not reach the target"
(`_centring_miss`) and skipped the target for the night. Seventeen minutes
earlier the identical short goto had recovered because that solve worked.

Graded on the REAL `SequenceEngine._recentre_for_hold` (through the
guide-star recovery) with the recording hub of test_853, and on the REAL
`Hub.goto_and_center` for the log clause. Each test names its mutant.
"""
from __future__ import annotations

import pytest

from astrodeck.sequence.engine import (
    CENTRING_NOT_ARRIVED, PositionUnknownStop, SafetyAbort, StopTarget)

from test_853_hold_bound_and_unsolved import (
    MISSING, OK, _engine, _flips_unknown_after, _reading, _recovery)
from test_850_engine_sync_refused import _scripted
from test_engine_safety import (light_plan, sim_hub, temp_store,  # noqa: F401
                                wait_for)
from test_853_hold_bound_and_unsolved import (  # noqa: F401 (autouse fixture)
    _the_window_is_open)

#: A goto that stopped short, whose solve where it stopped failed (the
#: 2026-12-09 shape: ``solve_failed`` and ``goto_not_arrived``, no figure).
SHORT_UNSOLVED = {"centered": False, "error_arcmin": None, "attempts": 1,
                  "solve_failed": True, "goto_not_arrived": True,
                  "goto_reason": "the mount stopped short of the target"}


async def test_a_short_goto_with_a_failed_solve_is_sent_once_more_and_continues(
        bus_lines):
    """The first goto stops short and its solve fails; the second goto
    arrives and centres. The target is NOT skipped: guiding restarts, and
    exactly two gotos were made.

    NAMED MUTANT M1 "no retry" (the ``if attempt == 1 and
    self._goto_short_and_unsolved(res):`` block in `_recentre_for_hold`
    made ``if False:``): RED -
        astrodeck.sequence.engine.StopTarget: re-centring after the guide
        star went missing: the mount did not reach the target
    """
    e, hub, t = _engine()
    _reading(e, saw_stars=True)
    _scripted(hub, [SHORT_UNSOLVED, OK])
    await _recovery(e, t)
    assert len(hub.gotos) == 2, hub.gotos
    assert hub.guider.calls == ["start"], hub.guider.calls
    said = [m for _l, m, _s in bus_lines if "sending the goto once more" in m]
    assert len(said) == 1, said
    assert not any("stopping this target" in m for _l, m, _s in bus_lines)


async def test_a_second_short_goto_with_a_failed_solve_still_stops_the_target(
        bus_lines):
    """BOUNDED: the retry is one extra goto. If the second goto also stops
    short and its field does not solve, the target stops as it always did,
    with the fixed words, after exactly two gotos.

    NAMED MUTANT M2 "unbounded" (the ``attempt == 1 and`` condition dropped
    from the retry test): RED -
        Failed: DID NOT RAISE (the loop ends after attempt 2 and falls into
        the unsolved-twice stop, not the not-arrived stop) /
        assert str(ei.value) == '...: the mount did not reach the target'
    """
    e, hub, t = _engine()
    _reading(e, saw_stars=True)
    _scripted(hub, [SHORT_UNSOLVED, SHORT_UNSOLVED, OK])
    with pytest.raises(StopTarget) as ei:
        await _recovery(e, t)
    assert str(ei.value) == f"{MISSING}: {CENTRING_NOT_ARRIVED}"
    assert len(hub.gotos) == 2, hub.gotos
    assert "start" not in hub.guider.calls, hub.guider.calls


async def test_the_retry_is_not_a_new_recentre_budget(bus_lines):
    """The two gotos are ONE re-centre of the night's budget: the recovery
    charged one, not two. The charge is the caller's, outside
    `_recentre_for_hold`; this pins that the retry did not add a second.
    """
    e, hub, t = _engine()
    _reading(e, saw_stars=True)
    _scripted(hub, [SHORT_UNSOLVED, OK])
    before = dict(e._recovery_recentres)
    await _recovery(e, t)
    spent = {k: v - before.get(k, 0) for k, v in e._recovery_recentres.items()}
    assert sorted(spent.values()) == [1], spent


async def test_no_retry_when_the_position_turned_unknown(bus_lines):
    """GUARD: a position the driver calls unknown after the short goto stops
    the run without a second goto.

    The retry rides `_recentre_for_hold`'s existing per-attempt
    `_position_unknown` check (graded in test_853); this proves it: one
    goto only.
    """
    e, hub, t = _engine()
    _reading(e, saw_stars=True)
    _flips_unknown_after(hub, [SHORT_UNSOLVED, OK], 1)
    with pytest.raises(PositionUnknownStop):
        await _recovery(e, t)
    assert len(hub.gotos) == 1, f"a goto from an unknown position: {hub.gotos}"


async def test_no_retry_when_the_safety_gate_refuses(bus_lines, monkeypatch):
    """GUARD: a safety stop between the short goto and the retry raises
    ``SafetyAbort`` out of the re-centre, and no second goto is made.

    NAMED MUTANT M3 "gate not asked" (the ``await self._safety_gate(...)``
    line inside the retry block deleted): RED, two gotos were made and the
    guider restarted.
    """
    e, hub, t = _engine()
    _reading(e, saw_stars=True)
    _scripted(hub, [SHORT_UNSOLVED, OK])

    async def refuse(*a, **kw):
        raise SafetyAbort("a safety stop")
    monkeypatch.setattr(e, "_safety_gate", refuse)
    with pytest.raises(SafetyAbort):
        await _recovery(e, t)
    assert len(hub.gotos) == 1, hub.gotos
    assert "start" not in hub.guider.calls, hub.guider.calls


@pytest.mark.parametrize("extra", [{"aborted": True},
                                   {"position_unknown": True, "aborted": True},
                                   {"sync_refused": True}],
                         ids=["aborted", "position unknown", "sync refused"])
async def test_control_a_stop_shaped_result_is_not_retried(extra, bus_lines):
    """CONTROL. The predicate is only the short-and-unsolved shape: an
    aborted result (operator or safety halt), an unknown-position refusal
    and a refused sync are never sent for a second goto by this branch.
    """
    e, _hub, _t = _engine()
    assert e._goto_short_and_unsolved(SHORT_UNSOLVED) is True
    assert e._goto_short_and_unsolved(dict(SHORT_UNSOLVED, **extra)) is False
    assert e._goto_short_and_unsolved(dict(OK)) is False
    assert e._goto_short_and_unsolved(None) is False
