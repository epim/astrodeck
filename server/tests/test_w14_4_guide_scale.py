# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 14.4 (#1284): a guide pixel size on the optics gives a PHD2 guider that
reports pixels an arcsecond verdict.

The field is ``Optics.guide_pixel_size_um`` (unbinned); with the existing
``guide_focal_length_mm`` it makes a scale, at PHD2's own binning, when PHD2
reports none (``guide/scale.py``, ``PHD2Guider._resolve_profile_scale``). The
native guider and a NINA guider are not served, and every old profile reads
exactly as before.

Each test's docstring names the production mutant that turns it RED. The PHD2
cases run a real ``PHD2Guider`` over the in-process fake PHD2 server of
``test_phd2.py``; the engine cases run the real frame loop on the clocked
simulator (``_group_harness``) with a real ``PHD2Guider`` reading its samples.
The rig used for numbers is made up: a 240 mm guide scope and a 3.75 um camera,
3.2229 arcsec per pixel at bin 1.
"""
from __future__ import annotations

import asyncio
import json
import math
from types import SimpleNamespace

import pytest

import astrodeck.config as config_mod
import astrodeck.guide.phd2 as phd2_mod
from astrodeck.auth.capabilities import caps_for_role
from astrodeck.api.redact import _redact_site_for
from astrodeck.auth import Principal
from astrodeck.config import ConfigStore, Optics
from astrodeck.events import bus
from astrodeck.guide import scale as scale_mod
from astrodeck.guide.base import rms_total_arcsec
from astrodeck.guide.phd2 import PHD2Guider
from astrodeck.profiles import Profile, ProfileDevice, profiles, resolve_optics
from astrodeck.provenance import effective_config
from astrodeck.sequence import SequencePlan
from astrodeck.sequence.engine import guide_verdict
from astrodeck.sequence.policy import MIN_GUIDE_SCALE_ARCSEC_PX
from astrodeck.sequence.session import session_store

from _group_harness import (  # noqa: F401
    Night, group_hub, group_store, single)
from _humanizer_mirror import humanizer_rewrites
from test_config_provenance import FakeHub
from test_guide_rms_ceiling_default import _Guider, _bare, _grade, _info
from test_optics_aperture_reducer import _client
from test_phd2 import FakePHD2

#: 206.265 * 3.75 / 240
SCALE_240 = 206.265 * 3.75 / 240.0
STEP = {"Event": "GuideStep", "RADistanceRaw": 1.0, "DECDistanceRaw": 0.0,
        "SNR": 20.0}


# ------------------------------------------------------------------ fixtures

@pytest.fixture
def pstore(tmp_path, monkeypatch):
    """A config store and a profile directory of this test's own."""
    s = ConfigStore(path=tmp_path / "astrodeck.json")
    monkeypatch.setattr(config_mod, "config_store", s)
    monkeypatch.setattr(profiles, "_dir", tmp_path / "profiles")
    return s


@pytest.fixture
def grouped(group_store, tmp_path, monkeypatch):
    """The night harness's store with a profile directory."""
    monkeypatch.setattr(profiles, "_dir", tmp_path / "profiles")
    return group_store


def _profile(pid: str, **optics) -> Profile:
    p = Profile(id=pid, name=pid, optics=Optics(**optics))
    profiles.save(p)
    return p


class _Lines:
    """The log lines published while it is open."""

    def __init__(self):
        self._q = bus.subscribe()
        self._seen: list[str] = []

    def all(self) -> list[str]:
        while not self._q.empty():
            ev = self._q.get_nowait()
            if ev.type == "log":
                self._seen.append(str(ev.data.get("message", "")))
        return self._seen

    def having(self, needle: str) -> list[str]:
        return [m for m in self.all() if needle in m]

    def close(self):
        bus.unsubscribe(self._q)


@pytest.fixture
def lines():
    x = _Lines()
    yield x
    x.close()


@pytest.fixture
async def fake():
    srv = FakePHD2()
    await srv.start()
    guiders: list[PHD2Guider] = []

    async def connect(*, binning=1, scale=0, **kw) -> PHD2Guider:
        if binning is not _UNSET:
            srv.rpc_result_for["get_camera_binning"] = binning
        srv.rpc_result_for["get_pixel_scale"] = scale
        g = PHD2Guider(host="127.0.0.1", port=srv.port, **kw)
        g._RECONNECT_BACKOFF = (0.05,)
        guiders.append(g)
        await g.connect()
        return g

    srv.connect = connect
    try:
        yield srv
    finally:
        for g in guiders:
            await g.disconnect()
        await srv.stop()


