# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 20.2: the words a run ends with, and one ending per run.

#1358: free exception text was served to every role (the state's ``detail``,
the ending's log line, the stored ``end_cause``). One function,
`_exception_words`, now words all three: the engine's own exceptions say their
message, a FOREIGN exception says its class and a fixed phrase and none of its
text, and the full text goes to one log line flagged ``site_derived``, which the
night file keeps and a viewer is never served.

#1475: the alert dispatcher pages one ``run_end`` per run whoever publishes the
terminal state, and `_run`'s generic ``except`` arm does not publish "error"
over a night whose report is already final.

#1357: `SessionReporter.attach_existing` (no production caller) is gone.

Named mutants, each killed by the test named:

* "foreign text served" (`_exception_words` leads a foreign message with the
  message): ``test_a_foreign_exception_text_reaches_no_viewer``.
* "full text unflagged" (`_log_foreign_exception` without ``site_derived``):
  ``test_a_foreign_exception_text_reaches_no_viewer``.
* "the generic arm re-ends" (``if self._report_finalized:`` made
  ``if False:``): ``test_a_wind_down_failure_after_the_ending_does_not_re_end_the_night``.
* "run_end paged every time" (the ``_run_end_paged`` check removed):
  ``test_one_run_end_is_paged_per_run_whoever_publishes_it``.
"""
from __future__ import annotations

import asyncio
import json

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.alerting import AlertDispatcher
from astrodeck.api.redact import _redact_log_rows_for
from astrodeck.auth import principal_for_role
from astrodeck.config import AppConfig
from astrodeck.devices.base import DeviceError
from astrodeck.events import Event, EventBus, bus
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.engine import SafetyAbort
from astrodeck.sequence.models import ExposureStep, Target
from astrodeck.sequence.report import SessionReporter

VIEWER = principal_for_role("viewer")
OPERATOR = principal_for_role("operator")

#: Text a library exception could carry: a path no viewer should read.
SECRET = "C:/secret-share/captures/frame-0042.fits"


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    cfg = hub_module.config_store.cfg()
    monkeypatch.setattr(cfg.safety, "solar_avoidance", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


async def _wait_for(predicate, timeout=60.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


def _plan(name: str, count: int = 400) -> SequencePlan:
    t = Target(name="A", ra_hours=5.5881, dec_deg=-5.3911, center=False,
               autofocus_first=False,
               steps=[ExposureStep(filter="L", exposure_s=0.05, count=count)])
    return SequencePlan(name=name, guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False, targets=[t])


async def _end_by_raising(sim_hub, name, exc):
    eng = SequenceEngine(sim_hub)

    async def boom(plan):
        raise exc

    eng._run_scheduled = boom
    eng.start(_plan(name))
    rid = eng.reporter.id
    assert await _wait_for(lambda: not eng.running), "the run never ended"
    return eng, SessionReporter.load(rid)


# ------------------------------------------------------------------- #1358

def test_the_words_of_an_exception_are_the_engines_own_or_a_fixed_phrase():
    from astrodeck.sequence.engine import (_FOREIGN_EXCEPTION_PHRASE,
                                           _exception_words)
    own = DeviceError("camera stopped answering after 3 tries")
    assert _exception_words(own) == "camera stopped answering after 3 tries"
    assert _exception_words(SafetyAbort("unsafe: clouds")) == "unsafe: clouds"
    foreign = KeyError(SECRET)
    words = _exception_words(foreign)
    assert words.startswith("KeyError: ")
    assert words.endswith(_FOREIGN_EXCEPTION_PHRASE)
    assert "secret" not in words
    # An exception with no message says its class, whoever wrote it.
    assert _exception_words(TimeoutError()) == "TimeoutError"
    assert _exception_words(DeviceError("")) == "DeviceError"


async def test_a_foreign_exception_text_reaches_no_viewer(sim_hub):
    """A run that ends on a library exception whose text names a path. The
    state, its cause, the stored report and every log line a viewer is served
    carry no part of it; a holder of ``view.site_derived`` still reads the full
    text from one flagged line, and so does the night file.

    MUTANT "foreign text served": RED, the state's detail is the text.
    MUTANT "full text unflagged": RED, the viewer's rows carry the text."""
    eng, report = await _end_by_raising(sim_hub, "w202foreign",
                                        KeyError(SECRET))
    assert eng.state["state"] == "error"
    served = json.dumps(eng.state, default=str) + json.dumps(
        report.model_dump(), default=str)
    assert "secret-share" not in served, "the text reached the state or report"
    assert eng.state["detail"].startswith("KeyError")
    assert eng.state["end_cause"] == eng.state["detail"]
    assert report.end_cause == eng.state["end_cause"]

    ring = [r for r in bus.log_history
            if "KeyError" in str(r.get("data", {}).get("message", ""))]
    assert ring, "premise: the ending was logged"
    for_viewer = json.dumps(_redact_log_rows_for(ring, VIEWER), default=str)
    assert "secret-share" not in for_viewer, (
        "a viewer was served the foreign exception's text")
    for_operator = json.dumps(_redact_log_rows_for(ring, OPERATOR),
                              default=str)
    assert "secret-share" in for_operator, (
        "the full text was not kept for a holder of view.site_derived")


