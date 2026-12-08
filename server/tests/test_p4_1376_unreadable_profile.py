# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""A rig profile file that cannot be read is listed with its reason (#1376).

One invalid optional value (an optics field out of range after a hand edit)
used to make the whole profile vanish from the picker with no row and no
reason: the library skipped it in ``_all``, ``get`` raised a pydantic error the
route turned into a 500, and activate said "profile not found" for a file that
is on disk. The library now judges a file once (``_read_profile``): ``list``
makes a row of the refusal, ``get`` raises ``ProfileUnreadable``, and the
routes answer 422 with the same words. The reason names the field and the
rule, never the value the file holds.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

import astrodeck.api.app as app_module
from astrodeck import config
from astrodeck import dusk_arm as dusk_mod
from astrodeck.auth import (get_active_provider, principal_for_role,
                            reset_active_provider, set_active_provider)
from astrodeck.config import AppConfig, ConfigStore, DuskConfig
from astrodeck.dusk_arm import DuskArm
from astrodeck.profiles import (NO_PROFILE, NOT_JSON, Profile,
                                ProfileLibrary, ProfileUnreadable)
from astrodeck.profiles import profiles as profile_lib

#: Values no real profile holds, so a leak is unmistakable.
FOCAL = 987654.321098
SITE_SENTINEL = "zz-site-sentinel-7313"

RULE = "input should be less than or equal to 20000"


def _lib(tmp_path) -> ProfileLibrary:
    return ProfileLibrary(directory=tmp_path / "profiles")


def _write(lib: ProfileLibrary, profile_id: str, body) -> None:
    lib._dir.mkdir(parents=True, exist_ok=True)
    (lib._dir / f"{profile_id}.json").write_text(
        body if isinstance(body, str) else json.dumps(body), encoding="utf-8")


def _damaged(name: str = "Bad", profile_id: str = "bad", **changes) -> dict:
    """A valid profile dump with one out-of-range optics value, plus changes."""
    data = Profile(name=name, id=profile_id).model_dump()
    data["optics"] = {**(data.get("optics") or {}), "focal_length_mm": FOCAL}
    data.update(changes)
    return data


# ------------------------------------------------------------- the library

def test_list_names_a_profile_whose_optics_is_out_of_range(tmp_path):
    lib = _lib(tmp_path)
    lib.save(Profile(name="Good", id="good"))
    _write(lib, "bad", _damaged())
    rows = lib.list()
    assert [r["id"] for r in rows] == ["bad", "good"]
    bad = next(r for r in rows if r["id"] == "bad")
    reason = bad["unreadable"]
    assert bad == {"id": "bad", "name": "Bad", "unreadable": reason}
    assert reason.startswith(f"fails validation: optics.focal_length_mm: {RULE}")


def _optics(data: dict, **fields) -> None:
    data["optics"] = {**(data.get("optics") or {}), **fields}


#: One row per way a value can enter a validation error. Each row plants its
#: values where pydantic would quote them, in the FIRST error (the only one the
#: reason names), so every planted value can reach every sink if the code lets
#: it. ``path`` is what the reason must name, ``values`` what it must not
#: carry, ``suffix`` how it counts the errors it does not name.
_VALUE_ROWS = {
    "number_out_of_range": (
        lambda d: _optics(d, focal_length_mm=987654.321098),
        "optics.focal_length_mm: " + RULE, ("987654", "321098"), ""),
    "string_fails_its_rule": (
        lambda d: _optics(d, pixel_size_um="k7q2m9x4w1zv"),
        "optics.pixel_size_um: ", ("k7q2m9x4w1zv",), ""),
    "wrong_type": (
        lambda d: d.update(devices="w3e8r2t6y1u5"),
        "devices: ", ("w3e8r2t6y1u5",), ""),
    "missing_field": (
        lambda d: d.update(devices=[{"host": "zq8w3e7r1t5y"}]),
        "devices.0.role is missing", ("zq8w3e7r1t5y",), ""),
    "keys_of_the_file": (
        lambda d: (_optics(d, focal_length_mm=987654.321098),
                   d.update(zz_sentinel_key_913=1,
                            devices=[{"role": "camera",
                                      "extra": {"zz_extra_key_914": 1}}])),
        "optics.focal_length_mm: " + RULE,
        ("987654", "zz_sentinel_key_913", "zz_extra_key_914"), ""),
    "two_errors": (
        lambda d: (d.update(nina_port="p4o9i3u7y2t6"),
                   _optics(d, focal_length_mm=987654.321098)),
        "nina_port: ", ("p4o9i3u7y2t6", "987654", "321098"),
        " (and 1 more error)"),
    "three_errors": (
        lambda d: (d.update(nina_port="p4o9i3u7y2t6", devices="w3e8r2t6y1u5"),
                   _optics(d, focal_length_mm=987654.321098)),
        "devices: ", ("p4o9i3u7y2t6", "w3e8r2t6y1u5", "987654"),
        " (and 2 more errors)"),
}