_UNSET = object()


# ------------------------------------------------------- the old-profile pin
# Taken on main (769b280e) BEFORE any edit: the dump of a profile as it was
# saved when the optics block had no guide pixel size.

OLD_PROFILE = (
    '{"devices": [], "id": "00000000-0000-4000-8000-000000000144", "name": '
    '"pre-1284 rig", "nina_host": null, "nina_port": 1888, "optics": '
    '{"aperture_mm": 0.0, "auto_from_camera": true, "focal_length_mm": 530.0, '
    '"guide_focal_length_mm": 240.0, "pixel_size_um": 0.0, "reducer": 1.0, '
    '"sensor_height_px": 0, "sensor_width_px": 0, "telescope_name": ""}, '
    '"phd2_host": null, "phd2_port": 4400, "primary_backend": "", '
    '"providers": null, "site_name": null}')


def test_a_profile_written_before_the_field_loads_and_behaves_as_before(pstore):
    """The saved bytes load, read the new field as None, dump back as they were
    plus that one additive key, and resolve to the same optics.

    MUTANT (a required field, or a validator demanding both halves): the load
    raises, or the profile drops out of the picker below."""
    data = json.loads(OLD_PROFILE)
    p = Profile(**data)
    assert p.optics.guide_pixel_size_um is None
    assert p.optics.guide_focal_length_mm == 240.0
    again = p.model_dump()
    optics = dict(again.pop("optics"))
    assert optics.pop("guide_pixel_size_um") is None
    assert optics == data["optics"]
    assert again == {k: v for k, v in data.items() if k != "optics"}
    profiles._dir.mkdir(parents=True)
    (profiles._dir / f"{p.id}.json").write_text(OLD_PROFILE, encoding="utf-8")
    pstore.set_active_profile(p.id)
    running = resolve_optics(profiles.active(p.id))
    assert (running.focal_length_mm, running.guide_focal_length_mm,
            running.guide_pixel_size_um) == (530.0, 240.0, None)
    assert scale_mod.profile_guide_optics() == (240.0, None)


def test_a_profile_with_the_focal_length_only_is_not_dropped_from_the_picker(
        pstore):
    """No both-or-neither validator: a profile with a guide focal length and no
    pixel size is today's normal native configuration.

    MUTANT (a model validator requiring both halves): ``_all`` swallows the
    ValidationError and the picker comes back empty."""
    p = _profile("fl-only", guide_focal_length_mm=240.0)
    assert [r["id"] for r in profiles.list()] == [p.id]
    assert profiles.get(p.id).optics.guide_pixel_size_um is None
    q = _profile("px-only", guide_pixel_size_um=3.75)
    assert sorted(r["id"] for r in profiles.list()) == sorted([p.id, q.id])


# ----------------------------------------------------------------- validation

@pytest.mark.parametrize("value, stored", [
    (None, None), (3.75, 3.75), ("3.75", 3.75), (50, 50.0), (2.0, 2.0)])
def test_the_guide_pixel_size_accepts(value, stored):
    assert Optics(guide_pixel_size_um=value).guide_pixel_size_um == stored


@pytest.mark.parametrize("value", [
    0, -1, math.nan, math.inf, 50.1, "abc", [3.75]])
def test_the_guide_pixel_size_rejects(value):
    """MUTANT (``gt=0`` to ``ge=0``, or the ``le=50`` dropped): 0 or 50.1 loads."""
    with pytest.raises(ValueError):
        Optics(guide_pixel_size_um=value)


def test_the_new_field_is_declared_last():
    """The client's OPTICS_KEYS lists the model's fields in this order
    (test_displayed_layer_is_the_running_layer)."""
    assert list(Optics.model_fields)[-1] == "guide_pixel_size_um"
    assert list(Optics.model_fields)[-2] == "reducer"


