# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 13.1 (#1313, #1302): a run that ended carries its cause.

The engine stamps ``end_cause`` (words) on the terminal run state and on the
report beside ``end_reason``, and ``window_end`` (a machine word) on the
report of a ``dawn_cutoff``. ``end_reason`` keeps its nine values: a stop time
and a run-length cap still end as ``dawn_cutoff``, and these tests pin that
too. Every end-to-end case drives the REAL engine, as
`test_w9_3_only_dawn_says_dawn.py` does, and reads the PUBLISHED state and the
report loaded from disk.

Clocks: the window cases close the window by editing the engine's frozen
window (`_close_the_window`) and name a stop time as a clock six hours from
now, so none reads "tonight" or the real Sun; each holds at any hour, in UTC
and in US Pacific. The site is made up.

MUTANT "the cause is dropped at the ending" (`_ending_cause` returning
``(None, None)``): RED -
    AssertionError: an operator's stop published no end_cause: None
"""
import asyncio
import json
import re
import time
from pathlib import Path

import pytest

import astrodeck.api.app as app_module
import astrodeck.hub as hub_module
from astrodeck.api.redact import _redact_report_for
from astrodeck.auth import principal_for_role
from astrodeck.devices.base import DeviceError
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine, SequencePlan
from astrodeck.sequence.engine import (_END_CAUSE_MAX, _WINDOW_END_WORDS,
                                       NightQualityStop, SafetyAbort,
                                       SlewRefused)
from astrodeck.sequence.models import ExposureStep, Schedule, Target
from astrodeck.sequence.report import SessionReport, SessionReporter

#: A made-up site, not the observatory's.
LAT, LON = 43.7123, -81.4561
VIEWER = principal_for_role("viewer")


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    cfg = hub_module.config_store.cfg()
    monkeypatch.setattr(cfg.safety, "solar_avoidance", False)
    monkeypatch.setattr(cfg.site, "latitude", LAT)
    monkeypatch.setattr(cfg.site, "longitude", LON)
    monkeypatch.setattr(cfg.site, "is_default", False)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


async def wait_for(predicate, timeout=60.0):
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.05)
    return False


def _target(name, schedule=None, count=400) -> Target:
    extra = {} if schedule is None else {"schedule": schedule}
    return Target(name=name, ra_hours=5.5881, dec_deg=-5.3911, center=False,
                  autofocus_first=False, **extra,
                  steps=[ExposureStep(filter="L", exposure_s=0.05,
                                      count=count)])


def _plan(name, schedule=None, count=400) -> SequencePlan:
    return SequencePlan(name=name, guide=False, dither_every=0,
                        autofocus_every=0, meridian_flip=False,
                        targets=[_target("A", schedule, count)])


def _clock(offset_s: float) -> str:
    """Local HH:MM, ``offset_s`` from now (within the +-12 h the scheduler
    resolves a clock time to, so it holds at any hour and in any zone)."""
    return time.strftime("%H:%M", time.localtime(time.time() + offset_s))


def _close_the_window(eng, target) -> None:
    start, _stop = eng._frozen.get(id(target)) or (time.time() - 100, None)
    eng._frozen[id(target)] = (start, time.time() - 1)


def _report(eng_report_id) -> SessionReport:
    rep = SessionReporter.load(eng_report_id)
    assert rep is not None, "no report on disk after the run ended"
    return rep


async def _end_by_raising(sim_hub, name, exc):
    """A real run whose scheduler raises ``exc``: the engine's own terminal
    arm for that exception runs, with the real wind-down."""
    eng = SequenceEngine(sim_hub)

    async def boom(plan):
        raise exc

    eng._run_scheduled = boom
    eng.start(_plan(name))
    rid = eng.reporter.id
    assert await wait_for(lambda: not eng.running), "the run never ended"
    return eng, _report(rid)


async def _end_by_window(sim_hub, name, schedule):
    eng = SequenceEngine(sim_hub)
    plan = _plan(name, schedule, count=8)
    eng.start(plan)
    rid = eng.reporter.id
    assert await wait_for(lambda: eng._frames_done >= 2)
    _close_the_window(eng, plan.targets[0])
    assert await wait_for(lambda: eng.state.get("state") == "complete")
    return eng, _report(rid)


# ---------------------------------------------------------------- operator stop

async def test_an_operator_stop_carries_its_cause(sim_hub):
    eng = SequenceEngine(sim_hub)
    eng.start(_plan("w131stop"))
    rid = eng.reporter.id
    assert await wait_for(lambda: eng._frames_done >= 2)
    await eng.abort()
    rep = _report(rid)
    st = eng.state
    assert st.get("state") == "aborted" and st.get("end_reason") == "aborted"
    assert st.get("detail") == "sequence aborted", "detail changed meaning"
    assert st.get("end_cause") == "stopped on an operator's request", (
        f"an operator's stop published no end_cause: {st.get('end_cause')!r}")
    assert rep.end_reason == "aborted"
    assert rep.end_cause == "stopped on an operator's request"
    assert rep.window_end is None


async def test_abort_takes_a_cause_and_the_default_is_the_same_for_every_caller(
        sim_hub):
    """`abort()`'s five callers pass none, and a caller that knows better may."""
    eng = SequenceEngine(sim_hub)
    eng.start(_plan("w131named"))
    rid = eng.reporter.id
    assert await wait_for(lambda: eng._frames_done >= 1)
    await eng.abort(cause="the rig was disconnected")
    assert eng.state["end_cause"] == "the rig was disconnected"
    assert _report(rid).end_cause == "the rig was disconnected"


