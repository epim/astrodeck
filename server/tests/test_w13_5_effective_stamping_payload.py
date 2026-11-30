# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 13.5 (#1311): the config payload reports the saved-lights option the run
uses, and an echoed value is not a choice.

The stored ``solve_saved_lights`` of a followed option is re-synced only at load,
so between a solver install or removal and the next start it disagreed with
``stamping_enabled``, which every run-time reader asks. Settings showed the
stored value. Every test pins the solver probe, so none depends on whether the
machine running it has ASTAP.

NAMED MUTANT "the stored value reported again" (``redacted`` without its
``data["solve_saved_lights"] = stamping_enabled(cfg)`` line): the first test is
RED. SECOND MUTANT "an echo sets by_hand" (``set_wcs_stamp`` comparing with
``cfg.solve_saved_lights`` again): the echo test is RED.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
import astrodeck.config as config_mod
from astrodeck.config import ConfigStore, redacted
from astrodeck.flows.store import FlowStore


@pytest.fixture
def wired(tmp_path, monkeypatch):
    import astrodeck.hub as hub_mod
    shared = config_mod.config_store
    was_cold = shared._cfg is None
    state = {"solver": False}
    monkeypatch.setattr(config_mod, "_solver_configured",
                        lambda: state["solver"])
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.cfg()
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_mod, "config_store", store)
    monkeypatch.setattr(app_module, "config_store", store)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(hub_mod, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "flow_store", FlowStore(tmp_path / "flows"))
    client = TestClient(app_module.create_app())
    client.store = store
    client.solver = state
    yield client
    client.close()
    if was_cold:
        shared._cfg = None


def _stale(client, stored: bool, by_hand: bool, solver: bool) -> None:
    cfg = client.store.cfg()
    cfg.solve_saved_lights = stored
    cfg.solve_saved_lights_by_hand = by_hand
    client.solver["solver"] = solver


def _post(client, **body):
    stamp = client.store.cfg().wcs_stamp.model_dump()
    return client.post("/api/config/wcs", json={"wcs_stamp": stamp, **body})


class TestThePayloadSaysWhatTheRunUses:
    @pytest.mark.parametrize("stored,solver", [(False, True), (True, False)])
    def test_a_followed_option_is_the_solver_answer_on_every_surface(
            self, wired, stored, solver):
        _stale(wired, stored=stored, by_hand=False, solver=solver)
        assert config_mod.stamping_enabled(wired.store.cfg()) is solver
        got = wired.get("/api/config").json()
        assert got["solve_saved_lights"] is solver, (
            "the payload says the stored value while the run uses the solver's")
        assert got["solve_saved_lights_by_hand"] is False
        # The WS broadcast and the hello bootstrap are this same function.
        assert redacted(wired.store.cfg())["solve_saved_lights"] is solver
        assert wired.store.cfg().solve_saved_lights is stored, (
            "the stored field must be left as it is")

    @pytest.mark.parametrize("stored,solver", [(False, True), (True, False)])
    def test_a_hand_set_option_beats_the_solver(self, wired, stored, solver):
        _stale(wired, stored=stored, by_hand=True, solver=solver)
        got = wired.get("/api/config").json()
        assert got["solve_saved_lights"] is stored
        assert got["solve_saved_lights_by_hand"] is True

    def test_a_viewer_reads_the_same_value(self, wired):
        from astrodeck.auth import (Principal, reset_active_provider,
                                    set_active_provider)

        class _Fake:
            name = "fake"

            async def resolve(self, request):
                return Principal(role="viewer", email=None,
                                 caps=frozenset({"view.status"}), jti=None)

        _stale(wired, stored=False, by_hand=False, solver=True)
        set_active_provider(_Fake())
        try:
            assert wired.get("/api/config").json()["solve_saved_lights"] is True
        finally:
            reset_active_provider()


class TestAnEchoIsNotAChoice:
    @pytest.mark.parametrize("solver", [True, False])
    def test_a_knob_save_that_posts_what_it_showed_leaves_the_option_followed(
            self, wired, solver):
        _stale(wired, stored=not solver, by_hand=False, solver=solver)
        shown = wired.get("/api/config").json()["solve_saved_lights"]
        stamp = wired.store.cfg().wcs_stamp.model_dump() | {"min_stars": 15}
        r = wired.post("/api/config/wcs", json={
            "solve_saved_lights": shown, "wcs_stamp": stamp})
        assert r.status_code == 200, r.text
        assert wired.store.cfg().solve_saved_lights_by_hand is False, (
            "an echo of the shown value became a hand-set one")
        assert wired.store.cfg().wcs_stamp.min_stars == 15
        assert r.json()["solve_saved_lights"] is solver

    def test_a_knob_save_that_omits_the_option_leaves_it_alone(self, wired):
        _stale(wired, stored=False, by_hand=False, solver=True)
        assert _post(wired).status_code == 200
        assert wired.store.cfg().solve_saved_lights_by_hand is False
        _stale(wired, stored=False, by_hand=True, solver=True)
        assert _post(wired).status_code == 200
        assert wired.store.cfg().solve_saved_lights_by_hand is True
        assert wired.store.cfg().solve_saved_lights is False

    def test_moving_the_toggle_is_a_choice(self, wired):
        _stale(wired, stored=False, by_hand=False, solver=True)
        r = _post(wired, solve_saved_lights=False)
        assert r.status_code == 200, r.text
        assert wired.store.cfg().solve_saved_lights_by_hand is True
        assert r.json()["solve_saved_lights"] is False
        r = _post(wired, solve_saved_lights=True)
        assert wired.store.cfg().solve_saved_lights is True
        assert r.json()["solve_saved_lights"] is True

    def test_the_whole_payload_cannot_be_posted_back_as_config(self, wired):
        """No route turns a served config payload into config: POST /api/config
        takes named blocks and forbids the rest, so the effective value cannot
        be written back through it, followed or by hand."""
        for by_hand in (False, True):
            _stale(wired, stored=False, by_hand=by_hand, solver=True)
            payload = wired.get("/api/config").json()
            r = wired.post("/api/config", json=payload)
            assert r.status_code == 422, r.text
            assert wired.store.cfg().solve_saved_lights_by_hand is by_hand