def test_the_routes_validate_and_store_the_field(monkeypatch, tmp_path):
    """PUT /api/optics and POST /api/profiles answer 422 for a bad value and
    store a good one; the echo carries it."""
    c, s = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(profiles, "_dir", tmp_path / "profiles")
    body = s.cfg().optics.model_dump()
    for bad in (0, -2, 50.5, "abc"):
        r = c.put("/api/optics", json={"optics": {**body,
                                                  "guide_pixel_size_um": bad},
                                       "version": s.cfg().version})
        assert r.status_code == 422, (bad, r.text)
        r = c.post("/api/profiles", json={"name": "x", "optics": {
            **body, "guide_pixel_size_um": bad}})
        assert r.status_code == 422, (bad, r.text)
    r = c.put("/api/optics", json={"optics": {**body, "guide_pixel_size_um": 3.75,
                                              "guide_focal_length_mm": 240.0},
                                   "version": s.cfg().version})
    assert r.status_code == 200, r.text
    assert s.cfg().optics.guide_pixel_size_um == 3.75
    assert c.get("/api/config").json()["optics"]["guide_pixel_size_um"] == 3.75
    r = c.post("/api/profiles", json={"name": "x", "optics": {
        **body, "guide_pixel_size_um": 2.9}})
    assert r.status_code == 200, r.text
    row = c.get("/api/profiles").json()[0]
    assert row["optics"]["guide_pixel_size_um"] == 2.9


# ------------------------------------------------------------- the arithmetic

def test_the_derived_scale_formula():
    assert scale_mod.derive_scale_arcsec_px(240, 3.75, 1) == pytest.approx(
        SCALE_240)
    assert scale_mod.derive_scale_arcsec_px(240.0, 3.75, 2) == pytest.approx(
        2 * SCALE_240)


@pytest.mark.parametrize("fl, px, binning", [
    (None, 3.75, 1), (240, None, 1), (0, 3.75, 1), (240, -1, 1),
    (math.nan, 3.75, 1), (240, math.inf, 1), (240, 3.75, 0), (240, 3.75, 1.5),
    (240, 3.75, True), ("240", 3.75, 1)])
def test_a_derived_scale_needs_real_positive_inputs(fl, px, binning):
    assert scale_mod.derive_scale_arcsec_px(fl, px, binning) is None


def test_the_band_and_the_margin_are_the_named_constants():
    """The band's lower bound is the pixel floor's (policy.py), which this module
    cannot import without a cycle."""
    assert scale_mod.PLAUSIBLE_SCALE_MIN_ARCSEC_PX == MIN_GUIDE_SCALE_ARCSEC_PX
    assert scale_mod.PLAUSIBLE_SCALE_MAX_ARCSEC_PX == 100.0
    assert scale_mod.DISAGREEMENT_FRACTION == 0.10
    assert scale_mod.in_plausible_band(0.1) and scale_mod.in_plausible_band(100.0)
    assert not scale_mod.in_plausible_band(0.0999)
    assert not scale_mod.in_plausible_band(100.01)
    assert not scale_mod.scales_disagree(3.2229, 3.0)    # 7.4 percent
    assert scale_mod.scales_disagree(3.4, 3.0)           # 13 percent
    assert scale_mod.scales_disagree(2.6, 3.0)


# ---------------------------------------------------------- the readout block

@pytest.mark.parametrize("optics, profile, want", [
    ({}, None,
     {"known": False, "missing": ["guide_focal_length_mm",
                                  "guide_pixel_size_um"], "applies": True}),
    ({"guide_focal_length_mm": 240.0}, None,
     {"known": False, "missing": ["guide_pixel_size_um"], "applies": True}),
    ({"guide_pixel_size_um": 3.75}, None,
     {"known": False, "missing": ["guide_focal_length_mm"], "applies": True}),
    ({"guide_focal_length_mm": 240.0, "guide_pixel_size_um": 3.75}, None,
     {"known": True, "missing": [], "applies": True}),
])
def test_the_readout_states(optics, profile, want):
    assert scale_mod.guide_scale_readout(Optics(**optics), profile) == want


def test_a_guide_camera_on_the_profile_supplies_the_pixel_size():
    prof = Profile(name="native", devices=[
        ProfileDevice(role="guide_camera", backend="alpaca")])
    got = scale_mod.guide_scale_readout(
        Optics(guide_focal_length_mm=240.0), prof)
    assert got == {"known": True, "missing": [], "applies": True}
    got = scale_mod.guide_scale_readout(Optics(), prof)
    assert got["missing"] == ["guide_focal_length_mm"]


@pytest.mark.parametrize("profile", [
    Profile(name="n", nina_host="nina.test"),
    Profile(name="n", primary_backend="nina")])