@pytest.mark.parametrize("row", list(_VALUE_ROWS))
def test_the_reason_never_carries_a_value(tmp_path, monkeypatch, bus_lines,
                                          row):
    """Every sink a damaged file's reason reaches, for every way a value can
    enter an error: the list row, ``lib.get``'s exception text, the 422 body,
    and the log line a boot connect of the file writes."""
    mutate, path, values, suffix = _VALUE_ROWS[row]
    data = Profile(name="Bad", id="bad").model_dump()
    mutate(data)
    lib = _lib(tmp_path)
    _write(lib, "bad", data)

    (listed,) = lib.list()
    reason = listed["unreadable"]
    with pytest.raises(ProfileUnreadable) as caught:
        lib.get("bad")
    assert reason.startswith("fails validation: " + path), reason
    assert reason.endswith(suffix), reason
    if not suffix:
        assert "(and " not in reason, reason

    store, app = _client(tmp_path, monkeypatch, lib)
    set_active_provider(_Fixed(principal_for_role("admin")))
    with TestClient(app) as c:
        answered = c.get("/api/profiles/bad")
        listing = c.get("/api/profiles")
    assert answered.status_code == 422, answered.text
    assert answered.json()["detail"] == {"detail": reason, "code": "unreadable"}

    store.set_active_profile("bad")
    monkeypatch.delenv(app_module.NO_AUTOCONNECT_ENV_VAR, raising=False)
    reset_active_provider()
    boot_line = f"boot auto-connect failed: {reason}"
    with TestClient(app_module.create_app()):
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            if any(m == boot_line for _lvl, m, _src in bus_lines):
                break
            time.sleep(0.02)
        logged = [m for _lvl, m, _src in bus_lines]
    assert boot_line in logged, logged

    sinks = {"row": json.dumps(listed), "get": str(caught.value),
             "reason": caught.value.reason, "422": answered.text,
             "listing": listing.text, "log": "\n".join(logged)}
    for where, text in sinks.items():
        for value in values:
            assert value not in text, (row, where)


def test_a_long_name_is_cut_on_the_row(tmp_path):
    lib = _lib(tmp_path)
    data = Profile(name="x", id="bad").model_dump()
    _optics(data, focal_length_mm=987654.321098)
    data["name"] = "n" * 120 + "tail-beyond-the-cap-q9"
    _write(lib, "bad", data)
    (row,) = lib.list()
    assert row["name"] == "n" * 120
    assert "tail-beyond" not in json.dumps(row)


def test_a_non_json_file_and_a_non_object_file_are_rows_too(tmp_path):
    lib = _lib(tmp_path)
    _write(lib, "garbled", "{not json")
    _write(lib, "listy", "[1, 2, 3]")
    rows = {r["id"]: r for r in lib.list()}
    assert rows["garbled"] == {"id": "garbled", "unreadable": NOT_JSON}
    assert rows["listy"] == {"id": "listy", "unreadable": NO_PROFILE}
    assert NOT_JSON == "not valid JSON" and NO_PROFILE == "it holds no profile"


