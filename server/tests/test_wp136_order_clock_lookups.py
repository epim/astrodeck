# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 13.6 (#1271 items 1 and 3, #1274): four leftovers, one file.

  A. ``post_order`` is served from ``compute_nights``: one night computation
     for the request, and the answer is the one the per-target loop gave.
  B. The scaffold cache key cannot print the site.
  C. The shared test clock refuses ``monotonic`` unless a test opts in, and a
     start with an unresolved probation returns inside its bound under a clock
     that controls both ``time()`` and ``monotonic()``.
  D. The named-star lookup is served from an index and answers what the scan
     answered, order and ties included.

Every site below is made up. Dates are pinned (CI runs in UTC at any hour).

MUTATIONS RUN (byte backup, restored, sha256 checked), what each printed:
  M1, ``post_order`` back to a ``compute_night`` per target:
  ``test_the_order_route_makes_one_night_computation`` failed with
  "the order route made 200 night computations for 200 targets; one
  vectorised pass answers them all".
  M2, the scaffold key back to a plain tuple: ``test_the_scaffold_key_cannot_
  print_the_site`` failed with "the scaffold cache printed a coordinate".
  M3, the star index without its description column: the differential failed
  with "star hits differ from the scan for 'c'".
  M4 (``_await_probation``'s budget no longer less the time already spent,
  outside ``start_guiding`` and restored): the clock-runs-past-budget case
  failed with "assert 1 == 0" (a wait of 1.0 s was made).
  M5 (the margin not subtracted): the clock-stands-still case failed with
  "the probation wait was given 2.0 s".