async def test_a_polite_shutdown_carries_its_cause_in_the_report(sim_hub):
    eng = SequenceEngine(sim_hub)
    eng.start(_plan("w131down"))
    rid = eng.reporter.id
    assert await wait_for(lambda: eng._frames_done >= 1)
    eng._task.cancel()
    try:
        await eng._task
    except (asyncio.CancelledError, Exception):
        pass
    rep = _report(rid)
    assert rep.end_reason == "shutdown"
    assert rep.end_cause == "the server was shut down while the run was in progress"


# ---------------------------------------------------------------- safety, error

async def test_a_safety_stop_carries_the_safety_words(sim_hub):
    why = "unsafe for over 20 min (roof stays closed): clouds"
    eng, rep = await _end_by_raising(sim_hub, "w131unsafe",
                                     SafetyAbort(why))
    assert eng.state["end_reason"] == "unsafe"
    assert eng.state["detail"] == why, "detail changed meaning"
    assert eng.state.get("end_cause") == why
    assert rep.end_reason == "unsafe" and rep.end_cause == why


async def test_a_refused_slew_cause_holds_no_site_detail(sim_hub):
    numbers = "altitude 22.4 deg below the floor 30 (az 238.1)"
    exc = SlewRefused("M42 is below the altitude floor",
                      words="is below the altitude floor",
                      site_detail=numbers, kind="floor")
    eng, rep = await _end_by_raising(sim_hub, "w131refused", exc)
    assert eng.state["end_cause"] == "M42 is below the altitude floor"
    whole = json.dumps(eng.state, default=str) + rep.model_dump_json()
    for leak in ("22.4", "238.1", numbers):
        assert leak not in whole, f"site detail {leak!r} reached the cause"


async def test_an_error_carries_its_message(sim_hub):
    eng, rep = await _end_by_raising(
        sim_hub, "w131err",
        DeviceError("camera stopped answering after 3 tries"))
    assert eng.state["state"] == "error" and eng.state["end_reason"] == "error"
    assert eng.state["end_cause"] == "camera stopped answering after 3 tries"
    assert rep.end_cause == "camera stopped answering after 3 tries"


async def test_an_error_with_an_empty_message_carries_its_class_name(
        sim_hub):
    eng, rep = await _end_by_raising(sim_hub, "w131empty",
                                     TimeoutError())
    assert eng.state["detail"] == "", "precondition: the message is empty"
    assert eng.state["end_cause"] == "TimeoutError", (
        "an empty message left the card with nothing to say")
    assert rep.end_cause == "TimeoutError"


async def test_a_library_error_leads_with_its_class_and_is_clipped(
        sim_hub):
    eng, rep = await _end_by_raising(sim_hub, "w131lib",
                                     KeyError("x" * 900))
    assert eng.state["end_cause"].startswith("KeyError: ")
    assert len(eng.state["end_cause"]) == _END_CAUSE_MAX
    assert rep.end_cause == eng.state["end_cause"]


