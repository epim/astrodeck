# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1392, part 2: a skipped target window was computed and then discarded.

``_await_target_window`` started ``asyncio.to_thread(target_own_window, ...)``
and tested ``_SKIP_TARGET_HOLDS_FOR_TEST`` afterwards, so under the suite's
skip (every test) the night of sun and moon positions was computed and its
result unused: every path after the compute returned. The skip is now tested
first and the compute never starts.

``_hold_for_light`` is a different case and is not touched: it never returns
on the skip before its window, it uses the window in its loop condition, and
about twenty test files stub ``target_own_window`` to bound that loop. A
control here pins that it still computes under the skip.

The window the spy returns is None, or a window that closed an hour ago, so no
wait follows and no clock decides a result. No real window is computed.
"""
from __future__ import annotations

import threading
import time

import pytest

import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.hub import Hub
from astrodeck.sequence import SequenceEngine
from astrodeck.sequence.models import ExposureStep, Target

_SITE = {"latitude": 35.0, "longitude": -110.0, "elevation_m": 1200.0,
         "is_default": False}


@pytest.fixture
async def sim_hub(tmp_path, monkeypatch):
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path)
    monkeypatch.setattr(Hub, "site", property(lambda self: dict(_SITE)))
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _target(**kw) -> Target:
    base = dict(name="NGC-test", ra_hours=5.5, dec_deg=20.0, center=True,
                autofocus_first=True,
                steps=[ExposureStep(filter="L", exposure_s=1.0, count=1)])
    base.update(kw)
    return Target(**base)


def _spy_returning(monkeypatch, answer):
    """Replace ``target_own_window`` with a recorder of
    ``(args, kwargs, thread id)`` that returns ``answer`` (a value, or a
    callable taking no argument)."""
    calls: list[tuple] = []

    def spy(*a, **kw):
        calls.append((a, kw, threading.get_ident()))
        return answer() if callable(answer) else answer

    monkeypatch.setattr("astrodeck.flows.tonight.target_own_window", spy)
    return calls


async def test_the_skipped_window_is_not_computed(sim_hub, monkeypatch):
    """The suite's autouse fixture has the skip ON."""
    assert engine_mod._SKIP_TARGET_HOLDS_FOR_TEST is True
    calls = _spy_returning(monkeypatch, None)

    await SequenceEngine(sim_hub)._await_target_window(_target())

    assert calls == [], "the window was computed although the wait is skipped"


async def test_the_window_is_computed_when_the_skip_is_off(
        sim_hub, monkeypatch):
    """Control: without the skip the one computation is made."""
    monkeypatch.setattr(engine_mod, "_SKIP_TARGET_HOLDS_FOR_TEST", False)
    calls = _spy_returning(monkeypatch, None)

    await SequenceEngine(sim_hub)._await_target_window(_target())

    assert len(calls) == 1


async def test_a_light_hold_still_computes_under_the_skip(
        sim_hub, monkeypatch):
    """Control: ``_hold_for_light`` uses its window, so the skip does not
    remove the computation there."""
    assert engine_mod._SKIP_TARGET_HOLDS_FOR_TEST is True
    calls = _spy_returning(monkeypatch, None)
    centred = {"centered": True, "error_arcmin": 0.1}

    result = await SequenceEngine(sim_hub)._hold_for_light(
        _target(), None, centred)

    assert result is centred
    assert len(calls) == 1


async def test_the_wait_forwards_the_target_the_site_and_the_floor(
        sim_hub, monkeypatch):
    """Control of the forwarding test_739 used to make through the real
    window: the gate passes the target's RA/Dec, the site and its own
    altitude floor, off the event loop."""
    monkeypatch.setattr(engine_mod, "_SKIP_TARGET_HOLDS_FOR_TEST", False)
    t = time.time()
    calls = _spy_returning(monkeypatch, {
        "start_unix": t - 7200.0, "end_unix": t - 3600.0, "mean_alt": 40.0})
    target = _target(ra_hours=5.5, dec_deg=85.0)
    target.schedule.min_altitude_deg = 20.0

    await SequenceEngine(sim_hub)._await_target_window(target)

    assert len(calls) == 1
    args, kwargs, thread_id = calls[0]
    assert args == (5.5, 85.0)
    assert kwargs["site"] == _SITE
    assert kwargs["min_altitude_deg"] == 20.0
    assert thread_id != threading.get_ident()
