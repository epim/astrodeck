# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The NINA Advanced Sequencer import (#766): ``flows/nina_import.py``.

Two kinds of test. The six fixture pairs of ``tests/fixtures/nina/`` are
imported and compared with their expected flow and warnings, which is the
design's own acceptance (``docs/flows/nina-import.md``, section 11). Every
other test builds a tiny sequence by hand with the helpers below and holds one
rule of the design's tables, so a failure names the row it broke.

NAMED MUTANTS (run with ``tools/run_mutants.py``, restored byte for byte):

* ``test_a_position_angle_of_30_is_rotation_330``: ``pos_angle`` reads the file's
  position angle as the rotation (``turn_deg(pa)`` for ``rotation_from_pa_east(pa)``).
* ``test_nina_panel_numbers_are_never_read_as_columns``: ``grid_from_centres`` reads
  the rows bottom-up (``row_of = y_up``).
* ``test_a_dusk_provider_ignores_the_cached_clock_time``: ``wait`` reads the cached
  ``Hours``/``Minutes`` of an astronomical dusk provider as a clock time.
* ``test_an_ignored_field_is_never_echoed``: ``ExternalScript``'s warning quotes the
  script path.
"""
from __future__ import annotations

import itertools
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from astrodeck.api.app import FlowSaveBody
from astrodeck.flows import check, nina_import, nina_mosaic
from astrodeck.flows.compile import compile_plan
from astrodeck.flows.nina_import import NinaImportError, import_nina
from astrodeck.flows.nodes import create_params
from astrodeck.flows.to_plan import to_sequence_plan

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "nina"
SPEC = Path(__file__).resolve().parents[2] / "docs" / "flows" / "nina-import.md"
NAMES = sorted(p.name[: -len(".nina.json")] for p in FIXTURES.glob("*.nina.json"))
OPTICS = {"fov_x_deg": 2.0, "fov_y_deg": 1.33, "from": "supplied with the import"}

# ------------------------------------------------- a hand-written NINA file

_ids = itertools.count(1)
_PRE = {"c": "NINA.Sequencer.Container.", "i": "NINA.Sequencer.SequenceItem.",
        "k": "NINA.Sequencer.Conditions.", "t": "NINA.Sequencer.Trigger."}


def _obj(kind: str, cls: str, **props) -> dict:
    return {"$id": str(next(_ids)), "$type": f"{_PRE[kind]}{cls}, NINA.Sequencer", **props}


def _list(items) -> dict:
    return {"$id": str(next(_ids)), "$type": "System.Collections.ObjectModel."
            "ObservableCollection`1[[X, NINA.Sequencer]], System.ObjectModel",
            "$values": list(items)}


def container(cls: str, items=(), conds=(), trigs=(), name="", **props) -> dict:
    return _obj("c", cls, Name=name, Items=_list(items), Conditions=_list(conds),
                Triggers=_list(trigs), **props)


def item(cls: str, **props) -> dict:
    return _obj("i", cls, Name=cls, **props)


def cond(cls: str, **props) -> dict:
    return _obj("k", cls, **props)


def trig(cls: str, **props) -> dict:
    return _obj("t", cls, **props)


def coords(ra=(0, 42, 44.3), dec=(41, 16, 9.0), neg=False) -> dict:
    return {"$id": str(next(_ids)), "$type": "NINA.Astrometry.InputCoordinates, NINA.Astrometry",
            "RAHours": ra[0], "RAMinutes": ra[1], "RASeconds": ra[2], "NegativeDec": neg,
            "DecDegrees": dec[0], "DecMinutes": dec[1], "DecSeconds": dec[2]}


def provider(cls: str) -> dict:
    return {"$id": str(next(_ids)), "$type": f"NINA.Sequencer.Utility.DateTimeProvider.{cls}, "
                                             f"NINA.Sequencer"}


def switch(name: str | None) -> dict:
    flt = None if name is None else {"$id": str(next(_ids)), "_name": name}
    return item("FilterWheel.SwitchFilter", Filter=flt)


def take(exp=120.0, gain=100, offset=50, image="LIGHT", bx=1, by=None, count=0) -> dict:
    return item("Imaging.TakeExposure", ExposureTime=exp, Gain=gain, Offset=offset,
                ImageType=image, ExposureCount=count,
                Binning={"$id": str(next(_ids)), "X": bx, "Y": bx if by is None else by})


def loop(n: int, done: int = 0) -> dict:
    return cond("LoopCondition", Iterations=n, CompletedIterations=done)


def exposure_set(filters, n: int, exp=120.0, **kw) -> dict:
    """A SequentialContainer repeating one SwitchFilter/TakeExposure pair per filter."""
    body = []
    for f in ([filters] if isinstance(filters, str) else filters):
        body += [switch(f), take(exp, **kw)]
    return container("SequentialContainer", body, conds=[loop(n)], name=f"set x{n}")


def dso(name="M31", items=(), conds=(), trigs=(), ra=(0, 42, 44.3), dec=(41, 16, 9.0),
        neg=False, pa=None, rotation=None, **extra) -> dict:
    target = {"$id": str(next(_ids)), "TargetName": name,
              "InputCoordinates": coords(ra, dec, neg)}
    if pa is not None:
        target["PositionAngle"] = pa
    if rotation is not None:
        target["Rotation"] = rotation
    return container("DeepSkyObjectContainer", items, conds, trigs, name=name,
                     Target=target, **extra)


def sequence(targets=(), start=(), end=(), conds=(), trigs=(), name="Night") -> dict:
    return container("SequenceRootContainer", [
        container("StartAreaContainer", start, name="Start"),
        container("TargetAreaContainer", targets, conds=conds, trigs=trigs, name="Targets"),
        container("EndAreaContainer", end, name="End")], name=name)


def text(root: dict) -> str:
    return json.dumps(root)


def run(root: dict, **kw):
    return import_nina(text(root), **kw)


def nodes_of(result, kind: str) -> list[dict]:
    return [n for n in result.as_dict()["flow"]["graph"]["nodes"] if n["type"] == kind]


def codes(result) -> Counter:
    return Counter((w["code"], w["type"].rsplit(".", 1)[-1]) for w in result.warnings)


def warns(result, code: str) -> list[dict]:
    return [w for w in result.warnings if w["code"] == code]


def lane(items) -> dict:
    return sequence([dso("M31", items)])


SIMPLE = [item("Platesolving.Center", Inherited=True), item("Autofocus.RunAutofocus"),
          item("Guider.StartGuiding", ForceCalibration=False), exposure_set("L", 10)]

# ----------------------------------------------------------------- fixtures


def _layered(node: dict) -> dict:
    return {**create_params(node["type"]), **node["params"]}


@pytest.mark.parametrize("name", NAMES)
def test_a_fixture_imports_to_its_expected_flow_and_warnings(name):
    """The design's acceptance: the six pairs, node by node and wire by wire,
    and the warnings as a multiset of (code, level, type)."""
    expected = json.loads((FIXTURES / f"{name}.expected.json").read_text("utf-8"))
    optics = OPTICS if name.startswith("mosaic") else None
    got = import_nina((FIXTURES / f"{name}.nina.json").read_text("utf-8"),
                      optics=optics).as_dict()
    gg, eg = got["flow"]["graph"], expected["flow"]["graph"]
    assert got["flow"]["name"] == expected["flow"]["name"]
    assert [(n["id"], n["type"], n["x"], n["y"]) for n in gg["nodes"]] == \
        [(n["id"], n["type"], n["x"], n["y"]) for n in eg["nodes"]]
    for g, e in zip(gg["nodes"], eg["nodes"]):
        assert _layered(g) == _layered(e), f"{name} {e['id']} {e['type']}"
    assert [(e["id"], e["from"], e["fromPort"], e["to"], e["toPort"]) for e in gg["edges"]] == \
        [(e["id"], e["from"], e["fromPort"], e["to"], e["toPort"]) for e in eg["edges"]]
    assert gg["settings"] == eg["settings"]
    assert Counter((w["code"], w["level"], w["type"]) for w in got["warnings"]) == \
        Counter((w["code"], w["level"], w.get("type", "")) for w in expected["warnings"])


@pytest.mark.parametrize("name", NAMES)
def test_an_imported_fixture_is_a_flow_the_library_saves_and_the_engine_compiles(name):
    optics = OPTICS if name.startswith("mosaic") else None
    result = import_nina((FIXTURES / f"{name}.nina.json").read_text("utf-8"), optics=optics)
    saved = FlowSaveBody.model_validate(result.as_dict()).flow
    assert not saved.graph.validation_errors()
    assert [i.text for i in check(saved.graph) if i.level == "danger"] == []
    plan, _ = to_sequence_plan(compile_plan(saved.graph, saved.name), saved.graph,
                               flow_id=f"nina-{name}")
    assert plan.targets


def test_the_importer_catalogue_is_the_designs_section_9_table():
    rows = dict(re.findall(r"^\| `([a-z_]+)` \| (note|warn) \|",
                           SPEC.read_text("utf-8"), re.M))
    assert nina_import.CODES == rows


def test_every_refusal_the_design_names_is_one_the_importer_has():
    text_ = SPEC.read_text("utf-8")
    line = next(ln for ln in text_.splitlines() if ln.startswith("Refusals, as the `code`"))
    assert tuple(re.findall(r"`([a-z_]+)`", line)[1:]) == nina_import.REFUSALS


# ------------------------------------------------------------------ reading


def test_the_type_names_of_old_and_new_files_both_read():
    new = lane(SIMPLE)
    old = json.loads(text(new).replace(", NINA.Sequencer", ", NINA"))
    assert run(new).as_dict()["flow"]["graph"] == run(old).as_dict()["flow"]["graph"]


def test_a_byte_order_mark_is_accepted():
    assert import_nina("\ufeff" + text(lane(SIMPLE))).flow.graph.nodes


def test_a_parent_reference_is_never_followed_and_a_shared_object_is_resolved():
    """NINA writes a second use of one object as ``{"$ref": id}``. A ``Center``
    whose own coordinates are a reference to the target's (the same place) says
    nothing; had the reference not been resolved it would read as coordinates
    that are missing and be reported."""
    root = sequence([dso("M31", [])])
    area = root["Items"]["$values"][1]
    target_box = area["Items"]["$values"][0]
    shared = target_box["Target"]["InputCoordinates"]
    target_box["Parent"] = {"$ref": target_box["$id"]}          # a cycle by construction
    centre = item("Platesolving.Center", Inherited=False,
                  Coordinates={"$ref": shared["$id"]}, Parent={"$ref": target_box["$id"]})
    target_box["Items"]["$values"] += [centre, exposure_set("L", 3)]
    result = run(root)
    assert nodes_of(result, "target")[0]["params"]["ra"] == "00h 42m 44.30000s"
    assert not warns(result, "not_carried") or all(
        "centres on the target" not in w["text"] for w in warns(result, "not_carried"))


def test_a_center_step_with_other_coordinates_says_astrodeck_centres_on_the_target():
    other = item("Platesolving.Center", Inherited=False, Coordinates=coords(ra=(3, 0, 0.0)))
    result = run(lane([other, exposure_set("L", 3)]))
    assert any("centres on the target" in w["text"] for w in warns(result, "not_carried"))


def test_coordinates_negative_declination_by_flag_with_zero_degrees():
    """NINA stores -0 degrees by the flag alone (``NegativeDec``)."""
    result = run(sequence([dso("X", SIMPLE, dec=(0, 30, 0.0), neg=True)]))
    assert nodes_of(result, "target")[0]["params"]["dec"] == "-00\u00b0 30' 00.0000\""


@pytest.mark.parametrize("bad", [
    {"RAHours": 25}, {"RAMinutes": 60}, {"DecDegrees": 91},
    {"RASeconds": float("nan")}, {"RAHours": "3"}])
def test_coordinates_out_of_range_or_not_numbers_refuse_the_file(bad):
    root = sequence([dso("M31", SIMPLE)])
    target = root["Items"]["$values"][1]["Items"]["$values"][0]["Target"]
    target["InputCoordinates"].update(bad)
    with pytest.raises(NinaImportError) as e:
        run(root)
    assert e.value.code == "bad_coordinates"


def test_progress_counters_are_ignored_and_said_once():
    done = exposure_set("L", 10)
    done["Conditions"]["$values"][0]["CompletedIterations"] = 4
    result = run(lane([done]))
    assert nodes_of(result, "capture")[0]["params"]["count"] == 10
    assert len(warns(result, "progress_ignored")) == 1
    assert not warns(run(lane(SIMPLE)), "progress_ignored")


# ---------------------------------------------------------------- the angle


def _angle_flow(pa=None, rotate=True, **kw):
    items = ([item("Platesolving.CenterAndRotate", Inherited=True)] if rotate else []) + \
        [exposure_set("L", 3)]
    return run(sequence([dso("M31", items, pa=pa, **kw)]))


def test_a_position_angle_of_30_is_rotation_330():
    """``rotation = -PositionAngle`` mod 360, the Telescopius path's own function
    (design 6); 30 is the same four places as ``telescopius_2x2_pa30.csv``."""
    params = nodes_of(_angle_flow(pa=30.0), "target")[0]["params"]
    assert params["angle"] == "Rotate to PA" and params["rotation"] == 330.0


def test_a_position_angle_of_0_is_a_real_angle_not_any_angle():
    params = nodes_of(_angle_flow(pa=0.0), "target")[0]["params"]
    assert params["angle"] == "Rotate to PA" and params["rotation"] == 0.0


def test_a_top_toward_the_south_adds_the_half_turn_warning():
    result = _angle_flow(pa=100.0)
    assert nodes_of(result, "target")[0]["params"]["rotation"] == 260.0
    assert len(warns(result, "half_turn")) == 1
    assert not warns(_angle_flow(pa=30.0), "half_turn")


def test_the_legacy_rotation_is_already_astrodecks():
    params = nodes_of(_angle_flow(rotation=330.0), "target")[0]["params"]
    assert params["rotation"] == 330.0


def test_a_target_with_no_rotate_step_keeps_any_angle():
    params = nodes_of(_angle_flow(pa=30.0, rotate=False), "target")[0]["params"]
    assert "rotation" not in params and "angle" not in params


# ----------------------------------------------------------- exposure sets


def test_a_looped_set_is_a_capture_loop_with_the_files_numbers():
    result = run(lane([exposure_set("Ha", 24, 300.0, gain=-1, bx=2)]))
    cap = nodes_of(result, "capture")[0]["params"]
    assert cap == {"filter": "Ha", "exposure": 300, "bin": "2", "count": 24, "goal": 0}
    assert ("not_carried", "TakeExposure") in codes(result)      # offset 50


def test_several_filters_in_one_loop_are_a_filter_cycle():
    result = run(lane([exposure_set(["R", "G", "B"], 12, 180.0)]))
    cyc = nodes_of(result, "cycle")[0]["params"]
    assert cyc["plan"] == "R 180, G 180, B 180"
    assert (cyc["cycles"], cyc["perCycle"], cyc["gain"], cyc["bin"]) == (12, 1, 100, "1")


def test_a_filter_name_with_a_space_falls_back_to_one_capture_loop_each():
    result = run(lane([exposure_set(["Ha 7nm", "OIII"], 5)]))
    assert [n["params"]["filter"] for n in nodes_of(result, "capture")] == ["Ha 7nm", "OIII"]
    assert not nodes_of(result, "cycle")
    assert any("interleaving lost" in w["text"] for w in warns(result, "approximated"))


def test_bare_pairs_with_the_same_settings_merge_into_one_count():
    result = run(lane([switch("L"), take(), switch("L"), take(), switch("R"), take()]))
    caps = nodes_of(result, "capture")
    assert [(c["params"]["filter"], c["params"]["count"]) for c in caps] == [("L", 2), ("R", 1)]


def test_a_loop_of_loops_is_flattened_with_the_counts_multiplied():
    inner_a, inner_b = exposure_set("L", 4), exposure_set("R", 3)
    outer = container("SequentialContainer", [inner_a, inner_b], conds=[loop(5)])
    result = run(lane([outer]))
    assert [(c["params"]["filter"], c["params"]["count"]) for c in nodes_of(result, "capture")] == \
        [("L", 20), ("R", 15)]
    assert any("flattened" in w["text"] for w in warns(result, "approximated"))


def test_an_unknown_item_in_a_loop_body_leaves_the_set_recognised_and_is_named():
    s = exposure_set("L", 8)
    s["Items"]["$values"].insert(1, {"$id": "u1", "$type": "Example.Plugin.Nap, Example",
                                     "Secret": "PLANTED-TOKEN",
                                     "Items": _list([item("Utility.Annotation")])})
    result = run(lane([s]))
    assert nodes_of(result, "capture")[0]["params"]["count"] == 8
    (w,) = warns(result, "unknown_type")
    assert w["type"] == "Example.Plugin.Nap" and "1 children" in w["text"]
    assert "PLANTED-TOKEN" not in json.dumps(result.as_dict())


def test_dark_and_flat_exposures_are_the_calibration_queues_not_a_capture():
    result = run(lane([exposure_set("L", 3, 1.0), item("Imaging.TakeExposure"),
                       container("SequentialContainer", [take(image="DARK")], conds=[loop(5)])]))
    assert len(nodes_of(result, "capture")) == 1
    assert ("calibration_not_carried", "TakeExposure") in codes(result)


def test_binning_that_is_not_offered_uses_the_nearest_and_says_so():
    result = run(lane([exposure_set("L", 3, bx=3)]))
    assert nodes_of(result, "capture")[0]["params"]["bin"] in ("2", "4")
    assert warns(result, "approximated")


def test_an_exposure_with_no_filter_keeps_the_node_default_and_says_so():
    result = run(lane([container("SequentialContainer", [switch(None), take()], conds=[loop(3)])]))
    assert "filter" not in nodes_of(result, "capture")[0]["params"]
    assert warns(result, "filter_missing")


def test_a_dither_in_a_loop_body_is_a_cadence_and_one_outside_is_dropped():
    body = exposure_set(["R", "G"], 4)
    body["Items"]["$values"].append(item("Guider.Dither"))
    result = run(lane([item("Guider.StartGuiding"), body]))
    assert result.as_dict()["flow"]["graph"]["settings"]["quickDitherEvery"] == 2
    loose = run(lane([item("Guider.StartGuiding"), item("Guider.Dither"), exposure_set("L", 3)]))
    assert ("not_carried", "Dither") in codes(loose)


def test_a_target_with_no_exposure_the_importer_can_carry_says_so():
    result = run(lane([item("Autofocus.RunAutofocus")]))
    assert any("no capture stage" in w["text"] for w in warns(result, "not_carried"))


# ---------------------------------------------- setup and end-of-night steps


@pytest.mark.parametrize("cls, code, level", [
    ("Camera.CoolCamera", "cooling_not_carried", "warn"),
    ("Camera.WarmCamera", "engine_does_it", "note"),
    ("Telescope.ParkScope", "engine_does_it", "note"),
    ("Telescope.UnparkScope", "engine_does_it", "note"),
    ("Telescope.FindHome", "not_carried", "warn"),
    ("Telescope.SlewScopeToAltAz", "not_carried", "warn"),
    ("Dome.CloseDomeShutter", "engine_does_it", "note"),
    ("Dome.SlewDomeAzimuth", "not_carried", "warn"),
    ("FlatDevice.OpenCover", "calibration_not_carried", "warn"),
    ("Focuser.MoveFocuserAbsolute", "not_carried", "warn"),
    ("Utility.WaitUntilSafe", "engine_does_it", "note"),
    ("Utility.ExternalScript", "script_not_run", "warn"),
    ("Rotator.MoveRotatorMechanical", "not_carried", "warn"),
])
def test_a_setup_step_is_dropped_with_its_named_warning(cls, code, level):
    result = run(sequence([dso("M31", SIMPLE)], start=[item(cls, Temperature=-10.0, Duration=5.0)]))
    ours = [w for w in result.warnings if w["type"].endswith(cls.split(".")[-1])]
    assert [(w["code"], w["level"]) for w in ours] == [(code, level)]
    assert len(result.flow.graph.nodes) == len(run(sequence([dso("M31", SIMPLE)])).flow.graph.nodes)


def test_annotations_are_one_note_with_a_count_and_the_dome_opens_a_node():
    result = run(sequence([dso("M31", SIMPLE)], start=[
        item("Utility.Annotation"), item("Utility.MessageBox"),
        item("Dome.OpenDomeShutter")]))
    (w,) = warns(result, "annotations_dropped")
    assert w["text"].startswith("2 annotations")
    (dome,) = nodes_of(result, "dome")
    edges = result.as_dict()["flow"]["graph"]["edges"]
    assert any(e["from"] == dome["id"] and e["fromPort"] == "open" and e["toPort"] == "arm"
               for e in edges)


def test_a_parallel_container_with_an_exposure_says_it_ran_at_once():
    par = container("ParallelContainer", [item("Telescope.UnparkScope"),
                                          item("Guider.StartGuiding")], name="p")
    result = run(sequence([dso("M31", SIMPLE)], start=[par]))
    assert any("at the same time" in w["text"] for w in warns(result, "approximated"))


def test_a_group_of_targets_in_a_sequential_container_reads_in_order():
    group = container("SequentialContainer", [dso("M31", SIMPLE), dso("M33", SIMPLE, ra=(1, 33, 50.9))])
    names = [n["params"]["name"] for n in nodes_of(run(sequence([group])), "target")]
    assert names == ["M31", "M33"]


# --------------------------------------------------------------- the window


def _wait(cls="Utility.WaitForTime", prov=None, **props):
    extra = {"SelectedProvider": provider(prov)} if prov else {}
    return item(cls, **extra, **props)


def _dusk(result) -> dict:
    (n,) = nodes_of(result, "dusk")
    return n["params"]


def test_a_wait_on_the_time_provider_is_a_clock_start_and_seconds_are_dropped():
    p = _dusk(run(sequence([dso("M31", SIMPLE)], start=[
        _wait(prov="TimeProvider", Hours=21, Minutes=30, Seconds=40, MinutesOffset=0)])))
    assert (p["start"], p["startClock"], p["offset"], p["minAlt"]) == ("Clock time", "21:30", 0, 0)


def test_a_dusk_provider_ignores_the_cached_clock_time():
    """The stored hours are the author's site and day; the provider decides."""
    p = _dusk(run(sequence([dso("M31", SIMPLE)], start=[
        _wait(prov="DuskProvider", Hours=3, Minutes=7, MinutesOffset=15)])))
    assert (p["start"], p["offset"]) == ("Astro dusk", 15)
    assert "startClock" not in p


