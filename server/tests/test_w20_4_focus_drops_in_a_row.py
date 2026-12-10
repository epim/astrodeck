# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The focus host's count of unmeasured tries at a position is a count "in a
row" (#1472).

WHAT WAS WRONG. ``drops_here`` in ``run_native_autofocus`` counted the
unmeasured tries at the position of the last drop and was never reset by a
measurement. A sweep that dropped a position, measured it, and later dropped it
again read the second drop as a continuation: the bound tripped one drop early
and the failure said "could not measure N on 3 tries in a row" although a
measurement came between them.

WHAT IT DOES NOW. Any measurement ends the row. The bound itself is the same
(three unmeasured tries together) and so is the words.

The stand-in engine and the rig are copied from ``test_g1_span_memory.py``,
not imported: a test module is another package's file.

MUTANT: the reset after a measurement removed (``drops_here = 0`` deleted).
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import astrodeck.config as config_mod
from astrodeck.devices.sim import build_sim_rig
from astrodeck.focus import native as N

START = 11170
DROP = (None, 0)
GOOD = (3.3, 30)


@pytest.fixture(autouse=True)
def _own_config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "CONFIG_DIR", tmp_path)
    yield


def _engine(offset: int):
    """A stand-in sweep that asks for ``offset`` for ever."""

    class Engine:
        def __init__(self, config, start):
            self.start = int(start)

        def next(self):
            return {"action": "move_to", "position": self.start + offset,
                    "kind": "point"}

        def add_measurement(self, *args, **kw):
            pass

    return Engine


async def test_a_measurement_between_two_drops_ends_the_row(monkeypatch):
    """Position 50 reads: unmeasured, unmeasured, MEASURED, then unmeasured
    for ever. Three unmeasured tries in a row come only after the
    measurement, so the sweep is exposed at 50 six times (two, the measured
    one, three) and the message is true. Before the fix the first unmeasured
    try after the measurement counted as the third and the sweep ended after
    four."""
    parts = build_sim_rig()
    cam, foc = parts["camera"], parts["focuser"]
    await cam.connect()
    await foc.connect()
    start = await foc.get_position()

    monkeypatch.setattr(N, "NATIVE_AVAILABLE", True)
    monkeypatch.setattr(N, "_native", SimpleNamespace(
        FocusSweep=_engine(50),
        detect_and_measure=lambda data, params: (
            [], {"star_count": 100, "hfr_median": 3.0, "hfr_mad": 0.2})))
    seen = {"pos": None, "exposed": []}
    real_expose = cam.expose

    async def expose(*args, **kw):
        seen["pos"] = await foc.get_position()
        seen["exposed"].append(seen["pos"] - start)
        return await real_expose(*args, **kw)

    cam.expose = expose

    def metric(frame):
        # The nth exposure at 50 reads: unmeasured, unmeasured, MEASURED, then
        # unmeasured for ever. A drop may ask twice (the window, then the whole
        # frame), so the answer follows the exposure, not the call.
        offset = seen["pos"] - start
        if offset == 0:
            return GOOD
        nth = seen["exposed"].count(50)
        return GOOD if nth == 3 else DROP

    monkeypatch.setattr(N, "native_sweep_metric", metric)

    res = await N.run_native_autofocus(
        cam, foc, exposure_s=0.05, gain=200, steps_each_side=4, binning=1)

    assert not res.success
    assert "3 tries in a row" in res.message, res.message
    assert seen["exposed"].count(50) == 6, seen["exposed"]
