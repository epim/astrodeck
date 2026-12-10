# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#1444: the Focus chip reads "point N of ~M". The engine may ask for points
past the planned `2 * steps_each_side + 1` to bracket a minimum; the host used
to raise N with every point it handled and never raised M.

The stand-in engine of `test_w14_6_host_follows_the_engine_cap.py` plays a
script of eleven measurable points on the nine planned (the sweep's turn-round
and two extensions), then the validation frame. A centred sweep cannot show
the defect: it stays within nine."""
from __future__ import annotations

from test_w14_6_host_follows_the_engine_cap import (  # noqa: F401
    _Heard, _engine, _install, _own_config_dir, _plant_the_night_slope, _rig,
    _sweep)

#: offsets from the start of eleven points: the nine planned (56 steps apart on
#: the night slope's sizing, +/-224) and two extensions past the low end.
_OFFSETS = [224, 168, 112, 56, 0, -56, -112, -168, -224, -280, -336]
_TABLE = {off: (3.3 + abs(off) * 0.01, 30) for off in _OFFSETS}


async def _run(monkeypatch, script):
    _plant_the_night_slope()
    cam, foc = await _rig()
    start = await foc.get_position()
    engine = _engine(script)
    _install(monkeypatch, engine, cam, foc, _TABLE, start)
    heard = _Heard(monkeypatch)
    res = await _sweep(cam, foc)
    return res, heard


async def test_a_sweep_that_extends_never_prints_a_point_above_its_total(
        monkeypatch):
    script = [("move", off) for off in _OFFSETS]
    script += [("move", 0, "validation"), ("done", 0)]
    res, heard = await _run(monkeypatch, script)

    assert res.success, res.message
    indexed = [(i, planned) for _a, i, planned, _p, _n in heard.events
               if i is not None]
    assert len(indexed) >= 2 * len(_OFFSETS) - 2, indexed
    assert max(i for i, _p in indexed) + 1 == len(_OFFSETS), (
        "the sweep really did measure more points than were planned: "
        f"{indexed}")
    assert all(i + 1 <= planned for i, planned in indexed), (
        f"a point number above its total: {indexed}")


async def test_the_plan_is_not_raised_until_a_point_passes_it(monkeypatch):
    """The first nine points read 'of ~9' as before; the total rises by one
    with each point past the ninth and never falls on an extension."""
    script = [("move", off) for off in _OFFSETS]
    script += [("move", 0, "validation"), ("done", 0)]
    _res, heard = await _run(monkeypatch, script)

    by_point = {}
    for _a, i, planned, _p, _n in heard.events:
        if i is not None:
            by_point.setdefault(i, set()).add(planned)
    assert all(by_point[i] == {9} for i in range(9)), by_point
    assert by_point[9] == {10}, by_point
    assert by_point[10] == {11}, by_point
    assert heard.planned == sorted(heard.planned), (
        "an extension only ever raises the total")


async def test_a_sweep_within_its_plan_keeps_the_planned_count(monkeypatch):
    script = [("move", off) for off in _OFFSETS[:9]]
    script += [("move", 0, "validation"), ("done", 0)]
    res, heard = await _run(monkeypatch, script)

    assert res.success, res.message
    assert set(heard.planned) == {9}, set(heard.planned)