async def test_a_quality_stop_carries_the_streak_words(sim_hub):
    words = "12 consecutive rejects across targets, 9 of them trailed stars"
    eng, rep = await _end_by_raising(
        sim_hub, "w131quality",
        NightQualityStop(words, cloudlike=False))
    assert eng.state["end_reason"] == "quality"
    assert eng.state["detail"] == "stopped early: consecutive quality rejects"
    assert eng.state["end_cause"] == words
    assert rep.end_cause == words


def test_a_cooling_skip_and_an_incomplete_night_say_what_ended_them():
    """The two endings that are awkward to reach in a short sim run, asked of
    the helper both of their arms call."""
    eng = SequenceEngine.__new__(SequenceEngine)
    eng._window_end = None
    eng._abort_cause = "x"
    assert eng._ending_cause("cooling_skip", words="skipped: camera did not "
                             "reach target temp") == (
        "camera did not reach target temp", None)
    assert eng._ending_cause("cooling_skip", words="skipped: this run has no "
                             "target temperature") == (
        "this run has no target temperature", None)
    assert eng._ending_cause("incomplete") == (
        "targets were set aside with frames remaining", None)
    assert eng._ending_cause("complete") == (None, None)


# --------------------------------------------------------------- window endings

async def test_a_stop_time_end_names_the_stop_time(sim_hub):
    eng, rep = await _end_by_window(
        sim_hub, "w131time",
        Schedule(stop_mode="time", stop_time=_clock(6 * 3600)))
    assert eng.state["end_reason"] == "dawn_cutoff", "the stored reason moved"
    assert rep.end_reason == "dawn_cutoff"
    assert rep.window_end == "time", (
        f"a stop-time report names no boundary: {rep.window_end!r}")
    assert rep.end_cause == "stopped at its stop time"
    assert eng.state["end_cause"] == "stopped at its stop time"
    assert "dawn" not in eng.state["end_cause"]


async def test_a_dawn_end_names_dawn(sim_hub):
    eng, rep = await _end_by_window(sim_hub, "w131dawn",
                                    Schedule(stop_mode="dawn"))
    assert rep.end_reason == "dawn_cutoff" and rep.window_end == "dawn"
    assert rep.end_cause == "stopped at dawn"
    assert eng.state["end_cause"] == "stopped at dawn"


async def test_a_stop_time_already_past_at_selection_names_it(sim_hub):
    """The scheduler's all-closed path, not the frame loop's: the window was
    shut before the first frame."""
    eng = SequenceEngine(sim_hub)
    eng.start(_plan("w131sel", Schedule(stop_mode="time",
                                        stop_time=_clock(-120)), count=8))
    rid = eng.reporter.id
    assert await wait_for(lambda: eng.state.get("state") == "complete")
    rep = _report(rid)
    assert rep.end_reason == "dawn_cutoff" and rep.window_end == "time"
    assert eng.state["end_cause"] == "stopped at its stop time"


async def test_a_run_length_cap_end_names_its_cap(sim_hub):
    eng, rep = await _end_by_window(sim_hub, "w131cap",
                                    Schedule(max_run_min=120))
    assert rep.end_reason == "dawn_cutoff" and rep.window_end == "max_run"
    assert rep.end_cause == "stopped at its run-length cap"


def test_targets_that_set_say_set_and_every_kind_has_words():
    eng = SequenceEngine.__new__(SequenceEngine)
    eng._window_end = None
    assert eng._ending_cause("dawn_cutoff") == (_WINDOW_END_WORDS["set"], "set")
    for kind, words in _WINDOW_END_WORDS.items():
        eng._window_end = (0.0, kind)
        assert eng._ending_cause("dawn_cutoff") == (words, kind)


# ------------------------------------------------------- complete, next run

async def test_a_complete_run_publishes_no_end_cause_key(sim_hub):
    eng = SequenceEngine(sim_hub)
    eng.start(_plan("w131done", count=2))
    rid = eng.reporter.id
    assert await wait_for(lambda: eng.state.get("state") == "complete")
    assert eng.state.get("end_reason") == "complete"
    assert "end_cause" not in eng.state, (
        "a complete run's published keys are pinned by the golden trace")
    rep = _report(rid)
    assert rep.end_cause is None and rep.window_end is None


