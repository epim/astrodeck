# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A run's stored cause on the remaining surfaces (#1357, items 2 and 4).

``SequenceEngine.abort(cause=...)`` has taken a cause since 13.1, and its five
callers in ``api/app.py`` each answered a different operator action while
passing none, so a disconnect, a forced rig connect and a forced profile apply
or activate all ended a run with "stopped on an operator's request". Four of
the five now name theirs. ``POST /api/sequence/abort`` is the STOP button: the
engine's default words are that action's cause, so it passes none and a second
copy of the string in ``app.py`` is avoided.

The push alert ("Run ended: <end_reason>") now carries the clipped
``end_cause`` the published ``sequence`` event holds.

The route's own ``end_cause`` answer and its rule are pinned in
``test_h4_recoverable_says_why.py``; the card, strip and aborted-card wording
in the UI tests ``w1357*``.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
from astrodeck import events
from astrodeck.alerting import AlertDispatcher
from astrodeck.config import ConfigStore
from astrodeck.profiles import Profile
from astrodeck.sequence import engine as engine_mod
from astrodeck.sequence.engine import SequenceEngine

UI_LIB = Path(__file__).resolve().parents[2] / "ui" / "src"
TROUBLESHOOT_TS = UI_LIB / "lib" / "troubleshoot.ts"
INTERRUPTED_TSX = (UI_LIB / "next" / "hubs" / "session" / "now"
                   / "Interrupted.tsx")

#: route name -> (the constant the route passes, how the test drives it).
CALLERS = {
    "disconnect": "ABORT_CAUSE_DISCONNECT",
    "connect_rig": "ABORT_CAUSE_CONNECT_RIG",
    "apply": "ABORT_CAUSE_PROFILE_APPLY",
    "activate": "ABORT_CAUSE_PROFILE_ACTIVATE",
}