def test_a_nina_profile_is_not_served_and_the_readout_says_so(profile):
    assert scale_mod.guide_scale_readout(Optics(), profile)["applies"] is False


def test_the_readout_reads_the_layer_that_runs_not_the_global_block(pstore):
    """A profile block carrying no pair wins whole over a global pair.

    MUTANT (``guide_scale_for`` reads ``cfg().optics``): known is True here."""
    pstore.set_optics(Optics(guide_focal_length_mm=240.0,
                             guide_pixel_size_um=3.75))
    plain = Profile(name="plain")
    swapped = Profile(name="swapped", optics=Optics(focal_length_mm=400.0))
    assert scale_mod.guide_scale_for(
        FakeHub(profile=plain))["known"] is True
    got = scale_mod.guide_scale_for(FakeHub(profile=swapped))
    assert got["known"] is False
    assert got["missing"] == ["guide_focal_length_mm", "guide_pixel_size_um"]


def test_a_readout_that_cannot_be_built_is_left_out_and_said(pstore, lines):
    class Broken:
        def _active_profile(self):
            raise RuntimeError("x")
    assert scale_mod.guide_scale_for(Broken()) is None
    assert lines.having("guide scale readout")


def test_config_carries_the_readout_to_every_role(monkeypatch, tmp_path):
    """/api/config answers it, and the site filter passes it through for a
    viewer, an operator and an admin: it carries no site value."""
    c, s = _client(monkeypatch, tmp_path)
    monkeypatch.setattr(profiles, "_dir", tmp_path / "profiles")
    got = c.get("/api/config").json()["guide_scale"]
    assert set(got) == {"known", "missing", "applies"}
    assert got["known"] is False
    for role in ("viewer", "operator", "admin"):
        who = Principal(role=role, email=None, caps=caps_for_role(role),
                        jti=None)
        out = _redact_site_for({"guide_scale": dict(got), "site": {
            "name": "x", "latitude": 1.0}}, who)
        assert out["guide_scale"] == got, role


def test_the_provenance_row_for_the_new_key(pstore):
    """A profile block wins whole, so the key is the profile's, None when the
    block never set it, and the global value is reported as the loser.

    MUTANT (an ``Optics`` field the provenance builder does not enumerate):
    the row is missing."""
    pstore.set_optics(Optics(guide_pixel_size_um=3.0))
    prof = Profile(name="rig", optics=Optics(guide_focal_length_mm=240.0))
    row = effective_config(FakeHub(profile=prof))["optics.guide_pixel_size_um"]
    assert row["layer"] == "profile"
    assert row["value"] is None and row["config"] == 3.0
    bare = effective_config(FakeHub(profile=None))
    pstore.set_optics(Optics())
    bare = effective_config(FakeHub(profile=None))["optics.guide_pixel_size_um"]
    assert bare["layer"] == "default" and "PHD2" in bare["reason"]


# -------------------------------------------- PHD2: the derived scale installed

async def test_phd2_pixels_become_arcsec_from_the_profile_pair(
        fake, pstore, lines):
    """PHD2 reports no scale and bin 1: the first sample is stamped in arcsec
    at the profile pair's scale, said once.

    MUTANT (``_resolve_profile_scale`` returns before installing): is_arcsec
    stays False and the sample stays a pixel."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1)
    g._handle_event(STEP)
    s = g.stats()
    assert s.is_arcsec is True
    assert s.image_scale == pytest.approx(SCALE_240, abs=1e-3)
    assert s.recent[-1]["ra"] == pytest.approx(SCALE_240)
    assert len(lines.having("PHD2 reported no pixel scale")) == 1
    g._handle_event(STEP)
    assert len(lines.having("PHD2 reported no pixel scale")) == 1


async def test_a_binned_guide_camera_doubles_the_derived_scale(fake, pstore):
    """MUTANT (the binning left out of the formula): the scale is the bin-1
    figure, wrong by 2x."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=2)
    g._handle_event(STEP)
    assert g.stats().recent[-1]["ra"] == pytest.approx(2 * SCALE_240)