def test_a_sunset_provider_is_civil_dusk_with_a_warning_and_dawn_has_no_start_form():
    root = sequence([dso("M31", SIMPLE)], start=[_wait(prov="SunsetProvider", MinutesOffset=-10)])
    result = run(root)
    assert (_dusk(result)["start"], _dusk(result)["offset"]) == ("Civil dusk", -10)
    assert warns(result, "approximated")
    dawn = run(sequence([dso("M31", SIMPLE)], start=[_wait(prov="DawnProvider")]))
    assert not nodes_of(dawn, "dusk") and warns(dawn, "not_carried")


@pytest.mark.parametrize("sun, name, code", [
    (-18.0, "Astro dusk", "converted"), (-12.0, "Nautical dusk", "converted"),
    (-6.0, "Civil dusk", "converted"), (-10.0, "Nautical dusk", "approximated")])
def test_a_wait_for_the_sun_picks_a_dusk_window(sun, name, code):
    wait = item("Utility.WaitForSunAltitude",
                Data={"$id": str(next(_ids)), "Offset": sun, "Comparator": 3})
    result = run(sequence([dso("M31", SIMPLE)], start=[wait]))
    assert _dusk(result)["start"] == name
    assert [w["code"] for w in result.warnings if w["type"].endswith("WaitForSunAltitude")] == [code]


