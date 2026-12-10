# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The native engine has an identity the host can compare (#1470).

A self-update replaces the Python tree and leaves the wheel in the shared venv,
and the wheel's ``__version__`` is 0.1.0 on every build. The rig took 0.3.51 on
the engine built for 0.3.49 and the only sign was one focus warning that exists
because the focus code happens to probe for one method.

The engine now exports ``ENGINE_API``; ``astrodeck.native_engine`` holds the
level this tree expects; start-up logs both; ``/api/version`` and
``/api/update/status`` carry ``engine``. A mismatch is a warning, never a
refusal to start.

NAMED MUTANT "the status routes drop the engine again" (``snap["engine"] =
engine_report()`` removed from ``UpdateState.snapshot``):
``test_version_and_update_status_carry_the_engine`` is RED.
"""
from __future__ import annotations

import hashlib
import re
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from astrodeck import __version__, native_engine
from astrodeck.api import create_app
from astrodeck.native_engine import (EXPECTED_ENGINE_API, compare,
                                     engine_report, log_engine_identity)
from astrodeck.update.state import update_state

REPO = Path(__file__).resolve().parents[2]
NATIVE = REPO / "native"
LIB_RS = NATIVE / "crates" / "astrodeck-native" / "src" / "lib.rs"

#: The native tree this test last looked at. When ``native/`` changes this
#: fails: decide whether the Python side now depends on something an older
#: engine lacks. If it does, bump ``ENGINE_API`` in lib.rs and
#: ``EXPECTED_ENGINE_API`` in ``astrodeck/native_engine.py`` together. Then
#: set both values here (the hash is printed by the failure).
PINNED_ENGINE_API = 1
PINNED_NATIVE_TREE = "13586d4ae1d6c7d0edfcb155aa2ddbd903bc7daa14f1c2395d9ae90b8cc368ed"


def _fake_engine(level=None, version="0.1.0") -> types.ModuleType:
    mod = types.ModuleType("astrodeck_native")
    mod.__version__ = version
    if level is not None:
        mod.ENGINE_API = level
    return mod


def _native_tree_hash() -> str:
    """Hash of every Rust source and manifest under ``native/crates``, with
    line endings normalised so a CRLF checkout hashes as an LF one. The
    lockfile is left out: a dependency bump is not an engine API change."""
    h = hashlib.sha256()
    files = sorted(
        p for p in (NATIVE / "crates").rglob("*")
        if p.is_file() and (p.suffix == ".rs" or p.name == "Cargo.toml"))
    for p in files:
        h.update(p.relative_to(NATIVE).as_posix().encode() + b"\0")
        h.update(p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


# --- the comparison, pure Python --------------------------------------------

@pytest.mark.parametrize("expected,installed,status", [
    (1, 1, "match"),
    (2, 1, "behind"),
    (2, 0, "behind"),
    (1, 2, "ahead"),
    (1, None, "absent"),
])
def test_compare(expected, installed, status):
    assert compare(expected, installed) == status


def test_an_engine_without_the_constant_reads_as_behind_not_as_absent():
    rep = engine_report(_fake_engine(None), expected=1)
    assert rep["installed"] == 0
    assert rep["status"] == "behind"
    assert rep["match"] is False
    assert rep["expected"] == 1
    assert "astrodeck_native" in rep["message"]


def test_a_matching_engine_reports_match():
    rep = engine_report(_fake_engine(1, "0.1.0"), expected=1)
    assert (rep["status"], rep["match"], rep["installed"]) == ("match", True, 1)
    assert rep["wheel_version"] == "0.1.0"


def test_no_wheel_is_not_a_mismatch():
    rep = engine_report(None, expected=1)
    assert rep["status"] == "absent"
    assert rep["match"] is None
    assert rep["installed"] is None


def test_a_newer_engine_is_reported_but_is_a_mismatch():
    rep = engine_report(_fake_engine(5), expected=1)
    assert (rep["status"], rep["match"]) == ("ahead", False)


def test_a_malformed_level_reads_as_behind():
    for bad in ("1", 1.0, True, -3):
        mod = _fake_engine(None)
        mod.ENGINE_API = bad
        assert engine_report(mod, expected=1)["installed"] == 0


# --- start-up log ------------------------------------------------------------

def test_startup_logs_a_warning_on_a_mismatch_and_info_otherwise():
    seen: list[tuple[str, str, str]] = []

    def log(level, message, source):
        seen.append((level, message, source))

    log_engine_identity(log, engine_report(_fake_engine(None), expected=1))
    log_engine_identity(log, engine_report(_fake_engine(1), expected=1))
    log_engine_identity(log, engine_report(None, expected=1))
    assert [lv for lv, _, _ in seen] == ["warning", "info", "info"]
    assert "expects API 1" in seen[0][1]


# --- the routes --------------------------------------------------------------

@pytest.fixture
def stale_engine(monkeypatch):
    """The venv holds an engine from before levels existed."""
    monkeypatch.setattr(native_engine, "_cached_module", _fake_engine(None))


@pytest.fixture(autouse=True)
def _clean_update_state():
    update_state.current = __version__
    update_state.set_available(None, "")
    update_state.set_phase("idle")
    update_state.set_result(None)
    yield


def test_version_and_update_status_carry_the_engine(stale_engine):
    with TestClient(create_app()) as c:
        for route in ("/api/version", "/api/update/status"):
            body = c.get(route).json()
            eng = body["engine"]
            assert eng["expected"] == EXPECTED_ENGINE_API, route
            assert eng["installed"] == 0, route
            assert eng["match"] is False, route
            assert eng["status"] == "behind", route


def test_the_start_up_log_says_it_and_the_server_still_starts(
        stale_engine, bus_lines):
    """A mismatch is a warning in the log, not a refusal to start."""
    with TestClient(create_app()) as c:
        assert c.get("/healthz").status_code == 200
    rows = [(lv, src) for lv, msg, src in bus_lines
            if "native engine is behind" in msg]
    assert rows == [("warning", "update")], rows


# --- the two halves are kept in step -----------------------------------------

def test_the_rust_constant_equals_the_expected_level():
    src = LIB_RS.read_text(encoding="utf-8")
    m = re.search(r"(?m)^const ENGINE_API: u32 = (\d+);", src)
    assert m, "lib.rs defines no ENGINE_API"
    assert 'm.add("ENGINE_API", ENGINE_API)' in src, "ENGINE_API is not exported"
    assert int(m.group(1)) == EXPECTED_ENGINE_API, (
        f"lib.rs ENGINE_API is {m.group(1)} but astrodeck/native_engine.py "
        f"expects {EXPECTED_ENGINE_API}: change them together")


def test_a_native_change_needs_a_look_at_the_engine_level():
    assert EXPECTED_ENGINE_API == PINNED_ENGINE_API, (
        "EXPECTED_ENGINE_API changed: update PINNED_ENGINE_API and "
        "PINNED_NATIVE_TREE in this file with it")
    now = _native_tree_hash()
    assert now == PINNED_NATIVE_TREE, (
        "native/ changed (#1470). A rig that self-updates keeps the engine it "
        "had, so decide whether the Python side now depends on something an "
        "older engine lacks. If it does, bump ENGINE_API in "
        "native/crates/astrodeck-native/src/lib.rs and EXPECTED_ENGINE_API in "
        "astrodeck/native_engine.py together. Either way set "
        "PINNED_NATIVE_TREE here to " + now)


@pytest.mark.native
def test_the_built_wheel_exports_the_expected_level():
    import astrodeck_native
    assert astrodeck_native.ENGINE_API == EXPECTED_ENGINE_API
    rep = engine_report(astrodeck_native)
    assert rep["match"] is True