async def test_no_pair_means_pixels_and_nothing_said(fake, pstore, lines):
    """An old profile: nothing derived, nothing logged, the sample a pixel.

    MUTANT (derive from a default pair when none is set): arcsec appears."""
    _profile("old", guide_focal_length_mm=240.0)
    pstore.set_active_profile("old")
    g = await fake.connect(binning=1)
    g._handle_event(STEP)
    s = g.stats()
    assert s.is_arcsec is False and s.image_scale == 0.0
    assert s.recent[-1]["ra"] == 1.0
    assert not lines.having("profile's guide scale")
    assert not lines.having("PHD2 reported no pixel scale")


@pytest.mark.parametrize("reply, why", [
    ("error", "an error reply"),
    (None, "null"),
    (2.5, "a value that is not a whole number"),
    ("2", "a value that is not a whole number"),
    (True, "a value that is not a whole number"),
    (0, "a value below 1"),
    (-1, "a value below 1"),
    ("swallow", "no answer"),
])
async def test_a_binning_that_is_not_a_whole_number_of_one_or_more_derives_nothing(
        fake, pstore, lines, reply, why):
    """Whatever PHD2 answers, an unusable binning is UNKNOWN: pixels, and one
    line per connection saying the profile's guide scale was not used and why.
    A live PHD2 has not been asked; this proves the code is right either way.

    MUTANT (an unusable binning read as 1): the sample is arcsec."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    if reply == "error":
        fake.rpc_error_for["get_camera_binning"] = "no such method"
        g = await fake.connect(binning=_UNSET)
    elif reply == "swallow":
        fake.swallow.add("get_camera_binning")
        g = await fake.connect(binning=_UNSET)
    else:
        g = await fake.connect(binning=reply)
    for _ in range(3):
        g._handle_event(STEP)
    s = g.stats()
    assert s.is_arcsec is False and s.recent[-1]["ra"] == 1.0
    said = lines.having("The profile's guide scale was not used")
    assert len(said) == 1, said
    assert said[0] == (
        f"The profile's guide scale was not used: PHD2 did not report its "
        f"camera binning ({why}). Set the pixel scale in PHD2.")


@pytest.mark.parametrize("fl, px, binning", [
    (20000.0, 2.0, 1),      # 0.0206 arcsec/px: below any real guide train
    (50.0, 9.6, 4),         # 158 arcsec/px: not a guiding setup
])
async def test_an_implausible_derived_scale_is_refused_and_said_once(
        fake, pstore, lines, fl, px, binning):
    """MUTANT (the band check removed): the scale is installed."""
    _profile("a", guide_focal_length_mm=fl, guide_pixel_size_um=px)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=binning)
    for _ in range(3):
        g._handle_event(STEP)
    assert g.stats().is_arcsec is False
    said = lines.having("The profile's guide scale was not used")
    assert len(said) == 1 and "outside 0.1 to 100 arcsec/px" in said[0], said


async def test_the_pair_is_read_from_the_profile_in_force_at_the_first_sample(
        fake, pstore):
    """THE #1375 TRAP, not built again: connect while the pointer is on A,
    move it to B, deliver the first sample: the scale is B's.

    MUTANT (the pair resolved at the end of ``connect`` instead of at the first
    sample): the scale is A's, the profile being switched away from."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    _profile("b", guide_focal_length_mm=120.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1)
    pstore.set_active_profile("b")
    g._handle_event(STEP)
    assert g.stats().image_scale == pytest.approx(2 * SCALE_240, abs=1e-3)


# --------------------------------------------------- PHD2: precedence and logs