def test_a_wait_for_the_sun_to_rise_is_not_carried():
    wait = item("Utility.WaitForSunAltitude",
                Data={"$id": str(next(_ids)), "Offset": 0.0, "Comparator": 1})
    result = run(sequence([dso("M31", SIMPLE)], start=[wait]))
    assert not nodes_of(result, "dusk") and warns(result, "not_carried")


def test_the_largest_altitude_in_the_file_wins_and_is_said_to_apply_to_every_target():
    def alt(x):
        return cond("AltitudeCondition", Data={"$id": str(next(_ids)), "Offset": x,
                                               "Comparator": 3})
    result = run(sequence([dso("A", SIMPLE, conds=[alt(30.0)]),
                           dso("B", SIMPLE, conds=[alt(42.0)], ra=(1, 0, 0.0))]))
    assert _dusk(result)["minAlt"] == 42
    assert all("every target" in w["text"] for w in warns(result, "approximated"))


def test_a_second_start_wait_is_not_carried_and_the_first_stays():
    result = run(sequence([dso("M31", SIMPLE)], start=[
        _wait(prov="TimeProvider", Hours=21, Minutes=0, MinutesOffset=0),
        _wait(prov="TimeProvider", Hours=23, Minutes=0, MinutesOffset=0)]))
    assert _dusk(result)["startClock"] == "21:00"
    assert any("one start" in w["text"] for w in warns(result, "not_carried"))


