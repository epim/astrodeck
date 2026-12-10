# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Which native engine this tree expects, and which one the venv holds (#1470).

The Rust wheel (``astrodeck_native``) lives in the venv that every installed
release shares. A self-update replaces the Python tree and leaves the wheel
where it was, so "the rig is on 0.3.51" can be true of the Python half only. The
wheel's own ``__version__`` is the crate version and does not change between
builds, so it cannot tell the two apart; ``ENGINE_API`` can.

``EXPECTED_ENGINE_API`` is the level this Python tree needs. It is kept equal to
``ENGINE_API`` in ``native/crates/astrodeck-native/src/lib.rs`` by
``tests/test_native_engine_identity.py``. Bump both when the Python side starts
to depend on something an older engine lacks.

A mismatch is a WARNING and a field in the status routes, never a refusal to
start: the engine is optional, and the code that depends on a newer feature
still probes for it (``focus.native._new_sweep``).

Import-light on purpose: ``update.state`` reads :func:`engine_report` for every
``/api/version`` call and every ``update`` WS frame.
"""
from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any, Callable

#: The engine API level this tree needs. See the module docstring.
EXPECTED_ENGINE_API = 2

#: ``status`` values of :func:`engine_report`.
STATUS_MATCH = "match"
STATUS_BEHIND = "behind"     # the venv's engine is older than this tree needs
STATUS_AHEAD = "ahead"       # the venv's engine is newer than this tree knows
STATUS_ABSENT = "absent"     # no wheel installed (it is optional)

_UNSET: Any = object()
_cached_module: Any = _UNSET


def installed_module() -> ModuleType | None:
    """The ``astrodeck_native`` module, or None when no wheel is installed.

    Looked up once per process: a wheel cannot be replaced under a running
    server (its ``.pyd`` is locked, #403), so the answer cannot change.
    """
    global _cached_module
    if _cached_module is _UNSET:
        try:
            _cached_module = importlib.import_module("astrodeck_native")
        except Exception:   # noqa: BLE001 - absent, or present and unloadable
            _cached_module = None
    return _cached_module


def forget_installed_module() -> None:
    """Drop the cached lookup (tests only)."""
    global _cached_module
    _cached_module = _UNSET


def installed_level(module: ModuleType | None) -> int | None:
    """The engine's ``ENGINE_API``: None with no module, 0 for an engine built
    before the constant existed (or one whose value is not an integer)."""
    if module is None:
        return None
    level = getattr(module, "ENGINE_API", 0)
    if isinstance(level, bool) or not isinstance(level, int) or level < 0:
        return 0
    return level


def compare(expected: int, installed: int | None) -> str:
    """The pure comparison: ``match`` | ``behind`` | ``ahead`` | ``absent``."""
    if installed is None:
        return STATUS_ABSENT
    if installed == expected:
        return STATUS_MATCH
    return STATUS_BEHIND if installed < expected else STATUS_AHEAD


def engine_report(module: Any = _UNSET,
                  expected: int | None = None) -> dict:
    """The expected-versus-installed record carried by ``/api/version`` and
    ``/api/update/status`` as ``engine``.

    ``match`` is True / False, or None when there is no engine to compare
    (absent is a legitimate rig: NINA, or a native rig without the wheel).
    ``module`` and ``expected`` exist so a test can stand in for the wheel.
    """
    mod = installed_module() if module is _UNSET else module
    want = EXPECTED_ENGINE_API if expected is None else expected
    level = installed_level(mod)
    status = compare(want, level)
    wheel_version = getattr(mod, "__version__", None) if mod is not None else None
    return {
        "expected": want,
        "installed": level,
        "status": status,
        "match": None if status == STATUS_ABSENT else status == STATUS_MATCH,
        "wheel_version": wheel_version if isinstance(wheel_version, str) else None,
        "message": _message(status, want, level),
    }


def _message(status: str, expected: int, installed: int | None) -> str:
    if status == STATUS_MATCH:
        return f"native engine API {installed} (expected {expected})"
    if status == STATUS_ABSENT:
        return "no native engine installed (optional)"
    if status == STATUS_BEHIND:
        found = ("a build from before engine levels existed"
                 if not installed else f"API {installed}")
        return (f"native engine is behind this release: installed is {found}, "
                f"this release expects API {expected}. The self-updater replaces "
                "the Python tree only; rebuild or reinstall astrodeck_native "
                "with the server stopped to get the engine that goes with it")
    return (f"native engine is newer than this release knows: installed is "
            f"API {installed}, this release expects API {expected}")


def log_engine_identity(log: Callable[[str, str, str], Any],
                        report: dict | None = None) -> dict:
    """Log once, at start-up, which engine was found and which is expected.

    A mismatch logs at ``warning``; a match or an absent wheel at ``info``.
    Returns the report. ``log`` is ``bus.log``-shaped: (level, message, source).
    """
    rep = engine_report() if report is None else report
    level = "info" if rep["match"] in (True, None) else "warning"
    log(level, rep["message"], "update")
    return rep
