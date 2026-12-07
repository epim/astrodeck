# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1375: a profile switch gives the native guider the NEW profile's guide scale.

The orchestrator builds the guider inside ``connect_profile``, before the hub
moves the active-profile pointer, so ``build_native_guider`` reads the profile
being left. Once the pointer has moved the hub asks the guider to re-derive its
scale from the guide optics that run now (``refresh_guide_scale``).

Needs no native wheel: ``NativeGuider.connect`` and ``disconnect`` are patched
to no-ops, ``NativeGuider`` constructs in pure Python.
"""
import pytest

import astrodeck.guide.native as native_mod
import astrodeck.profiles
from astrodeck.config import Optics
from astrodeck.devices.backend import register  # noqa: F401  (registry fixture's)
from astrodeck.guide.native import NativeGuider, build_native_guider
from astrodeck.profiles import Profile, ProfileDevice
from test_hub_connect_profile import (  # noqa: F401
    FakeBackend, FakeGuider, FakeSession, hub_env, registry)

PX = 3.75  # um, the made-up guide camera's pixel


def _scale(guide_fl):
    return 206.265 * PX / guide_fl


class _Cam:
    pixel_size_um = PX


class _Tel:
    can_pulse_guide = True


class _BuildingSession(FakeSession):
    """native_guider() BUILDS the guider at call time, as the orchestrator does
    inside connect_profile, before the active pointer moves."""

    def native_guider(self):
        return build_native_guider(_Cam(), _Tel())


class _BuildingBackend(FakeBackend):
    async def open(self, conn):
        self.opens += 1
        s = _BuildingSession(self.name, roles=self.roles)
        self.sessions.append(s)
        return s


async def _noop(self):
    return None


def _profile(name, guide_fl):
    return Profile(
        name=name, primary_backend="fake-guide",
        devices=[ProfileDevice(role="guider", backend="fake-guide")],
        optics=Optics(focal_length_mm=530.0, guide_focal_length_mm=guide_fl))


@pytest.fixture
def switch_env(hub_env, registry, monkeypatch):  # noqa: F811
    import astrodeck.providers as providers
    h, store, lib = hub_env
    monkeypatch.setattr(providers, "NATIVE_AVAILABLE", True, raising=False)
    monkeypatch.setattr(NativeGuider, "connect", _noop)
    monkeypatch.setattr(NativeGuider, "disconnect", _noop)
    # active_profile() reads the `profiles` object of the profiles module; hub_env
    # patches only the hub's. Without this the build reads the real library.
    monkeypatch.setattr(astrodeck.profiles, "profiles", lib)
    registry(_BuildingBackend("fake-guide", ("guider",), hostless=True))
    return h, lib


async def test_a_switch_gives_the_guider_the_new_profiles_guide_scale(switch_env):
    h, lib = switch_env
    a, b = _profile("A", 200.0), _profile("B", 400.0)
    lib.save(a)
    lib.save(b)
    await h.connect_profile_id(a.id)
    assert h.guider._image_scale == pytest.approx(_scale(200.0))
    await h.connect_profile_id(b.id)
    assert h.guider._image_scale == pytest.approx(_scale(400.0))
    assert h.guider._image_scale_known is True


async def test_a_switch_to_a_profile_with_no_guide_scale_drops_to_pixels(switch_env):
    h, lib = switch_env
    a, b = _profile("A", 200.0), _profile("B", None)
    lib.save(a)
    lib.save(b)
    await h.connect_profile_id(a.id)
    assert h.guider._image_scale_known is True
    await h.connect_profile_id(b.id)
    assert h.guider._image_scale_known is False
    assert h.guider._image_scale == 1.0


async def test_a_reconnect_of_the_same_profile_is_unchanged(switch_env, monkeypatch):
    h, lib = switch_env
    a = _profile("A", 200.0)
    lib.save(a)
    await h.connect_profile_id(a.id)
    lines = []
    monkeypatch.setattr(native_mod.bus, "log",
                        lambda level, message, source="": lines.append(message))
    await h.connect_profile_id(a.id)
    assert h.guider._image_scale == pytest.approx(_scale(200.0))
    assert not [m for m in lines if "profile just activated" in m]


def _derived(binning=1):
    return NativeGuider(_Cam(), _Tel(), config={
        "image_scale_arcsec": _scale(200.0), "image_scale_known": True,
        "scale_from_optics": True, "binning": binning})


def test_refresh_leaves_a_declared_scale_alone():
    g = NativeGuider(_Cam(), _Tel(), config={
        "image_scale_arcsec": 2.0, "image_scale_known": True})
    g.refresh_guide_scale(Optics(guide_focal_length_mm=400.0))
    assert g._image_scale == 2.0


def test_refresh_leaves_a_running_guider_alone():
    g = _derived()
    g._phase_hint = "calibrating"
    g.refresh_guide_scale(Optics(guide_focal_length_mm=400.0))
    assert g._image_scale == _scale(200.0)


def test_refresh_keeps_the_binning():
    g = _derived(binning=2)
    g.refresh_guide_scale(Optics(guide_focal_length_mm=400.0))
    assert g._image_scale == pytest.approx(2 * _scale(400.0))


def test_a_guider_without_the_hook_is_skipped(hub_env):
    h, _store, _lib = hub_env
    h.guider = FakeGuider()
    h._rescale_guider_for()
    h.guider = None
    h._rescale_guider_for()