def _clock_cond(hh, mm, prov="TimeProvider"):
    return cond("TimeCondition", Hours=hh, Minutes=mm, Seconds=0, MinutesOffset=0,
                SelectedProvider=provider(prov))


def test_an_earlier_targets_clock_end_is_a_max_time_wrapping_midnight():
    result = run(sequence([
        dso("A", SIMPLE, conds=[_clock_cond(1, 0)]),
        dso("B", SIMPLE, conds=[_clock_cond(4, 30)], ra=(1, 0, 0.0))],
        start=[_wait(prov="TimeProvider", Hours=22, Minutes=0, MinutesOffset=0)]))
    first, second = (n["params"] for n in nodes_of(result, "target"))
    assert first["maxTime"] == 180 and "maxTime" not in second
    p = _dusk(result)
    assert (p["stop"], p["stopClock"]) == ("Clock time", "04:30")


def test_a_clock_end_with_no_clock_boundary_before_it_is_not_carried():
    result = run(sequence([
        dso("A", SIMPLE, conds=[_clock_cond(1, 0)]),
        dso("B", SIMPLE, ra=(1, 0, 0.0))]))
    assert "maxTime" not in nodes_of(result, "target")[0]["params"]
    assert any("previous boundary" in w["text"] for w in warns(result, "not_carried"))


