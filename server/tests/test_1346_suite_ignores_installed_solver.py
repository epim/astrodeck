# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The suite sees the same machine on every PC (#1346).

``config._solver_configured`` looks at the real machine, and the option that
follows it (``solve_saved_lights``) is read by every config load. Four tests
asserted that option's default and failed on any PC with ASTAP installed while
passing on CI. The suite now starts every test from CI's answer (no plate
solver); a test that wants one pins its own, and a test of the probe itself
carries ``real_solver_probe``.
"""
from __future__ import annotations

import pytest

import astrodeck.config as config_mod
import astrodeck.solve.astap as astap_mod
from astrodeck.config import AppConfig, ConfigStore


def test_a_machine_with_a_solver_looks_like_one_without(monkeypatch, tmp_path):
    monkeypatch.setenv("ASTAP_PATH", __file__)
    assert astap_mod.find_astap() == __file__
    assert config_mod._solver_configured() is False
    assert config_mod.stamping_enabled(AppConfig()) is False
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    assert store.cfg().solve_saved_lights is False


def test_a_test_can_still_pin_a_solver_present(monkeypatch):
    monkeypatch.setattr(config_mod, "_solver_configured", lambda: True)
    assert config_mod.stamping_enabled(AppConfig()) is True


@pytest.mark.real_solver_probe
def test_a_marked_test_gets_the_real_probe(monkeypatch):
    monkeypatch.setenv("ASTAP_PATH", __file__)
    assert config_mod._solver_configured() is True


def test_the_marker_is_registered(request):
    markers = request.config.getini("markers")
    assert any(line.startswith("real_solver_probe") for line in markers)


def test_the_pin_outlives_the_config_guard_that_reads_the_config(request):
    """A test that loads the shared store cold must not be blamed for the
    option moving: the guard's two readings of the config both see the pin,
    which only a pin set up before the first test and put back after the
    last does, wherever a plugin's fixture brings the guard up."""
    defs = request.node._fixtureinfo.name2fixturedefs
    assert defs["_a_machine_with_no_plate_solver"][-1].scope == "session"