def test_get_of_a_damaged_profile_is_unreadable_not_missing(tmp_path):
    lib = _lib(tmp_path)
    _write(lib, "bad", _damaged())
    with pytest.raises(ProfileUnreadable) as caught:
        lib.get("bad")
    assert isinstance(caught.value, ValueError)
    assert not isinstance(caught.value, KeyError)
    assert caught.value.profile_id == "bad"
    assert caught.value.name == "Bad"
    assert caught.value.code == "unreadable"
    with pytest.raises(KeyError):
        lib.get("nope")
    assert lib.active("bad") is None


def test_a_readable_profile_lists_exactly_as_before(tmp_path):
    lib = _lib(tmp_path)
    p = Profile(name="Good", id="good")
    lib.save(p)
    _write(lib, "bad", _damaged())
    good = next(r for r in lib.list("good") if r["id"] == "good")
    assert good == p.row("good")
    assert list(good) == list(p.row("good"))
    assert lib.get("good").model_dump() == p.model_dump()


# --------------------------------------------------------------- the routes

class _Fixed:
    """An auth provider that hands every request one principal."""

    name = "fixed"

    def __init__(self, principal):
        self._principal = principal

    async def resolve(self, request):
        return self._principal


@pytest.fixture(autouse=True)
def _reset_provider_after():
    yield
    reset_active_provider()


