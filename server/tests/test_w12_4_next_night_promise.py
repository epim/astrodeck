# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Three lines promised "the next night takes it up" whatever the flow's
Automatic resume said (#1196; plan 2 WP 12.4).

With ``resume_across_nights`` an explicit Off nothing starts a later night by
itself, so a target or a mosaic "skipped for tonight; not done, so the next
night takes it up" was a promise nothing kept, and the Tonight note's floor
sentence ("the next night does") the same. WP 3.6 made
`SequenceEngine._next_night_does` say it right for the restart lines; the two
skip lines of the scheduler and the Tonight note's floor-advance sentence now
say it the same way:

* a target skipped for tonight (the "follower" carrier of
  test_wait_for_mosaic_skips_waiting.py), driven through the real scheduler;
* a skipped group (its "group" carrier, `_skip_group_tonight`);
* the Tonight brief's floor-advance sentence, read off ``facts.resumes`` as
  the dawn note reads it.

With resume Off the CONTINUE wording is required and the bare promise is
absent. With resume On, and with it unset (None, every plan saved before),
the words are exactly what they were: the on and unset cases are the same
sentence, pinned whole.

MUTANT "the promise printed with resume Off" (the old literal
"not done, so the next night takes it up" restored in `_skip_group_tonight`):
RED, test_a_skipped_mosaic_says_what_the_next_night_needs[group-off],
observed:
    AssertionError: ['M33: skipped for tonight: the M31 mosaic it waits for is
    set aside tonight; not done, so the next night takes it up']
"""
from __future__ import annotations

import re

import pytest

from _group_harness import group_hub, group_store  # noqa: F401
from astrodeck.flows.compile import compile_plan
from astrodeck.flows.tonight import brief
from test_w14_autoresume_tonight import _example, _set_dusk
from test_wait_for_mosaic_skips_waiting import (DOWN_NAME, UP_NAME, _night,
                                                _plan, _up_unturned)

WHY = "the M31 mosaic it waits for is set aside tonight"
ON_WORDS = f"{DOWN_NAME}: skipped for tonight: {WHY}; not done, so the next night takes it up"
BY_HAND = " only when CONTINUE is pressed by hand"
OFF_WORDS = ON_WORDS + BY_HAND

RESUME = {"off": False, "on": True, "default": None}


@pytest.mark.parametrize("carrier", ("follower", "group"))
@pytest.mark.parametrize("resume", RESUME)
async def test_a_skipped_mosaic_says_what_the_next_night_needs(
        group_hub, monkeypatch, carrier, resume):
    """The one skip line of each carrier (a target in no group, a whole
    group), on the real scheduler. M31 never turns its rotator and is set
    aside, so M33 is skipped for the night: said once, and with resume Off it
    says the next night takes it up only when CONTINUE is pressed by hand. On
    and on a plan that states nothing (the model's default, True) it is the
    sentence it always was."""
    plan = _plan(carrier)
    if RESUME[resume] is not None:
        plan = plan.model_copy(
            update={"resume_across_nights": RESUME[resume]})
    night = await _night(group_hub, monkeypatch, plan, _up_unturned(99))
    assert night.done, night.lines[-4:]
    assert sorted(r["target_id"] for r in night.stored.set_aside) == [
        "p00", "p01", "p10", "p11"], f"premise: {UP_NAME} set aside"
    said = night.said("skipped for tonight")
    assert said == [OFF_WORDS if resume == "off" else ON_WORDS], said


def _floor_sentence(graph) -> str:
    got = [s for s in re.split(r"(?<=[.]) ", brief(graph))
           if "sinks to the" in s]
    assert len(got) == 1, got
    return got[0]


FLOOR_ON = ("If the active target sinks to the 30° floor, it is set aside "
            "for tonight - a restart tonight does not retry it, the next "
            "night does - and the next best takes over.")
FLOOR_OFF = FLOOR_ON.replace("night does -", f"night does{BY_HAND} -")


def test_the_tonight_floor_sentence_says_what_the_next_night_needs():
    """Off: the floor sentence names CONTINUE, as the dawn note does. On, and a
    flow with no opinion (its plan carries no `resume_across_nights`): the
    sentence every saved flow has always read, whole."""
    pool = _example("example-pool")
    assert compile_plan(pool).get("resume_across_nights") is None, (
        "premise: the Example states no opinion")
    assert _floor_sentence(pool) == FLOOR_ON
    assert _floor_sentence(_set_dusk(_example("example-pool"),
                                     autoResume="On")) == FLOOR_ON
    off = _set_dusk(_example("example-pool"), autoResume="Off")
    assert compile_plan(off)["resume_across_nights"] is False
    assert _floor_sentence(off) == FLOOR_OFF
    assert "next night does - " not in _floor_sentence(off)
