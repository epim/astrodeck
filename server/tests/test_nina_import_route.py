# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""``POST /api/flows/import/nina`` (#766): the door to ``flows/nina_import.py``.

The route returns an UNSAVED draft and the warnings; the operator saves it
through ``POST /api/flows``. These tests hold that nothing is stored by the
import, that the answer is a body the save route takes back unchanged, the
refusal shape, the optics, and the role.

NAMED MUTANTS:

* ``test_the_import_stores_nothing_and_the_draft_saves_unchanged``: the route
  persists the draft (``flow_store.save`` before returning).
* ``test_a_viewer_may_not_import``: the route declares ``CAP_VIEW_STATUS``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
from astrodeck.auth import (CAP_CONTROL_CAPTURE, principal_for_role,
                            reset_active_provider, set_active_provider)
from astrodeck.auth import rbac
from astrodeck.config import ConfigStore
from astrodeck.flows.store import FlowStore

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "nina"
URL = "/api/flows/import/nina"


class _Fake:
    name = "fake"

    def __init__(self, principal):
        self._principal = principal

    async def resolve(self, request):
        return self._principal


@pytest.fixture(autouse=True)
def _reset_provider_after():
    yield
    reset_active_provider()


@pytest.fixture
def client(tmp_path, monkeypatch):
    import astrodeck.config as config_mod
    import astrodeck.hub as hub_mod
    temp_store = ConfigStore(path=tmp_path / "astrodeck.json")
    monkeypatch.setattr(config_mod, "config_store", temp_store)
    monkeypatch.setattr(hub_mod, "config_store", temp_store)
    monkeypatch.setattr(app_module, "config_store", temp_store)
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(hub_mod, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(app_module, "flow_store", FlowStore(tmp_path / "flows"))
    with TestClient(app_module.create_app()) as c:
        yield c


def _text(name: str) -> str:
    return (FIXTURES / f"{name}.nina.json").read_text("utf-8")


def _library(c) -> list[str]:
    return sorted(card["id"] for card in c.get("/api/flows").json())


def test_the_import_stores_nothing_and_the_draft_saves_unchanged(client):
    before = _library(client)
    r = client.post(URL, json={"text": _text("single_dso_lrgb")})
    assert r.status_code == 200, r.text
    answer = r.json()
    assert sorted(answer) == ["flow", "summary", "warnings"]
    assert answer["flow"]["name"] == "LRGB M31"
    assert any(w["code"] == "cooling_not_carried" for w in answer["warnings"])
    assert {"code", "level", "type", "path", "text"} <= set(answer["warnings"][0])
    assert _library(client) == before                 # nothing was stored
    saved = client.post("/api/flows", json={"flow": answer["flow"]})
    assert saved.status_code == 200, saved.text
    assert _library(client) != before                 # the operator's save did


def test_a_mosaic_takes_the_rigs_camera_field_from_the_request(client):
    r = client.post(URL, json={"text": _text("mosaic_2x2_pa30"), "optics": {
        "fov_x_deg": 2.0, "fov_y_deg": 1.33, "from": "the active profile"}})
    assert r.status_code == 200, r.text
    (target,) = [n["params"] for n in r.json()["flow"]["graph"]["nodes"] if n["type"] == "target"]
    assert (target["rows"], target["cols"], target["fovFrom"]) == (2, 2, "the active profile")
    bare = client.post(URL, json={"text": _text("mosaic_2x2_pa30")})
    assert any(w["code"] == "frame_this_block" for w in bare.json()["warnings"])


@pytest.mark.parametrize("optics", [{"fov_x_deg": 0, "fov_y_deg": 1.0},
                                    {"fov_x_deg": 99, "fov_y_deg": 1.0},
                                    {"fov_x_deg": 1.0}])
def test_a_bad_camera_field_is_a_422(client, optics):
    r = client.post(URL, json={"text": _text("mosaic_2x2_pa30"), "optics": optics})
    assert r.status_code == 422


@pytest.mark.parametrize("raw, code", [
    ("{ not json", "not_nina"),
    (json.dumps({"$type": "NINA.Sequencer.Container.SequenceRootContainer, X",
                 "Items": {"$values": []}}), "no_targets"),
    (json.dumps({"hello": 1}), "not_nina"),
])
def test_a_refusal_is_a_422_with_its_code(client, raw, code):
    r = client.post(URL, json={"text": raw})
    assert r.status_code == 422
    body = r.json()["detail"]
    assert body["code"] == code and body["detail"]


def test_an_oversize_file_is_refused_without_echoing_it(client):
    r = client.post(URL, json={"text": " " * (4 * 1024 * 1024 + 1)})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "too_large"
    assert len(r.text) < 1000


def test_a_viewer_may_not_import_and_an_operator_may(client):
    """The same capability as saving a flow: somebody who may save may import.

    Mutant "gate lowered" (the route declares ``CAP_VIEW_STATUS``) failed
    here, the viewer was let in:
       assert 200 == 403
    """
    set_active_provider(_Fake(principal_for_role("viewer")))
    assert client.post(URL, json={"text": _text("single_dso_lrgb")}).status_code == 403
    set_active_provider(_Fake(principal_for_role("operator")))
    assert client.post(URL, json={"text": _text("single_dso_lrgb")}).status_code == 200
    (route,) = [r for r in rbac.iter_app_routes(client.app) if getattr(r, "path", "") == URL]
    assert rbac._dependency_caps(route) == {CAP_CONTROL_CAPTURE}
    assert rbac._marker_caps(route) == {CAP_CONTROL_CAPTURE}


def test_the_static_import_route_is_not_taken_for_a_flow_id(client):
    """``/api/flows/{flow_id}`` is declared after it, or this would be a GET of a
    flow called "import" (a 404 for a route that exists)."""
    paths = [getattr(r, "path", "") for r in client.app.routes]
    assert paths.index(URL) < paths.index("/api/flows/{flow_id}")