async def test_barrier_1_a_reported_scale_is_never_replaced(
        fake, pstore, lines):
    """Barrier 1 against a double or wrong conversion: installation is
    conditional on no scale being known. PHD2 says 3.0; the pair says 3.22; the
    sample is raw x 3.0 and nothing is said (7 percent is within the margin).

    MUTANT (the ``_scale_known`` branch of ``_resolve_profile_scale`` deleted):
    the derived 3.22 replaces PHD2's 3.0."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1, scale=3.0)
    g._handle_event(STEP)
    assert g.stats().recent[-1]["ra"] == 3.0
    assert g.stats().image_scale == 3.0
    assert not lines.having("guide optics give")
    assert not lines.having("PHD2 reported no pixel scale")


async def test_barrier_2_a_stamped_sample_is_not_scaled_again(fake, pstore):
    """Barrier 2: a sample is converted once, where it is stamped. The rolling
    figure, the published list and the trace all carry that value as it is.

    MUTANT (``stats()`` multiplies by ``pixel_scale`` again): the RMS is 9.0."""
    g = await fake.connect(binning=1, scale=3.0)
    for _ in range(4):
        g._handle_event(STEP)
    s = g.stats()
    assert s.rms_total == 3.0 and s.rms_ra == 3.0
    assert all(r["ra"] == 3.0 for r in s.recent)
    assert [x["ra"] for x in g.guide_samples(0.0, float("inf"))] == [3.0] * 4


def test_barrier_3_the_engine_never_converts_an_arcsec_figure():
    """Barrier 3: ``rms_total_arcsec`` returns an arcsec figure as it is even
    when the guider also publishes its scale, and so does the verdict.

    MUTANT (the ``is_arcsec`` early return in ``rms_total_arcsec`` deleted):
    3.0 becomes 9.0 and the verdict's figure is 3x too large."""
    stats = SimpleNamespace(rms_total=3.0, is_arcsec=True, image_scale=3.0)
    assert rms_total_arcsec(stats) == 3.0
    recent = [{"t": float(t), "ra": 3.0, "dec": 0.0} for t in range(10)]
    stats = SimpleNamespace(rms_total=3.0, is_arcsec=True, image_scale=3.0,
                            recent=recent)
    v = guide_verdict(stats, 0.0, 20.0, 5.0)
    assert v.exact is True and v.figure == pytest.approx(3.0)
    px = SimpleNamespace(rms_total=1.0, is_arcsec=False, image_scale=3.0)
    assert rms_total_arcsec(px) == 3.0     # a pixel figure with a scale IS converted


async def test_an_explicit_override_wins_and_is_compared(fake, pstore, lines):
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1, pixel_scale_arcsec=2.0)
    g._handle_event(STEP)
    assert g.stats().recent[-1]["ra"] == 2.0
    assert len(lines.having("PHD2 reports 2.00 arcsec/px")) == 1


async def test_the_disagreement_is_said_once_per_connection_with_two_scales_only(
        fake, pstore, lines):
    """A 2x gap: PHD2's scale is used, one warning carries the two scales and
    nothing else, a second sample adds none, a reconnect says it again.

    MUTANT (the line logged on every sample, or never): the counts differ."""
    _profile("a", guide_focal_length_mm=120.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1, scale=3.0)
    g._handle_event(STEP)
    g._handle_event(STEP)
    said = lines.having("PHD2 reports")
    assert said == [
        "PHD2 reports 3.00 arcsec/px; the profile's guide optics give 6.45. "
        "Using PHD2's figure. Check the focal length, pixel size and binning."]
    assert not humanizer_rewrites(said[0].split(". ")[0] + ".")
    assert g.stats().recent[-1]["ra"] == 3.0
    fake.drop_client()
    await asyncio.wait_for(fake.client_connected.wait(), 3.0)
    await _until(lambda: fake.methods.count("get_camera_binning") == 2)
    g._handle_event(STEP)
    assert len(lines.having("PHD2 reports")) == 2


async def test_an_unknown_binning_says_nothing_about_a_scale_phd2_reported(
        fake, pstore, lines):
    """The pair cannot be compared without a binning, and nothing is installed
    over PHD2's own scale."""
    _profile("a", guide_focal_length_mm=120.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    fake.rpc_error_for["get_camera_binning"] = "x"
    g = await fake.connect(binning=_UNSET, scale=3.0)
    g._handle_event(STEP)
    assert g.stats().recent[-1]["ra"] == 3.0
    assert not lines.having("guide optics give")
    assert not lines.having("was not used")


async def test_phd2_reporting_a_scale_after_a_reconnect_replaces_the_derived_one(
        fake, pstore):
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1)
    g._handle_event(STEP)
    assert g._scale_source == "profile"
    fake.rpc_result_for["get_pixel_scale"] = 3.0
    fake.drop_client()
    await asyncio.wait_for(fake.client_connected.wait(), 3.0)
    await _until(lambda: g._scale_source == "phd2")
    assert g.pixel_scale == 3.0