@pytest.fixture
def client(tmp_path, monkeypatch):
    temp_store = ConfigStore(path=tmp_path / "astrodeck.json")
    import astrodeck.config as config_mod
    import astrodeck.hub as hub_mod
    from astrodeck.profiles import profiles as profile_lib
    monkeypatch.setattr(config_mod, "config_store", temp_store)
    monkeypatch.setattr(hub_mod, "config_store", temp_store)
    monkeypatch.setattr(app_module, "config_store", temp_store)
    monkeypatch.setattr(hub_mod, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(profile_lib, "_dir", tmp_path / "profiles")
    app = app_module.create_app()
    with TestClient(app) as c:
        yield c


def _a_run_is_live_and_abort_is_spied(monkeypatch) -> list:
    """``engine.running`` is a property on the class, so it is patched there;
    the rig the routes would then tear down is stood in for, so the only thing
    a route does that this file reads is the call to ``abort``."""
    causes: list = []

    async def _abort(self, **kw):
        causes.append(kw.get("cause"))

    async def _nothing(*a, **kw):
        return {}

    monkeypatch.setattr(SequenceEngine, "running",
                        property(lambda self: True))
    monkeypatch.setattr(SequenceEngine, "abort", _abort)
    hub_cls = type(app_module.hub)
    for name in ("connect_rigspec", "apply_profile", "connect_profile_id",
                 "disconnect_all"):
        monkeypatch.setattr(hub_cls, name, _nothing)
    return causes


def _save_a_profile() -> str:
    from astrodeck.profiles import profiles as profile_lib
    prof = Profile(name="Sim Rig", primary_backend="sim")
    profile_lib.save(prof)
    return prof.id


@pytest.mark.parametrize("route", sorted(CALLERS))
def test_each_abort_caller_names_its_cause(client, monkeypatch, route):
    """Each of the four callers that is not the STOP button passes its own
    words, and the right ones. Drives the route with a run pretended live and
    ``SequenceEngine.abort`` spied on.

    RED before #1357: every route called ``engine.abort()``, so the spy saw
    ``[None]``.
    """
    pid = _save_a_profile()
    causes = _a_run_is_live_and_abort_is_spied(monkeypatch)
    if route == "disconnect":
        r = client.post("/api/disconnect")
    elif route == "connect_rig":
        r = client.post("/api/connect/rig",
                        json={"primary": "sim", "force": True})
    elif route == "apply":
        r = client.post(f"/api/profiles/{pid}/apply", json={"force": True})
    else:
        r = client.post(f"/api/profiles/{pid}/activate",
                        json={"force": True})
    assert r.status_code == 200, f"{route}: {r.status_code} {r.text[:200]}"
    assert causes == [getattr(app_module, CALLERS[route])], (
        f"{route} called abort with {causes}")


def test_the_stop_button_keeps_the_engines_own_words(client, monkeypatch):
    """``POST /api/sequence/abort`` passes no cause, so the engine's default
    (``_CAUSE_OPERATOR``) is the stored one. The end-to-end read of those
    words off the state, the report and the recoverable route is
    ``test_h4_recoverable_says_why.py``'s abort case."""
    causes = _a_run_is_live_and_abort_is_spied(monkeypatch)
    r = client.post("/api/sequence/abort")
    assert r.status_code == 200, r.text
    assert causes == [None]


def test_the_words_are_fixed_vocabulary():
    """The four constants are the engine's kind of text: ASCII, no digit (no
    site value can ride in), inside the cause limit, and unchanged by the
    engine's own clip, so the stored words are exactly these."""
    names = sorted(CALLERS.values())
    words = [getattr(app_module, n) for n in names]
    assert len(set(words)) == 4, f"four callers, four different causes: {words}"
    for name, w in zip(names, words):
        assert isinstance(w, str) and w, name
        assert w.isascii(), f"{name} is not ASCII"
        assert not re.search(r"\d", w), f"{name} carries a digit"
        assert len(w) < engine_mod._END_CAUSE_MAX, name
        assert engine_mod._clip_cause(w) == w, f"{name} is changed by the clip"


def _run_end(state, **data):
    dispatcher = AlertDispatcher.__new__(AlertDispatcher)
    dispatcher._last_safe = None
    return dispatcher._alert_for(events.Event("sequence",
                                              {"state": state, **data}))


def test_a_run_end_alert_says_the_cause():
    """The run-ended alert carries the event's clipped ``end_cause`` after the
    reason; with none (a complete run, an older engine, every event before
    #1357) the text is exactly what it was.

    RED before #1357: the first has no cause part.
    """
    cause = "unsafe for over 20 min (roof stays closed): clouds"
    alert = _run_end("aborted", end_reason="unsafe", end_cause=cause)
    assert alert is not None
    assert alert.message == f"Run ended: unsafe - {cause}"
    assert alert.extra == {"end_reason": "unsafe"}

    assert _run_end("aborted", end_reason="unsafe").message == \
        "Run ended: unsafe"
    assert _run_end("aborted", end_reason="unsafe",
                    end_cause="  ").message == "Run ended: unsafe"
    assert _run_end("aborted", end_reason="unsafe",
                    end_cause=None).message == "Run ended: unsafe"
    assert _run_end("complete").message == "Run ended: complete"


def test_the_ui_default_cause_is_the_engines():
    """The UI tells a stop with the default words from one that names its own
    by comparing against ``OPERATOR_STOP_CAUSE`` in ``troubleshoot.ts``: the
    engine's ``_CAUSE_OPERATOR``, defined once on the UI side."""
    src = TROUBLESHOOT_TS.read_text(encoding="utf-8")
    found = re.findall(r'export const OPERATOR_STOP_CAUSE = "([^"]*)";', src)
    assert len(found) == 1, f"one definition in troubleshoot.ts: {found}"
    assert found[0] == engine_mod._CAUSE_OPERATOR, (
        f"the UI's default cause is {found[0]!r}, the engine's "
        f"{engine_mod._CAUSE_OPERATOR!r}")
    card = INTERRUPTED_TSX.read_text(encoding="utf-8")
    assert "stopped on an operator's request" not in card, (
        "Interrupted.tsx holds a second copy of the default cause")