"""
from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from _wall_clock import _WallClock
from fastapi import FastAPI
from fastapi.testclient import TestClient

import astrodeck.config as configmod
import astrodeck.guide.native as nativemod
from astrodeck.catalog import brightstars, objects
from astrodeck.catalog import visibility as vis
from astrodeck.catalog.objects import CATALOG
from astrodeck.config import ConfigStore, Site
from astrodeck.guide.native import NativeGuider

SITE = {"name": "made-up", "latitude": -23.4, "longitude": 133.1,
        "elevation_m": 560.0, "is_default": False, "horizon_min_deg": 20.0}
NIGHT = "2026-01-15"


# --------------------------------------------------------------- A: post_order

@pytest.fixture
def client(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="made-up", latitude=SITE["latitude"],
                        longitude=SITE["longitude"],
                        elevation_m=SITE["elevation_m"]),
                   expected_version=None)
    import astrodeck.hub as hub_mod
    monkeypatch.setattr(configmod, "config_store", store)
    monkeypatch.setattr(hub_mod, "config_store", store)
    with vis._nights_lock:
        vis._nights_cache.clear()
    app = FastAPI()
    app.include_router(vis.router)
    with TestClient(app) as c:
        yield c


def _first(pred):
    return next(o for o in CATALOG if pred(o))


def _targets() -> list[dict]:
    """Real catalogue objects at the made-up site (about 23 S): one that never
    clears the altitude limit, one circumpolar, four spread in right ascension
    (rising, transiting and setting through the night), a duplicate, and a
    two-panel mosaic group."""
    never = _first(lambda o: o.dec_deg > 75.0)
    circumpolar = _first(lambda o: o.dec_deg < -72.0)
    spread = [_first(lambda o, h=h: abs(o.ra_hours - h) < 0.4
                     and -50.0 < o.dec_deg < 0.0) for h in (2.0, 8.0, 14.0, 20.0)]
    rows = [{"name": o.id, "ra_hours": o.ra_hours, "dec_deg": o.dec_deg}
            for o in [never, circumpolar, *spread, spread[1]]]
    for k, o in enumerate(spread[:2]):
        rows.append({"name": f"panel {k}", "ra_hours": o.ra_hours,
                     "dec_deg": o.dec_deg + 0.5, "mosaic_group": "G"})
    return rows


def _per_target_answer(targets: list[dict]) -> dict:
    """The route as it was: one ``compute_night`` per target, then the same
    annotation and the same group-atomic order."""
    out = []
    for t in targets:
        night = vis.compute_night(t["ra_hours"], t["dec_deg"], date=NIGHT,
                                  step_min=20, site=SITE)
        bw = night["best_window"]
        out.append({
            "name": t["name"], "ra_hours": t["ra_hours"],
            "dec_deg": t["dec_deg"], "transit_unix": night["transit_unix"],
            "max_alt": night["transit_alt"],
            "best_window": ({"start_unix": bw["start_unix"],
                             "end_unix": bw["end_unix"]} if bw else None),
            "moon_sep_deg": night["moon"]["separation_deg"]})
    order = vis._group_atomic_order(
        [vis.OrderTarget(**t) for t in targets], out)
    return {"targets": out, "recommended_order": order}


def test_the_order_route_answers_what_the_per_target_loop_answered(client):
    targets = _targets()
    want = _per_target_answer(targets)
    never = [t["max_alt"] < vis.DEFAULT_ALT_LIMIT for t in want["targets"]]
    # Premise: the list holds a target that never clears the limit and some
    # that do, and the order is not the request order.
    assert any(never) and not all(never)
    assert want["recommended_order"] != list(range(len(targets)))

    r = client.post("/api/visibility/order",
                    json={"date": NIGHT, "targets": targets})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["recommended_order"] == want["recommended_order"]
    assert got["targets"] == want["targets"]


def test_the_order_route_makes_one_night_computation(client, monkeypatch):
    """The 200-target request is one vectorised night, not 200 single ones."""
    calls = {"compute_night": 0, "nights_at": 0}
    lock = threading.Lock()
    real_night, real_nights_at = vis.compute_night, vis._nights_at

    def counting_night(*a, **k):
        with lock:
            calls["compute_night"] += 1
        return real_night(*a, **k)

    def counting_nights_at(*a, **k):
        with lock:
            calls["nights_at"] += 1
        return real_nights_at(*a, **k)

    monkeypatch.setattr(vis, "compute_night", counting_night)
    monkeypatch.setattr(vis, "_nights_at", counting_nights_at)
    targets = [{"name": o.id, "ra_hours": o.ra_hours, "dec_deg": o.dec_deg}
               for o in CATALOG[:200]]
    r = client.post("/api/visibility/order",
                    json={"date": NIGHT, "targets": targets})
    assert r.status_code == 200, r.text
    assert len(r.json()["targets"]) == 200
    made = calls["compute_night"] + calls["nights_at"]
    assert made == 1, (
        f"the order route made {made} night computations for 200 targets; "
        f"one vectorised pass answers them all")


def test_an_empty_order_request_still_needs_no_site(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.cfg().site = Site(name="", latitude=0.0, longitude=0.0,
                            elevation_m=0.0, is_default=True)
    import astrodeck.hub as hub_mod
    monkeypatch.setattr(configmod, "config_store", store)
    monkeypatch.setattr(hub_mod, "config_store", store)
    app = FastAPI()
    app.include_router(vis.router)
    with TestClient(app) as c:
        r = c.post("/api/visibility/order", json={"targets": []})
    assert r.status_code == 200 and r.json() == {
        "targets": [], "recommended_order": []}


# ------------------------------------------------------------------ B: the key

def test_the_scaffold_key_cannot_print_the_site(monkeypatch):
    """A repr, a str or the KeyError of a bare ``cache[key]`` all print the
    key, and the key is the site."""
    site = {"latitude": 47.6789, "longitude": -88.2468, "elevation_m": 123.456}
    monkeypatch.setattr(vis, "_build_scaffold", lambda *a: {"built": True})
    vis._scaffold_cache.clear()
    try:
        vis._night_scaffold(site, vis._site_location(site), 1_700_000_000.0,
                            -88.2468, 20)
        (key,) = vis._scaffold_cache.keys()
        shown = " ".join((repr(key), str(key), repr(vis._scaffold_cache)))
        for digits in ("47.6789", "88.2468", "123.456"):
            assert digits not in shown, "the scaffold cache printed a coordinate"
        assert repr(key) == "<scaffold key>"
        with pytest.raises(KeyError) as missing:
            vis._scaffold_cache[type(key)((47.6789, -88.2468, 0.0, 1.0, 20))]
        for digits in ("47.6789", "88.2468"):
            assert digits not in str(missing.value)
    finally:
        vis._scaffold_cache.clear()


# ------------------------------------------------------------------- C: clocks

def test_the_shared_clock_refuses_monotonic_until_a_test_opts_in():
    with pytest.raises(AssertionError, match="real_monotonic=True"):
        _WallClock(10.0).monotonic()
    assert abs(_WallClock(real_monotonic=True).monotonic()
               - time.monotonic()) < 5.0
    virtual = _WallClock(10.0, monotonic=7.0)
    assert virtual.monotonic() == 7.0
    virtual.mono = 9.5
    assert virtual.monotonic() == 9.5 and virtual.time() == 10.0


_IDENT_CAL = {"x_rate": 0.01, "y_rate": 0.01, "x_angle": 0.0,
              "y_angle": math.pi / 2, "y_angle_error": 0.0,
              "declination": 0.0, "pier_side": "west",
              "ra_parity": "even", "dec_parity": "even",
              "rotator_angle": 0.0, "binning": 1, "is_valid": True,
              "image_scale_arcsec": 2.0}


def _star_frame(cx=32.0, cy=32.0, w=64, h=64, amp=4000.0, sg=1.6, bg=100):
    yy, xx = np.mgrid[0:h, 0:w]
    g = amp * np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * sg * sg)))
    return np.clip(bg + g, 0, 65535).astype(np.uint16)


class _Cam:
    """Serves ``frames`` and then starves. Each exposure moves BOTH virtual
    clocks forward by ``step_s``."""

    name = "fake guide camera"

    def __init__(self, clock: _WallClock, frames, step_s: float) -> None:
        self.clock, self.frames, self.step_s = clock, list(frames), step_s
        self._never = asyncio.Event()

    async def expose(self, exposure_s, gain, offset, binning=1):
        if not self.frames:
            await self._never.wait()
        self.clock.wall += self.step_s
        self.clock.mono += self.step_s
        return SimpleNamespace(data=self.frames.pop(0),
                               timestamp=self.clock.wall)


class _Mount:
    name = "fake mount"
    can_pulse_guide = True

    async def pulse_guide(self, direction, ms):
        return None

    async def guide_rates(self):
        return (0.004178, 0.004178)

    async def get_position(self):
        return (5.0, 0.0)

    async def pier_side(self):
        return SimpleNamespace(value="west")


@pytest.mark.native
@pytest.mark.asyncio
@pytest.mark.parametrize("step_s, waits",
                         [(0.0, 1), (5.0, 0)],
                         ids=["clock_stands_still", "clock_runs_past_budget"])
async def test_a_start_with_an_unresolved_probation_waits_out_exactly_its_budget(
        tmp_path, monkeypatch, bus_lines, step_s, waits):
    """``start_guiding`` measures its probation budget in ``monotonic`` while
    the rest of the guider reads ``time()``; that is correct (an interval must
    not follow a wall-clock step) and it is pinned here, under a clock that
    controls both, without waiting in real time: the wait ``_await_probation``
    makes is replaced by one that RECORDS the timeout it is handed and returns
    as a timed-out wait does (nothing done, the tasks left pending).

    The probation never reaches a verdict (the camera starves after a few
    frames). Clock standing still: one wait, whose timeout is the bound less
    the margin to the last bit. Clock running 5 s per exposure: the budget is
    spent before the wait would begin, so no wait is made and the start says
    the check continues. Both leave the check running, claiming nothing.
    The bound (2 s) and margin (1 s) are patched small only so that the
    running clock can pass the budget in three exposures without reaching
    the probation's own wall limit; no real time is spent either way."""
    bound_s, margin_s = 2.0, 1.0
    monkeypatch.setattr(configmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(nativemod, "_GUIDE_START_BOUND_S", bound_s)
    monkeypatch.setattr(nativemod, "_START_MARGIN_S", margin_s)
    clock = _WallClock(50_000.0, monotonic=1_000.0)
    monkeypatch.setattr(nativemod, "time", clock)
    timeouts: list[float] = []

    async def recording_wait(fs, *, timeout=None, return_when=None):
        timeouts.append(timeout)
        await asyncio.sleep(0)
        return set(), set(fs)

    monkeypatch.setattr(asyncio, "wait", recording_wait)
    d = tmp_path / "guider"
    d.mkdir(parents=True, exist_ok=True)
    (d / "prof1.json").write_text(json.dumps(_IDENT_CAL), encoding="utf-8")
    g = NativeGuider(None, _Mount(),
                     config={"ra_algorithm": "ppec", "image_scale_arcsec": 2.0,
                             "image_scale_known": True, "exposure_s": 5.0},
                     profile_id="prof1")
    g.cam = _Cam(clock, [_star_frame()] * 3, step_s)
    try:
        await asyncio.wait_for(g.start_guiding(), timeout=30.0)
        assert len(timeouts) == waits, timeouts
        if waits:
            assert timeouts[0] == pytest.approx(bound_s - margin_s, abs=1e-9), (
                f"the probation wait was given {timeouts[0]} s")
        else:
            assert any(m == nativemod.L_CONTINUES for _l, m, _s in bus_lines), (
                "a spent budget did not say the check continues")
        assert g._probation is not None and g._probation.verdict is None
    finally:
        await g.stop_guiding()


# ----------------------------------------------------------------- D: star hits

def _old_star_hits(q: str, qs: str) -> list[tuple[int, dict]]:
    """The scan ``_star_hits`` was before the index, kept here as the oracle."""
    hits: list[tuple[int, dict]] = []
    type_rank = (objects.RANK_TYPE
                 if q and q in brightstars.TYPE_NAME.lower() else None)
    for star, keys, described in brightstars.INDEX:
        rank = objects._best(objects._rank_keys(qs, keys),
                             objects._rank_prose(q, (described,)), type_rank)
        if rank is not None:
            hits.append((rank, brightstars.row(star)))
    return hits


def _queries() -> list[str]:
    seen: dict[str, None] = {"": None, " ": None, "-": None, "/": None,
                             "star": None, "sta": None, "s": None,
                             "stars": None, "a": None, "m31": None,
                             "mars": None, "satellites": None,
                             "comet": None}
    for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
        seen[ch] = None
    for star, keys, described in brightstars.INDEX:
        seen[described.split(" ")[0]] = None
        seen[described[: max(2, len(described) // 2)]] = None
        seen[described[2:6]] = None
        for k in keys[:2]:
            seen[k] = None
            seen[k[:3]] = None
        seen[star.name.upper()] = None
        seen[star.name.title()[:4]] = None
    seen["beta cas"] = None
    seen["\u03b2 cas"] = None
    seen["cat's eye"] = None
    return list(seen)


def test_the_queries_are_a_few_hundred_and_cover_the_shapes():
    queries = _queries()
    assert len(queries) >= 300
    assert "" in queries and "s" in queries and "STAR" not in queries
    assert any(q != q.lower() for q in queries), "no mixed-case query"


def test_the_indexed_star_lookup_answers_what_the_scan_answered():
    from astrodeck.catalog.brightstars import latinise_greek

    for query in _queries():
        q = query.strip().lower()
        qs = objects.squash_designation(latinise_greek(q))
        assert objects._star_hits(q, qs) == _old_star_hits(q, qs), (
            f"star hits differ from the scan for {query!r}")


def test_a_search_matching_every_kind_is_unchanged_by_the_star_index(monkeypatch):
    """"a" names stars, deep-sky objects and solar-system bodies at once; the
    whole ranked answer, ties included, equals the one the scan gave."""
    for query in ("a", "star", "Sta", "m", "NGC 1", "mars", "ur", "-"):
        got = objects.search(query, limit=200, when=1_700_000_000.0)
        with monkeypatch.context() as scan:
            scan.setattr(objects, "_star_hits", _old_star_hits)
            want = objects.search(query, limit=200, when=1_700_000_000.0)
        assert got.rows == want.rows, query
        assert got.notes == want.notes, query