async def _until(cond, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if cond():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met")


async def _start(fake, g):
    task = asyncio.create_task(g.start_guiding())
    await _until(lambda: "guide" in fake.methods)
    await fake.push_event({"Event": "SettleDone", "Status": 0})
    await asyncio.wait_for(task, 3.0)


async def test_a_binning_change_before_guiding_rederives_the_scale(
        fake, pstore, lines):
    """MUTANT (``start_guiding`` does not call ``_follow_binning``): the scale
    stays the bin-1 figure after PHD2 moved to bin 2."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1)
    g._handle_event(STEP)
    fake.rpc_result_for["get_camera_binning"] = 2
    await _start(fake, g)
    assert g.pixel_scale == pytest.approx(2 * SCALE_240)
    assert lines.having("camera binning changed")
    assert g._scale_source == "profile"


async def test_a_binning_that_can_no_longer_be_read_drops_to_pixels_and_clears_the_trace(
        fake, pstore):
    """Samples in two units must not share a trace.

    MUTANT (the trace not cleared on the drop): a pixel sample sits beside
    arcsec ones."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    pstore.set_active_profile("a")
    g = await fake.connect(binning=1)
    g._handle_event(STEP)
    g._handle_event(STEP)
    assert len(g.guide_samples(0.0, float("inf"))) == 2
    fake.rpc_error_for["get_camera_binning"] = "gone"
    await _start(fake, g)
    assert g.stats().is_arcsec is False
    assert g.guide_samples(0.0, float("inf")) == []
    g._handle_event(STEP)
    assert g.guide_samples(0.0, float("inf"))[0]["ra"] == 1.0


# ----------------------------------- the real engine with a real PHD2 guider

class _OfflinePhd2(PHD2Guider):
    """A real ``PHD2Guider`` (real sample stamping, trace and stats) without a
    socket: the night harness drives its start and stop."""

    async def connect(self):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def start_guiding(self):
        await self._follow_binning()
        self._app_state = "Guiding"
        # A guiding guider that has sent nothing is held for before the first
        # shutter: ten calm samples (0.2 px) stamped just before now.
        for i in range(10):
            self.clock[0] = self.night.clock.t - 10 + i
            self._handle_event({**STEP, "RADistanceRaw": 0.2})

    async def stop_guiding(self):
        self._app_state = "Stopped"

    async def is_active(self):
        return True

    async def dither(self, pixels=3.0, settle=None):
        pass


def _plan() -> SequencePlan:
    target = single("Alpha", count=1)
    target.steps[0].exposure_s = 60.0
    return SequencePlan(targets=[target], name="w144", guide=True,
                        recover_guiding=True, max_guide_rms=3.0,
                        dither_every=0, autofocus_every=0, meridian_flip=False,
                        park_when_done=False, warm_cooler_when_done=False,
                        count_mode="accepted")


async def _night(hub, monkeypatch, *, reported_scale: float | None = None):
    clock = [0.0]
    monkeypatch.setattr(phd2_mod, "time", SimpleNamespace(
        time=lambda: clock[0], monotonic=lambda: clock[0]))
    g = _OfflinePhd2()
    g.clock = clock
    g._binning = 1
    g.connected = True
    if reported_scale is not None:
        g.pixel_scale, g._scale_known, g._scale_source = (
            reported_scale, True, "phd2")
    hub.guider = g
    night = Night(hub, monkeypatch)
    g.night = night

    def feed(rec):
        for i in range(int(rec["exposure_s"])):
            clock[0] = rec["t"] + i + 0.5
            g._handle_event(STEP)

    night.on_capture = feed
    try:
        night.done = await night.run(_plan(), wall_s=90.0)
    finally:
        await night.close()
    assert night.done, night.trace[-3:]
    return night, list(session_store.load(night.session_id).frames)


async def test_pixels_from_phd2_with_a_profile_pair_are_judged_in_arcsec_by_the_real_engine(
        group_hub, grouped, monkeypatch):
    """A 1 px error is 3.22 arcsec at the pair's scale: over the 3.0 ceiling, so
    the frame is rejected, with an arcsec figure in its record, and the
    pixels-only line is not said.

    MUTANT (``_resolve_profile_scale`` returns before installing): the frame is
    accepted on the pixel floor, with no figure."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    grouped.set_active_profile("a")
    night, frames = await _night(group_hub, monkeypatch)
    assert frames[0].auto_accepted is False
    assert frames[0].reject_reason == "guide_rms"
    assert frames[0].metrics["guide_rms"] == pytest.approx(SCALE_240, abs=0.01)
    assert not night.said("reports pixels")


async def test_the_same_night_with_an_old_profile_is_not_judged_in_arcsec(
        group_hub, grouped, monkeypatch):
    """No pair: the frame passes the 0.1 arcsec/px floor, has no figure, and
    the once-per-run line names PHD2's two ways out. Pins today's behaviour
    (the ledger word is #1373's)."""
    _profile("old", guide_focal_length_mm=240.0)
    grouped.set_active_profile("old")
    night, frames = await _night(group_hub, monkeypatch)
    assert frames[0].auto_accepted is True
    assert not frames[0].metrics.get("guide_rms")
    # The UI's "Reject above" notice (ui/src/lib/guideScaleNotice.ts) says such
    # a frame is kept and recorded as within the ceiling. That is #1373's word,
    # and it is pinned here so the day #1373 is fixed this fails and the notice
    # is reworded with it.
    assert frames[0].guide_verdict == "within_ceiling"
    said = night.said("reports pixels")
    assert len(said) == 1
    assert said[0].startswith(PHD2Guider.scale_hint + ": the guider reports "
                                                      "pixels")


async def test_a_phd2_that_reports_arcsec_is_judged_on_its_figure_not_converted_again(
        group_hub, grouped, monkeypatch):
    """PHD2 says 3.0 arcsec/px and its samples are 1 px: 3.0 arcsec, under the
    3.5 ceiling it is kept, with exactly that figure (not 9.0).

    MUTANT (the early return of ``rms_total_arcsec`` deleted): the figure is
    9.0 and the frame is rejected."""
    _profile("a", guide_focal_length_mm=240.0, guide_pixel_size_um=3.75)
    grouped.set_active_profile("a")
    night, frames = await _night(group_hub, monkeypatch, reported_scale=3.0)
    assert frames[0].metrics["guide_rms"] == pytest.approx(3.0, abs=0.01)
    assert frames[0].auto_accepted is True


# ------------------------------------------- the engine's once-per-run line

async def test_the_pixels_line_reads_the_guiders_own_hint(pstore):
    """MUTANT (the hint ignored): the line says only the focal length."""
    g = _Guider(guiding=True, rms_total=1.2, is_arcsec=False, image_scale=0.0)
    g.scale_hint = PHD2Guider.scale_hint
    eng = await _bare(g)
    _got, said = await _grade(eng, _info(0.45))
    line = [m for lv, m in said if "reports pixels" in m]
    assert len(line) == 1
    assert line[0].startswith(
        "Set the guide scope focal length and guide camera pixel size in "
        "Settings > Optics, or the pixel scale in PHD2: the guider reports "
        "pixels")
    assert "pixel size" in line[0][:123]       # the action survives the UI's cut


@pytest.mark.parametrize("hint", [None, "", 5])
async def test_a_guider_with_no_usable_hint_keeps_the_old_sentence(pstore, hint):
    g = _Guider(guiding=True, rms_total=1.2, is_arcsec=False, image_scale=0.0)
    g.scale_hint = hint
    eng = await _bare(g)
    _got, said = await _grade(eng, _info(0.45))
    line = [m for lv, m in said if "reports pixels" in m]
    assert line == [
        "Set the guide scope focal length in Settings > Optics: the guider "
        "reports pixels, so guide RMS rejects only a runaway over 50 px."]


# ------------------------------------------------- native and NINA unchanged

def test_native_scale_ignores_the_profile_pixel_size(monkeypatch):
    """The native guider reads its pixel pitch from its own camera: a profile
    pixel size of 9.9 changes nothing.

    MUTANT (``build_native_guider`` consulting ``guide_pixel_size_um``): the
    scale is 206.265 x 9.9 / 200."""
    import astrodeck.devices.backends.native_backend as nb
    import astrodeck.providers as providers
    monkeypatch.setattr(providers, "NATIVE_AVAILABLE", True, raising=False)
    monkeypatch.setattr(nb, "NATIVE_AVAILABLE", True, raising=False)
    cfg = SimpleNamespace(optics=Optics(guide_focal_length_mm=200.0,
                                        guide_pixel_size_um=9.9))
    monkeypatch.setattr(config_mod.config_store, "cfg", lambda: cfg)

    class Cam:
        pixel_size_um = 4.0

    sess = nb.NativeSession("127.0.0.1")
    sess._devices["guide_camera"] = Cam()
    sess._devices["telescope"] = object()
    guider = sess.native_guider()
    assert guider._image_scale == pytest.approx(206.265 * 4.0 / 200.0)
    assert guider.scale_hint == "Set the guide scope focal length in Settings > Optics"
