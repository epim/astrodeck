# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The start refuses a plan for a down target only when the plan keeps it, and
the pre-flight says what the start will do (#1465).

WHAT HAPPENED. A two-target plan, NGC 7331 first (floor 30, ``on_floor``
"advance") and M37 second, was restarted late in the night with NGC 7331 set
and M37 up. ``POST /api/sequence/preflight`` passed it; ``POST
/api/sequence/start`` refused the whole plan with 409 ``below_horizon`` for
NGC 7331. During a run the engine sets such a target aside and goes on; the
start route did not.

THE RULE NOW (``_horizon_verdict``, one function for the start and the
pre-flight). A target that is below the horizon now and whose own plan says
"advance" (``SequenceEngine._own_floor`` not None: ``on_floor`` "advance" and a
floor) is SET ASIDE, not refused, while some other target can be reached now.
The start refuses only when every sky target is down, in the first set-aside
target's words. A down target that keeps (the default), a down target with no
floor, and a group with every panel down refuse as ever; ``force`` is
unchanged. The pre-flight warns (``below_horizon``, not blocking, because
``force`` waives it at the start).

THE SKY is test_group_start_guard.py's: the real hub horizon check at a made-up
fixture site, targets at declinations near the poles so the answer does not
depend on the hour. Words only in every assertion: no altitude.

MUTANTS (applied to a byte backup of ``api/app.py``, restored, checked):

* ``_advances_past_the_horizon`` always False: the start cases fail.
* the pre-flight's ``deferred`` loop removed: the pre-flight case fails.
* ``_horizon_verdict``'s "nothing can be reached" refusal removed: the
  every-target-down case fails.
"""
from __future__ import annotations

import pytest

from test_flows_continue import LR, rig  # noqa: F401 (fixture)
from test_group_start_guard import (DOWN_DEC, ROUTES, _plan,  # noqa: F401
                                    _premise, _single, _start, _step, _won,
                                    sky)

from astrodeck.sequence.models import Schedule, Target


def _down_first(*, on_floor: str, floor: float = 30.0) -> Target:
    """NGC 7331's part: first in the plan, down at the fixture site all day,
    with its own floor."""
    return Target(name="NGC7331", ra_hours=22.6, dec_deg=DOWN_DEC,
                  schedule=Schedule(min_altitude_deg=floor, on_floor=on_floor),
                  steps=[_step()])


def _two(*, on_floor: str = "advance", floor: float = 30.0):
    return _plan([_down_first(on_floor=on_floor, floor=floor),
                  _single("M37", down=False)], [])


@pytest.mark.parametrize("route", ROUTES)
async def test_a_down_first_target_that_advances_is_set_aside_and_the_plan_starts(
        sky, bus_lines, route):
    """The #1465 plan: the first target is down and says "advance", the second
    is up. The start goes ahead on the second, the response and one log line
    name the target set aside, in words.

    RED before the fix (observed): 409 ``below_horizon`` for NGC7331.
    """
    plan = _two()
    _premise(plan, {"NGC7331"})

    r = await _start(sky, route, plan)

    assert r.status_code == 200, r.text
    assert _won(sky) == 1, "the route answered 200 but nothing started"
    assert r.json()["set_aside"] == ["NGC7331"], r.json()
    lines = [m for lv, m, _s in bus_lines if "NGC7331" in m
             and "go on without" in m]
    assert lines == [("NGC7331 is below the horizon now and the plan says to "
                      "go on without it (on floor: advance); the run starts "
                      "on the first target that is up")], lines


@pytest.mark.parametrize("route", ROUTES)
async def test_every_target_down_refuses_in_the_first_targets_words(
        sky, route):
    """Both targets are down: nothing can be reached, so the start refuses,
    with the first target's own 409.

    RED under mutant "the nothing-can-be-reached refusal removed" (observed):
    200, the plan starts on nothing.
    """
    plan = _plan([_down_first(on_floor="advance"),
                  _single("M37", down=True)], [])
    _premise(plan, {"NGC7331", "M37"})

    r = await _start(sky, route, plan)

    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["code"] == "below_horizon" and detail["target"] == "NGC7331"
    assert _won(sky) == 0


@pytest.mark.parametrize("variant", ["keep", "no floor"])
@pytest.mark.parametrize("route", ROUTES)
async def test_control_a_down_target_the_plan_keeps_still_refuses(
        sky, route, variant):
    """CONTROL (green before and after): "keep" (the default) and "advance"
    with no floor (``_own_floor`` is None: the engine would not set it aside)
    refuse the plan exactly as before, the second target being up."""
    plan = (_two(on_floor="keep") if variant == "keep"
            else _two(on_floor="advance", floor=0.0))
    _premise(plan, {"NGC7331"})

    r = await _start(sky, route, plan)

    assert r.status_code == 409, r.text
    assert r.json()["detail"]["target"] == "NGC7331", r.json()
    assert _won(sky) == 0


async def test_the_preflight_says_what_the_start_will_do(sky):
    """The pre-flight of the #1465 plan: not blocked, one ``below_horizon``
    warning naming the set-aside target, and the start of the same plan
    succeeds. For a plan whose every target is down, a warning that says the
    start refuses unless forced (not blocking: ``force`` waives it); and for a
    kept target, the same.

    RED before the fix (observed): no ``below_horizon`` warning at all.
    """
    plan = _two()
    _premise(plan, {"NGC7331"})
    r = await sky.client.post("/api/sequence/preflight",
                              json=plan.model_dump(mode="json"))
    assert r.status_code == 200, r.text
    body = r.json()
    horizon = [w for w in body["warnings"] if w["kind"] == "below_horizon"]
    assert body["blocked"] is False, body
    assert [(w["target"], w.get("blocking", False)) for w in horizon] == [
        ("NGC7331", False)], body
    assert "go on without it" in horizon[0]["message"], horizon
    assert "alt" not in horizon[0]["message"].replace("without", ""), horizon

    started = await _start(sky, "plan", plan)
    assert started.status_code == 200, started.text


async def test_the_preflight_warns_when_the_start_will_refuse(sky):
    """Every target down, and a down target the plan keeps: the pre-flight
    says the start refuses unless forced, in words, not blocking."""
    for plan, down, says in (
            (_plan([_down_first(on_floor="advance"),
                    _single("M37", down=True)], []), {"NGC7331", "M37"},
             "no target in this plan is up now"),
            (_two(on_floor="keep"), {"NGC7331"}, "its plan keeps it")):
        who = "NGC7331"
        _premise(plan, down)
        r = await sky.client.post("/api/sequence/preflight",
                                  json=plan.model_dump(mode="json"))
        assert r.status_code == 200, r.text
        horizon = [w for w in r.json()["warnings"]
                   if w["kind"] == "below_horizon"]
        assert [w["target"] for w in horizon] == [who], r.json()
        assert says in horizon[0]["message"], horizon
        assert "unless it is forced" in horizon[0]["message"], horizon
        assert not horizon[0].get("blocking"), horizon
