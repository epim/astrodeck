# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""``scripts/restart_gate.py`` retries a timed-out read, and refuses when it
never gets an answer (#1297, part 3).

During the 27.9 s stall of 2026-11-10 the gate asked ``/api/status`` with a
20 s timeout and died with a traceback (exit 1). Nothing had been stopped, so
the failure was safe, but a slow server should not fail the deploy. The gate
now retries a timed-out read, with a pause between tries, until its own
deadline. What it must never do is read "no answer" as "nothing is exposing":
past the deadline with no answer it REFUSES, exit 3, exactly as it refuses when
the status says an exposure is in flight.

The clock and the fetch are fakes; ``sleep`` advances the fake clock, so
no case waits in real time.

A refused or reset connection (the server is down or restarting) is not a slow
server and is not retried: it refuses at once with one line naming the path and
the error's class (never its text, which can carry a host), exit 3. Any other
error still raises.

Mutants (each shown RED from a byte backup of ``scripts/restart_gate.py``):

* at the deadline a timed-out read returns an empty answer instead of refusing,
  which reads as "nothing in flight" and permits the restart;
* a connection failure returns 0 (GO).
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

GATE_PATH = Path(__file__).resolve().parents[2] / "scripts" / "restart_gate.py"


@pytest.fixture
def gate():
    spec = importlib.util.spec_from_file_location("restart_gate_under_test",
                                                  GATE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _World:
    """A fake clock, and a fake server whose answers are scripted per path.

    ``script[path]`` is a list consumed in order; the last item repeats. An
    item that is an exception is raised, anything else is the JSON answer."""

    def __init__(self, script: dict[str, list]) -> None:
        self.now = 1000.0
        self.script = script
        self.asked: list[str] = []
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def fetch(self, path: str):
        self.asked.append(path)
        items = self.script[path]
        item = items.pop(0) if len(items) > 1 else items[0]
        if isinstance(item, BaseException):
            raise item
        return item

    def run(self, gate) -> int:
        return gate.main(fetch=self.fetch, clock=self.clock, sleep=self.sleep)


IDLE = {
    "/api/sequence/state": [{"state": "idle"}],
    "/api/sessions": [[]],
    "/api/polar/state": [{"state": "idle"}],
}
QUIET_STATUS = {"mount": {"slewing": False, "tracking": True, "parked": False}}


def _world(status: list, **overrides) -> _World:
    return _World({**IDLE, "/api/status": status, **overrides})


def test_one_timeout_then_an_answer_passes(gate, capsys):
    world = _world([TimeoutError("timed out"), QUIET_STATUS])
    assert world.run(gate) == 0
    assert world.asked.count("/api/status") == 2
    assert len(world.sleeps) == 1 and world.sleeps[0] > 0
    assert "GO" in capsys.readouterr().out


def test_timeouts_to_the_deadline_refuse(gate, capsys, monkeypatch):
    monkeypatch.setattr(gate, "WAIT_FOR_FRAME_S", 30.0)
    world = _world([TimeoutError("timed out")])
    assert world.run(gate) == 3
    out = capsys.readouterr().out
    assert "GO" not in out
    lines = [ln for ln in out.splitlines() if ln.startswith("REFUSED")]
    assert lines == ["REFUSED: could not read /api/status from the server "
                     "before the deadline"], out
    assert world.now - 1000.0 >= 30.0, "gave up before its own deadline"
    assert world.asked.count("/api/status") >= 3, "did not retry"


def test_a_timeout_on_the_first_read_refuses_too(gate, capsys, monkeypatch):
    monkeypatch.setattr(gate, "WAIT_FOR_FRAME_S", 10.0)
    world = _world([QUIET_STATUS],
                   **{"/api/sequence/state": [TimeoutError("timed out")]})
    assert world.run(gate) == 3
    out = capsys.readouterr().out
    assert "GO" not in out
    assert "could not read /api/sequence/state" in out


def test_an_answer_that_says_exposing_still_waits_then_refuses(
        gate, capsys, monkeypatch):
    monkeypatch.setattr(gate, "WAIT_FOR_FRAME_S", 10.0)
    world = _world([{**QUIET_STATUS, "looping": True}])
    assert world.run(gate) == 3
    out = capsys.readouterr().out
    assert "REFUSED: looping is on" in out
    assert world.now - 1000.0 >= 10.0, "refused without waiting for the deadline"


def test_an_exposure_that_ends_while_waiting_lets_the_restart_go(gate, capsys):
    world = _world([{**QUIET_STATUS, "looping": True},
                    {**QUIET_STATUS, "looping": True}, QUIET_STATUS])
    assert world.run(gate) == 0
    assert "GO" in capsys.readouterr().out


def test_a_timeout_between_two_busy_answers_does_not_clear_the_refusal(
        gate, capsys, monkeypatch):
    monkeypatch.setattr(gate, "WAIT_FOR_FRAME_S", 10.0)
    busy = {**QUIET_STATUS, "looping": True}
    world = _world([busy, TimeoutError("timed out"), busy])
    assert world.run(gate) == 3
    assert "REFUSED: looping is on" in capsys.readouterr().out


def test_an_error_that_is_neither_a_timeout_nor_a_connection_failure_raises(
        gate):
    """A bug in the gate (a bad payload, a missing key) stays loud."""
    world = _world([ValueError("bad payload")])
    with pytest.raises(ValueError):
        world.run(gate)
    assert world.sleeps == []


REFUSAL = "REFUSED: the server did not answer on {path} ({name})"


def test_a_refused_connection_on_the_first_read_refuses_without_retrying(
        gate, capsys):
    world = _world([QUIET_STATUS], **{
        "/api/sequence/state": [ConnectionRefusedError("refused by 10.9.8.7")]})
    assert world.run(gate) == 3
    out = capsys.readouterr().out
    assert [ln for ln in out.splitlines() if ln.startswith("REFUSED")] == [
        REFUSAL.format(path="/api/sequence/state",
                       name="ConnectionRefusedError")], out
    assert "GO" not in out and "10.9.8.7" not in out
    assert world.sleeps == [], "a refused connection is not a slow server"
    assert world.asked == ["/api/sequence/state"]


def test_a_reset_connection_on_a_later_read_refuses_too(gate, capsys):
    busy = {**QUIET_STATUS, "looping": True}
    world = _world([busy, ConnectionResetError("reset by 10.9.8.7")])
    assert world.run(gate) == 3
    out = capsys.readouterr().out
    assert [ln for ln in out.splitlines() if ln.startswith("REFUSED")] == [
        REFUSAL.format(path="/api/status", name="ConnectionResetError")], out
    assert "GO" not in out and "10.9.8.7" not in out
    assert len(world.sleeps) == 1, "only the busy poll waited, the reset did not"


def test_a_url_error_wrapping_a_refusal_names_the_inner_class_only(
        gate, capsys):
    import urllib.error
    error = urllib.error.URLError(ConnectionRefusedError("host 10.9.8.7"))
    world = _world([error])
    assert world.run(gate) == 3
    out = capsys.readouterr().out
    assert REFUSAL.format(path="/api/status",
                          name="ConnectionRefusedError") in out
    assert "10.9.8.7" not in out and "URLError" not in out


def test_the_real_reader_retries_a_timed_out_read(gate, monkeypatch, capsys):
    """Through ``_get`` and ``urlopen``, not the injected fetch."""
    calls: list[str] = []

    class Answer:
        def __init__(self, body) -> None:
            self.body = body

        def read(self) -> bytes:
            return json.dumps(self.body).encode()

    def urlopen(req, timeout=None):
        path = req.full_url.removeprefix(gate.BASE)
        calls.append(path)
        if path == "/api/status" and calls.count(path) == 1:
            raise TimeoutError("timed out")
        answers = {"/api/status": QUIET_STATUS, **{k: v[0] for k, v in IDLE.items()}}
        return Answer(answers[path])

    monkeypatch.setattr(gate, "_cookie", lambda: "ad_session=made-up")
    monkeypatch.setattr(gate.urllib.request, "urlopen", urlopen)
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    assert gate.main(clock=lambda: now[0], sleep=sleep) == 0
    assert calls.count("/api/status") == 2
    assert "GO" in capsys.readouterr().out