async def test_the_cause_does_not_ride_into_the_next_run(sim_hub):
    eng, _rep = await _end_by_raising(sim_hub, "w131first",
                                      SafetyAbort("first run's words"))
    assert eng.state["end_cause"] == "first run's words"
    del eng._run_scheduled
    eng.start(_plan("w131second", count=2))
    assert await wait_for(lambda: eng.state.get("state") == "running")
    assert "end_cause" not in eng.state
    assert "end_reason" not in eng.state
    await eng.abort()


# --------------------------------------------------- stored report, list, roles

def test_a_report_written_before_the_fields_reads_as_before(tmp_path,
                                                            monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    reporter = SessionReporter(SequencePlan(name="Old"), report_id="old-night",
                               started_at=1.0)
    reporter.finalize("dawn_cutoff")
    path = next(tmp_path.rglob("old-night.json"))
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert "end_cause" in raw and "window_end" in raw
    del raw["end_cause"], raw["window_end"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    rep = SessionReporter.load("old-night")
    assert rep is not None and rep.end_reason == "dawn_cutoff"
    assert rep.end_cause is None and rep.window_end is None
    row = next(r for r in SessionReporter.list_reports()
               if r["id"] == "old-night")
    assert row["end_cause"] is None and row["window_end"] is None


def test_the_list_row_carries_the_cause_and_the_window_end(tmp_path,
                                                           monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    SessionReporter(SequencePlan(name="Row"), report_id="row-night",
                    started_at=1.0).finalize(
        "dawn_cutoff", end_cause="stopped at its stop time",
        window_end="time")
    row = next(r for r in SessionReporter.list_reports()
               if r["id"] == "row-night")
    assert row["end_reason"] == "dawn_cutoff"
    assert row["end_cause"] == "stopped at its stop time"
    assert row["window_end"] == "time"


def test_a_reattached_report_keeps_its_cause_with_its_reason(tmp_path,
                                                             monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    SessionReporter(SequencePlan(name="Att"), report_id="att-night",
                    started_at=1.0).finalize(
        "dawn_cutoff", end_cause="stopped at dawn", window_end="dawn")
    again = SessionReporter.attach_existing("att-night")
    built = again.build()
    assert (built.end_reason, built.end_cause, built.window_end) == (
        "dawn_cutoff", "stopped at dawn", "dawn")


async def test_a_viewer_reads_the_cause_and_no_site_value(sim_hub):
    """Every role reads the state and the report (`_redact_sequence_for` and
    `_redact_report_for` strip neither field), and neither holds the made-up
    site's latitude or longitude at any ending."""
    cases = [SafetyAbort("unsafe: clouds"), DeviceError("camera stopped"),
             NightQualityStop("4 consecutive rejects across targets")]
    for i, exc in enumerate(cases):
        eng, rep = await _end_by_raising(sim_hub, f"w131role{i}",
                                         exc)
        served = app_module._redact_sequence_for(
            app_module._sequence_envelope(eng), VIEWER)
        assert served.get("end_cause"), "a viewer was served no cause"
        report = _redact_report_for(rep.model_dump(), VIEWER)
        assert report["end_cause"] == rep.end_cause
        whole = json.dumps(served, default=str) + json.dumps(report, default=str)
        for token in (str(LAT), str(LON), "43.71", "81.45"):
            assert token not in whole, f"a site value reached the cause: {token}"


# ------------------------------------------------------------------- mirror

def test_the_report_label_table_names_the_engine_window_end_kinds():
    """`ui/src/lib/reportChart.ts` labels each boundary the engine can stamp as
    ``window_end``: the keys of its ``WINDOW_END_WORDS`` are the keys of the
    engine's ``_WINDOW_END_WORDS``, both ways round (a kind the UI does not
    label would read WINDOW CLOSED; a label for a kind the engine never sends
    is dead). Read from source, as test_types_mirror_groups reads types.ts."""
    src = (Path(__file__).resolve().parents[2] / "ui" / "src" / "lib"
           / "reportChart.ts").read_text(encoding="utf-8")
    body = re.search(r"export const WINDOW_END_WORDS[^{]*\{(.*?)\};", src,
                     re.S)
    assert body, "the UI label table was not found"
    ui_keys = set(re.findall(r"^\s*([a-z_]+):\s*\"", body.group(1), re.M))
    assert ui_keys == set(_WINDOW_END_WORDS), (
        f"UI labels {sorted(ui_keys)} != engine kinds {sorted(_WINDOW_END_WORDS)}")