async def test_control_an_engine_exception_keeps_its_words_everywhere(sim_hub):
    """CONTROL, green before and after: a `DeviceError`'s message is words, and
    reads as it was written on the state, the cause and the log."""
    eng, report = await _end_by_raising(
        sim_hub, "w202own", DeviceError("camera stopped after 3 tries"))
    assert eng.state["detail"] == "camera stopped after 3 tries"
    assert eng.state["end_cause"] == "camera stopped after 3 tries"
    assert report.end_cause == "camera stopped after 3 tries"


# ------------------------------------------------------------------- #1475

def _event(**data) -> Event:
    return Event("sequence", data)


def _pages(dispatcher, events) -> list[str]:
    out = []
    for ev in events:
        alert = dispatcher._alert_for(ev)
        if alert is not None and alert.type == "run_end":
            out.append(alert.message)
    return out


def test_one_run_end_is_paged_per_run_whoever_publishes_it():
    """A terminal state published twice (a publisher that does not carry the
    engine's ``_not_an_ending`` flag) pages once; the next run pages its own.

    MUTANT "run_end paged every time": RED, two pages for the first run."""
    disp = AlertDispatcher(EventBus(persist=False), lambda: AppConfig())
    first = [
        _event(state="running", plan_name="p", _first_running=True,
               session={"id": "s1"}),
        _event(state="complete", plan_name="p", end_reason="complete"),
        _event(state="complete", plan_name="p", end_reason="complete",
               detail="a detail-only publish after the ending"),
    ]
    assert _pages(disp, first) == ["Run ended: complete"]
    second = [
        _event(state="running", plan_name="p", _first_running=True,
               session={"id": "s1"}),
        _event(state="aborted", plan_name="p", end_reason="aborted"),
    ]
    assert _pages(disp, second) == ["Run ended: aborted"], (
        "a new run did not get its own ending")


def test_control_a_dispatcher_that_never_saw_the_run_start_pages_every_ending():
    """CONTROL, green before and after: with no run_start seen the dispatcher
    cannot tell a repeat from a new run, and pages as it always did."""
    disp = AlertDispatcher(EventBus(persist=False), lambda: AppConfig())
    ends = [_event(state="complete", plan_name="p", end_reason="complete"),
            _event(state="error", plan_name="q", end_reason="error")]
    assert len(_pages(disp, ends)) == 2


async def test_a_wind_down_failure_after_the_ending_does_not_re_end_the_night(
        sim_hub, monkeypatch):
    """The night ends complete and its report is final; the wind-down then
    raises a plain error. The generic arm used to publish state "error" over
    it. Now it logs, and the state, the end_reason and the report stand.

    MUTANT "the generic arm re-ends": RED, the state reads error."""
    eng = SequenceEngine(sim_hub)
    states: list[str] = []
    real_publish = engine_mod.bus.publish

    def publish(type, **data):
        if type == "sequence" and data.get("state"):
            states.append(data["state"])
        return real_publish(type, **data)

    async def wind_down(*a, **kw):
        raise RuntimeError("the wind-down failed after the ending")

    monkeypatch.setattr(engine_mod.bus, "publish", publish)
    monkeypatch.setattr(eng, "_wind_down", wind_down)
    eng.start(_plan("w202winddown", count=2))
    rid = eng.reporter.id
    assert await _wait_for(lambda: not eng.running), "the run never ended"

    assert eng.state["state"] == "complete", eng.state
    assert "error" not in states, f"the night was re-ended as error: {states}"
    assert SessionReporter.load(rid).end_reason == "complete"
    said = [r for r in bus.log_history
            if "wind-down failed after the night had ended"
            in str(r.get("data", {}).get("message", ""))]
    assert said, "the failure was not logged"


# ------------------------------------------------------------------- #1357

def test_attach_existing_is_gone():
    assert not hasattr(SessionReporter, "attach_existing")