def test_a_time_span_is_a_max_time_in_whole_minutes_rounded_up():
    span = cond("TimeSpanCondition", Hours=1, Minutes=30, Seconds=1)
    params = nodes_of(run(sequence([dso("A", SIMPLE, conds=[span])])), "target")[0]["params"]
    assert params["maxTime"] == 91


def test_a_time_condition_on_a_set_with_no_count_refuses_the_file():
    endless = container("SequentialContainer", [switch("L"), take()],
                        conds=[_clock_cond(3, 0)])
    with pytest.raises(NinaImportError) as e:
        run(lane([endless]))
    assert e.value.code == "unbounded_repeat"


# ----------------------------------------------------------------- triggers


def _hfr(amount, size=10):
    return trig("Autofocus.AutofocusAfterHFRIncreaseTrigger", Amount=amount, SampleSize=size)


def _hfr_flow(*amounts, **kw):
    return run(sequence([dso("M31", SIMPLE, trigs=[_hfr(a) for a in amounts], **kw)]))


def test_an_hfr_trigger_is_one_condition_and_refocus_wired_to_every_capture():
    result = _hfr_flow(10.0)
    (c,) = nodes_of(result, "condition")
    assert c["params"]["threshold"] == pytest.approx(1.10)
    assert len(nodes_of(result, "refocus")) == 1
    edges = result.as_dict()["flow"]["graph"]["edges"]
    assert [e["fromPort"] for e in edges if e["to"] == c["id"]] == ["frame"]
    assert not any("seeing alone" in w["text"] for w in warns(result, "approximated"))