def _client(tmp_path, monkeypatch, lib):
    """An isolated app and config store over the library's directory."""
    import astrodeck.config as config_mod
    import astrodeck.hub as hub_mod
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_mod, "config_store", store)
    monkeypatch.setattr(app_module, "config_store", store)
    monkeypatch.setattr(hub_mod, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(profile_lib, "_dir", lib._dir)
    monkeypatch.setenv(app_module.NO_AUTOCONNECT_ENV_VAR, "1")
    monkeypatch.delenv(app_module.AUTH_ENV_VAR, raising=False)
    monkeypatch.setattr(app_module, "configure_provider_from_auth",
                        lambda _auth: get_active_provider())
    reset_active_provider()
    return store, app_module.create_app()


def test_the_routes_say_422_unreadable(tmp_path, monkeypatch):
    lib = _lib(tmp_path)
    lib.save(Profile(name="Good", id="good"))
    _write(lib, "bad", _damaged())
    reason = lib.list()[0]["unreadable"]
    assert reason.startswith("fails validation: optics.focal_length_mm")
    _store, app = _client(tmp_path, monkeypatch, lib)
    set_active_provider(_Fixed(principal_for_role("admin")))
    expected = {"detail": reason, "code": "unreadable"}
    with TestClient(app) as c:
        listed = {r["id"]: r for r in c.get("/api/profiles").json()}
        assert listed["bad"] == {"id": "bad", "name": "Bad",
                                 "unreadable": reason}
        assert "unreadable" not in listed["good"]
        answers = {
            "get": c.get("/api/profiles/bad"),
            "activate": c.post("/api/profiles/bad/activate"),
            "apply": c.post("/api/profiles/bad/apply"),
            "rename": c.patch("/api/profiles/bad", json={"name": "Other"}),
            "providers": c.post("/api/profiles/bad/set-providers",
                                json={"providers": {}}),
            "clear": c.post("/api/profiles/bad/clear-overrides",
                            json={"providers": ["polar_align"]}),
        }
        for what, r in answers.items():
            assert r.status_code == 422, (what, r.status_code, r.text)
            assert r.json()["detail"] == expected, (what, r.text)
        assert c.post("/api/profiles/nope/activate").status_code == 404
        assert (lib._dir / "bad.json").exists()
        deleted = c.delete("/api/profiles/bad")
        assert deleted.status_code == 200, deleted.text
    assert not (lib._dir / "bad.json").exists()


class _FakeRunningTask:
    """A task that reports as still running, so ``engine.running`` is True
    without a sequence behind it."""

    def done(self) -> bool:
        return False


def test_a_forced_activate_of_a_damaged_profile_stops_nothing(tmp_path,
                                                              monkeypatch):
    """The 422 is answered before the force touches the run: no abort, no
    recovery stop, and the engine is still running afterwards."""
    lib = _lib(tmp_path)
    _write(lib, "bad", _damaged())
    _store, app = _client(tmp_path, monkeypatch, lib)
    abort = AsyncMock()
    stop_recovery = Mock()
    monkeypatch.setattr(app_module.engine, "_task", _FakeRunningTask())
    monkeypatch.setattr(app_module.engine, "abort", abort)
    monkeypatch.setattr(app_module.resume_arm, "stop_recovery", stop_recovery)
    set_active_provider(_Fixed(principal_for_role("admin")))
    with TestClient(app) as c:
        r = c.post("/api/profiles/bad/activate", json={"force": True})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "unreadable"
    abort.assert_not_awaited()
    stop_recovery.assert_not_called()
    assert app_module.engine.running is True


def test_saving_over_the_id_of_a_damaged_file_mints_a_fresh_id(tmp_path,
                                                               monkeypatch):
    """A client id that names a damaged file is not honoured as an upsert:
    the save gets a fresh id and the damaged bytes are left as they were."""
    lib = _lib(tmp_path)
    _write(lib, "bad", _damaged())
    path = lib._dir / "bad.json"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    _store, app = _client(tmp_path, monkeypatch, lib)
    set_active_provider(_Fixed(principal_for_role("admin")))
    body = Profile(name="Fresh", id="bad").model_dump()
    with TestClient(app) as c:
        r = c.post("/api/profiles", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["id"] != "bad"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(p.stem for p in lib._dir.glob("*.json")) == sorted(
        ["bad", r.json()["id"]])


def test_a_viewer_gets_the_row_without_a_site_name(tmp_path, monkeypatch):
    lib = _lib(tmp_path)
    _write(lib, "bad", _damaged(site_name=SITE_SENTINEL))
    _store, app = _client(tmp_path, monkeypatch, lib)
    set_active_provider(_Fixed(principal_for_role("viewer")))
    with TestClient(app) as c:
        r = c.get("/api/profiles")
    assert r.status_code == 200, r.text
    (row,) = r.json()
    assert set(row) == {"id", "name", "unreadable"}
    assert SITE_SENTINEL not in r.text


# ------------------------------------------------------------------ dusk arm

@pytest.fixture
def dusk(tmp_path, monkeypatch):
    """The arm of ``tests/test_dusk_arm.py`` with an idle rig, over a real
    library that holds a damaged profile."""
    lib = _lib(tmp_path)
    _write(lib, "test-rig", _damaged(profile_id="test-rig"))
    cfg = AppConfig()
    cfg.dusk = DuskConfig(enabled=True, profile_id="test-rig")
    cfg.cooling.setpoint_c = -10
    cfg.active_profile_id = "test-rig"
    monkeypatch.setattr(config, "config_store", NS(cfg=lambda: cfg))
    monkeypatch.setattr(dusk_mod, "observing_night", lambda *args: (100, 2000))
    monkeypatch.setattr(dusk_mod.profiles, "get", lib.get)
    hub = NS(site={"is_default": False, "latitude": 45., "longitude": -110.},
             devices={}, _connect_lock=asyncio.Lock(), busy_lanes=lambda: [],
             guider=None, cool_camera=AsyncMock(), _warm_task=None)
    hub._connect_rigspec_unlocked = AsyncMock()
    engine = NS(running=False, current_safety=AsyncMock(
        return_value=NS(stale=False, is_safe=True)))
    return DuskArm(hub, engine, clock=lambda: 200., state_path=tmp_path / "d.json"), hub


@pytest.mark.asyncio
async def test_the_dusk_arm_says_unreadable_not_missing(dusk):
    arm, hub = dusk
    await arm.tick()
    detail = arm.status["detail"]
    assert arm.status["state"] == "waiting"
    assert "cannot be read" in detail and "missing" not in detail
    assert "optics.focal_length_mm" in detail and "987654" not in detail
    hub._connect_rigspec_unlocked.assert_not_awaited()