def test_an_hfr_factor_below_1_10_warns_about_seeing_and_the_smallest_amount_wins():
    result = _hfr_flow(20.0, 5.0)
    assert nodes_of(result, "condition")[0]["params"]["threshold"] == pytest.approx(1.05)
    assert any("seeing alone" in w["text"] for w in warns(result, "approximated"))


@pytest.mark.parametrize("amount, threshold", [(900.0, 5.0), (400.0, 5.0)])
def test_an_hfr_factor_is_cut_at_5(amount, threshold):
    assert nodes_of(_hfr_flow(amount), "condition")[0]["params"]["threshold"] == threshold


def test_an_hfr_amount_of_zero_is_dropped():
    result = _hfr_flow(0.0)
    assert not nodes_of(result, "condition") and warns(result, "not_carried")


@pytest.mark.parametrize("cls, extra, code", [
    ("Autofocus.AutofocusAfterExposures", {"AfterExposures": 10}, "not_carried"),
    ("Autofocus.AutofocusAfterTimeTrigger", {"Amount": 30.0}, "not_carried"),
    ("Autofocus.AutofocusAfterFilterChange", {}, "not_carried"),
    ("Autofocus.AutofocusAfterTemperatureChangeTrigger", {"Amount": 1.0}, "engine_does_it"),
    ("Guider.RestoreGuiding", {}, "engine_does_it"),
    ("Platesolving.CenterAfterDriftTrigger", {"DistanceArcMinutes": 10.0, "AfterExposures": 5},
     "not_carried"),
    ("MeridianFlip.MeridianFlipTrigger", {}, "engine_does_it")])
def test_each_trigger_without_a_node_is_named(cls, extra, code):
    result = run(sequence([dso("M31", SIMPLE, trigs=[trig(cls, **extra)])]))
    assert [(w["code"]) for w in result.warnings
            if w["type"].endswith(cls.split(".")[-1])] == [code]


def test_a_meridian_flip_in_the_file_removes_the_added_flip_warning():
    flip = trig("MeridianFlip.MeridianFlipTrigger")
    assert not warns(run(sequence([dso("M31", SIMPLE, trigs=[flip])])), "meridian_flip_added")
    assert warns(run(lane(SIMPLE)), "meridian_flip_added")


def test_the_dither_cadence_is_the_most_common_and_disagreement_is_said():
    def dith(n):
        return trig("Guider.DitherAfterExposures", AfterExposures=n)
    result = run(sequence([dso("A", SIMPLE, trigs=[dith(3)]),
                           dso("B", SIMPLE, trigs=[dith(3)], ra=(1, 0, 0.0)),
                           dso("C", SIMPLE, trigs=[dith(7)], ra=(2, 0, 0.0))]))
    assert result.as_dict()["flow"]["graph"]["settings"]["quickDitherEvery"] == 3
    assert {n["params"]["dither"] for n in nodes_of(result, "guide")} == {3}
    assert any("Different dither cadences" in w["text"] for w in warns(result, "approximated"))


def test_a_file_that_guides_and_never_dithers_writes_a_cadence_of_zero():
    result = run(lane(SIMPLE))
    assert result.as_dict()["flow"]["graph"]["settings"]["quickDitherEvery"] == 0
    assert len(warns(result, "dither_cadence")) == 1
    unguided = run(lane([exposure_set("L", 3)]))
    assert "quickDitherEvery" not in unguided.as_dict()["flow"]["graph"]["settings"]


def test_autofocus_off_only_when_no_target_asks_and_added_when_some_do_not():
    none = run(lane([exposure_set("L", 3)]))
    assert none.as_dict()["flow"]["graph"]["settings"]["quickAutofocus"] is False
    assert warns(none, "autofocus_not_asked")
    mixed = run(sequence([dso("A", SIMPLE), dso("B", [exposure_set("L", 3)], ra=(1, 0, 0.0))]))
    assert "quickAutofocus" not in mixed.as_dict()["flow"]["graph"]["settings"]
    assert len(warns(mixed, "autofocus_added")) == 1
    triggered = run(sequence([dso("A", [exposure_set("L", 3)], trigs=[_hfr(10.0)])]))
    assert "quickAutofocus" not in triggered.as_dict()["flow"]["graph"]["settings"]


# ----------------------------------------------------------------- mosaics


def _fixture_doc(name="mosaic_2x2_pa30") -> dict:
    return json.loads((FIXTURES / f"{name}.nina.json").read_text("utf-8"))


def _panels(doc) -> list[dict]:
    return doc["Items"]["$values"][1]["Items"]["$values"]


def _targets(result) -> list[dict]:
    return [n["params"] for n in nodes_of(result, "target")]


def test_a_framing_assistant_grid_is_one_target_with_rows_and_columns():
    (p,) = _targets(import_nina(text(_fixture_doc()), optics=OPTICS))
    assert (p["rows"], p["cols"], p["name"], p["order"]) == (2, 2, "M31", "Grid order")
    assert (p["angle"], p["rotation"]) == ("Rotate to PA", 330.0)
    assert (p["overlap"], p["fovX"], p["fovY"], p["fovFrom"]) == (
        20, 2.0, 1.33, "supplied with the import")
    assert "skip" not in p


def test_nina_panel_numbers_are_never_read_as_columns():
    """NINA's panel 2 lies west of panel 1 at angle 0, so the grid is found
    from the centres: at position angle 30 NINA's panels 1 to 4 are AstroDeck's
    1-2, 1-1, 2-2 and 2-1 (design 5)."""
    result = import_nina(text(_fixture_doc()), optics=OPTICS)
    (w,) = warns(result, "panels_renumbered")
    assert "1 is 1-2, 2 is 1-1, 3 is 2-2, 4 is 2-1" in w["text"]


def test_a_missing_cell_is_a_skip():
    doc = _fixture_doc()
    del _panels(doc)[3]
    (p,) = _targets(import_nina(text(doc), optics=OPTICS))
    assert (p["rows"], p["cols"], p["skip"]) == (2, 2, "2-1")


def test_a_grid_with_no_camera_field_says_to_frame_the_block():
    result = import_nina(text(_fixture_doc()))
    (p,) = _targets(result)
    assert "fovX" not in p and "overlap" not in p
    assert warns(result, "frame_this_block")


def test_a_camera_that_is_not_the_one_framed_for_is_said():
    result = import_nina(text(_fixture_doc()), optics={"fov_x_deg": 2.0, "fov_y_deg": 2.4})
    assert warns(result, "overlap_mismatch")
    assert _targets(result)[0]["overlap"] == 20


def test_panels_off_their_cells_import_as_separate_targets_with_the_reason():
    doc = _fixture_doc()
    target = _panels(doc)[3]["Target"]["InputCoordinates"]
    target["RASeconds"] += 15.0      # about 2.8 arcmin: past the 2 percent tolerance
    result = import_nina(text(doc), optics=OPTICS)
    assert len(_targets(result)) == 4
    (w,) = warns(result, "mosaic_not_a_grid")
    assert "separate targets" in w["text"] and "arcmin" in w["text"]


def test_renamed_panels_import_separately_the_conservative_way():
    doc = _fixture_doc()
    _panels(doc)[2]["Target"]["TargetName"] = "Core"
    result = import_nina(text(doc), optics=OPTICS)
    assert len(_targets(result)) == 4
    assert any("numbering is broken" in w["text"] for w in warns(result, "mosaic_not_a_grid"))


def test_panels_whose_steps_differ_are_not_one_block():
    doc = _fixture_doc()
    _panels(doc)[1]["Items"]["$values"][3]["Items"]["$values"][1]["ExposureTime"] = 60.0
    result = import_nina(text(doc), optics=OPTICS)
    assert len(_targets(result)) == 4
    assert any("not identical" in w["text"] for w in warns(result, "mosaic_not_a_grid"))


def test_preserved_alignment_drift_is_one_grid_and_a_wide_spread_is_not():
    doc = _fixture_doc()
    for p, pa in zip(_panels(doc), (30.0, 31.0, 32.0, 31.0)):
        p["Target"]["PositionAngle"] = pa
    result = import_nina(text(doc), optics=OPTICS)
    assert len(_targets(result)) == 1 and warns(result, "angles_differ")
    for p, pa in zip(_panels(doc), (30.0, 40.0, 30.0, 30.0)):
        p["Target"]["PositionAngle"] = pa
    assert len(_targets(import_nina(text(doc), optics=OPTICS))) == 4


def test_a_grid_that_wraps_across_zero_hours_still_fits():
    cells = nina_mosaic.grid_from_centres([
        nina_mosaic.Panel(23.99, 10.0, 0.0), nina_mosaic.Panel(0.01, 10.0, 0.0)], (0.35, 0.35))
    assert (cells.rows, cells.cols) == (1, 2) and cells.skip == []


def test_two_panels_in_one_place_are_not_a_grid():
    with pytest.raises(nina_mosaic.NotAGrid):
        nina_mosaic.grid_from_centres([nina_mosaic.Panel(1.0, 10.0, 0.0)] * 2)


# ----------------------------------------------------------------- refusals


@pytest.mark.parametrize("raw, code", [
    ("not json at all", "not_nina"),
    ("[1, 2]", "not_nina"),
    ('{"$type": "Something.Else, X"}', "not_nina"),
    ('{"hello": 1}', "not_nina"),
])
def test_a_file_that_is_not_a_nina_sequence_is_refused(raw, code):
    with pytest.raises(NinaImportError) as e:
        import_nina(raw)
    assert e.value.code == code


def test_an_oversize_file_is_refused_before_it_is_parsed():
    with pytest.raises(NinaImportError) as e:
        import_nina(" " * (nina_import.MAX_TEXT_BYTES + 1))
    assert e.value.code == "too_large"


def test_a_file_nested_too_deep_is_refused():
    deep = {"$type": "NINA.Sequencer.Container.SequentialContainer, X"}
    cur = deep
    for _ in range(nina_import.MAX_DEPTH + 5):
        cur["x"] = {}
        cur = cur["x"]
    with pytest.raises(NinaImportError) as e:
        import_nina(json.dumps(deep))
    assert e.value.code == "too_deep"


def test_a_reference_that_names_no_object_is_refused():
    root = lane(SIMPLE)
    root["Items"]["$values"][1]["Target"] = {"$ref": "does-not-exist"}
    with pytest.raises(NinaImportError) as e:
        run(root)
    assert e.value.code == "bad_reference"


def test_a_file_with_no_target_is_refused():
    with pytest.raises(NinaImportError) as e:
        run(sequence([], start=[item("Camera.CoolCamera")]))
    assert e.value.code == "no_targets"
    template = container("SequentialContainer", [item("Camera.CoolCamera")], name="Startup")
    with pytest.raises(NinaImportError) as e:
        run(template)
    assert e.value.code == "no_targets"


def test_a_flow_past_the_node_cap_is_refused():
    takes = []
    for i in range(nina_import.MAX_NODES + 5):
        takes += [switch("L"), take(exp=float(i + 1))]
    with pytest.raises(NinaImportError) as e:
        run(lane(takes))
    assert e.value.code == "too_many_nodes"


def test_a_saved_target_and_a_template_are_read_like_a_sequence():
    saved = dso("M42", SIMPLE, ra=(5, 35, 17.3), dec=(5, 23, 28.0), neg=True)
    assert [n["params"]["name"] for n in nodes_of(run(saved), "target")] == ["M42"]
    template = container("SequentialContainer", [dso("M42", SIMPLE)], name="Tpl")
    assert run(template).flow.name == "Tpl"


# ----------------------------------------------------------- unknown types


def test_an_unknown_container_is_dropped_with_its_children_unread():
    plugin = {"$id": "p1", "$type": "Example.Plugin.Container, Example", "Name": "X",
              "Items": _list([dso("Hidden", []), item("Telescope.ParkScope")])}
    result = run(sequence([dso("M31", SIMPLE)], start=[plugin]))
    assert [n["params"]["name"] for n in nodes_of(result, "target")] == ["M31"]
    (w,) = warns(result, "unknown_type")
    assert "2 children" in w["text"] and w["type"] == "Example.Plugin.Container"


def test_an_unknown_condition_leaves_the_others_in_force():
    odd = {"$id": "c1", "$type": "Example.Plugin.WindCondition, Example", "Limit": 9}
    result = run(sequence([dso("M31", SIMPLE, conds=[odd, loop(1)])]))
    assert nodes_of(result, "capture")
    assert warns(result, "unknown_type")


# ----------------------------------------------------------------- privacy


def test_an_ignored_field_is_never_echoed():
    """A site field, an alt/az, a script path, the cached clock of a provider and
    an unknown object's property are each ignored, and no output holds them."""
    planted = ["PLANTED-91.2345", "PLANTED-SITE-LABEL", "PLANTED-AZ-181.5",
               "PLANTED-SCRIPT-PATH"]
    root = sequence([dso("M31", SIMPLE, Latitude=planted[0], SiteName=planted[1])],
                    start=[item("Telescope.SlewScopeToAltAz", Azimuth=planted[2],
                                Altitude=planted[2], Latitude=planted[0]),
                           _wait(prov="DuskProvider", Hours=3, Minutes=7, MinutesOffset=0,
                                 Longitude=planted[0])],
                    end=[item("Utility.ExternalScript", Script=planted[3])])
    root["Items"]["$values"][0]["Items"]["$values"].append(
        {"$id": "u9", "$type": "Example.Plugin.Thing, Example", "Elevation": planted[0]})
    result = json.dumps(run(root).as_dict())
    for needle in planted:
        assert needle not in result, needle


def test_the_fixtures_hold_no_site_field_and_import_without_one():
    for name in NAMES:
        raw = (FIXTURES / f"{name}.nina.json").read_text("utf-8").lower()
        assert not any(k in raw for k in ('"latitude"', '"longitude"', '"elevation"')), name


# ---------------------------------------------------------------- disabled


@pytest.mark.parametrize("mark", [{"Status": 5}, {"Status": "DISABLED"}, {"IsDisabled": True}])
def test_a_disabled_step_set_or_target_is_skipped_and_named(mark):
    """A step the author switched off in NINA must not run here: it is left out
    and one NOTE names it, for an item, a container and a whole target."""
    off_set = exposure_set("R", 9)
    off_set.update(mark)
    off_item = item("Autofocus.RunAutofocus", **mark)
    off_target = dso("M33", SIMPLE, ra=(1, 33, 50.9), **mark)
    result = run(sequence([dso("M31", [off_item, exposure_set("L", 4), off_set]), off_target]))
    assert [n["params"]["name"] for n in nodes_of(result, "target")] == ["M31"]
    assert [(c["params"]["filter"], c["params"]["count"])
            for c in nodes_of(result, "capture")] == [("L", 4)]
    assert not nodes_of(result, "autofocus")
    notes = warns(result, "disabled_skipped")
    assert sorted(w["type"].rsplit(".", 1)[-1] for w in notes) == [
        "DeepSkyObjectContainer", "RunAutofocus", "SequentialContainer"]
    assert all(w["level"] == "note" for w in notes)
