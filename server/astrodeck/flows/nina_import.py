# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""NINA Advanced Sequencer files as an AstroFlows graph (#766).

The design is ``docs/flows/nina-import.md`` and each section number below is
that document's. This module is PURE: text in, an unsaved flow and a list of
warnings out, with no I/O, no clock and no log line. It never saves, and it
never runs the doctor: the operator reviews the draft and saves it through the
ordinary ``POST /api/flows``, which does both.

Three rules run through it.

* NOTHING IS SILENT. Every dropped, approximated or unknown thing is one
  warning that names the NINA class. A NINA sequence is a program and a flow
  is a closed vocabulary (``nodes.py``), so most of the work is saying what did
  not carry over.
* AN IMPORT NEVER TURNS ON A BEHAVIOUR THE FILE DID NOT ASK FOR when the flow
  can say so: the window, the dither cadence and the autofocus choice are
  written explicitly.
* NO SITE DATA. A sequence needs no latitude or longitude, and this reads only
  the properties named below, so a site field, an alt/az, a hangle or a script
  path in a file is never read, quoted or echoed. Target coordinates are
  catalogue positions and are the point of the file.

Hostile input: the text is capped (``MAX_TEXT_BYTES``), the tree is capped in
depth, every ``$ref`` must name an ``$id``, and an object that is not a known
NINA class is never read beyond counting what it held.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

from ..catalog import panel_csv
from . import nina_mosaic
from .models import FlowEdge, FlowGraph, FlowNode, FlowRecord
from .nodes import QUICK_AUTOFOCUS, QUICK_DITHER_EVERY

# ---------------------------------------------------------------- limits

MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_DEPTH = 64
MAX_NODES = 400      # FlowGraph.nodes max_length
MAX_EDGES = 800      # FlowGraph.edges max_length
#: Objects the reader will visit before it gives up: a ``$ref`` that points
#: back into its own ancestry would otherwise recurse for ever.
MAX_VISITS = 60_000

TAGLINE = "Imported from a NINA sequence."
DEFAULT_NAME = "Imported NINA sequence"

# ------------------------------------------------------ the catalogue (9)

#: ``{code: level}``. CLOSED: ``test_nina_import`` reads the design's section 9
#: table and requires this to be it, row for row.
CODES: dict[str, str] = {
    "absorbed": "note", "converted": "note", "engine_does_it": "note",
    "annotations_dropped": "note", "progress_ignored": "note",
    "disabled_skipped": "note",
    "dither_cadence": "note", "autofocus_not_asked": "note",
    "autofocus_added": "note", "panels_renumbered": "note",
    "approximated": "warn", "not_carried": "warn",
    "cooling_not_carried": "warn", "calibration_not_carried": "warn",
    "script_not_run": "warn", "unknown_type": "warn",
    "meridian_flip_added": "warn", "filter_missing": "warn",
    "half_turn": "warn", "angles_differ": "warn", "overlap_mismatch": "warn",
    "frame_this_block": "warn", "mosaic_not_a_grid": "warn",
}

#: Refusals, as the ``code`` of a 422.
REFUSALS = ("not_nina", "too_large", "too_deep", "too_many_nodes",
            "bad_reference", "bad_coordinates", "no_targets", "unbounded_repeat")


class NinaImportError(ValueError):
    """A file the import refuses; ``code`` is one of ``REFUSALS``."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Warn:
    code: str
    text: str
    type: str = ""
    path: str = ""
    count: int = 1

    @property
    def level(self) -> str:
        return CODES[self.code]

    def as_dict(self) -> dict:
        text = self.text if self.count == 1 else f"{self.text} ({self.count} times)"
        return {"code": self.code, "level": self.level, "type": self.type,
                "path": self.path, "text": text}


@dataclass
class NinaImport:
    flow: FlowRecord
    warnings: list[dict]
    summary: dict

    def as_dict(self) -> dict:
        return {"flow": self.flow.model_dump(by_alias=True, mode="json"),
                "warnings": self.warnings, "summary": self.summary}


# ----------------------------------------------------------- the file tree

NINA_NS = "NINA.Sequencer."
_CONTAINER_NS = NINA_NS + "Container."
_SAFE_TYPE = re.compile(r"[^A-Za-z0-9_.`+<>-]")
_SITE_FREE_TEXT = re.compile(r"[\x00-\x1f\x7f]")


def _cls(obj) -> str:
    """The class a ``$type`` names, assembly removed ("A.B.C, Asm" -> "A.B.C").
    Cleaned to class-name characters, because it is quoted in warnings."""
    t = obj.get("$type") if isinstance(obj, dict) else None
    if not isinstance(t, str):
        return ""
    return _SAFE_TYPE.sub("", t.split(",", 1)[0].strip())[:160]


def _short(cls: str) -> str:
    return cls.rsplit(".", 1)[-1]


def _clean(value, limit: int = 80) -> str:
    text = _SITE_FREE_TEXT.sub(" ", value if isinstance(value, str) else "")
    return " ".join(text.split())[:limit]


def _num(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _whole(value) -> int | None:
    n = _num(value)
    return None if n is None else int(round(n))


#: ``SequenceEntityStatus.DISABLED`` as the integer NINA serialises (no string
#: converter is applied to enums, design 2); the name is accepted too, and a
#: boolean ``IsDisabled`` / ``Disabled``, so a file from a build that writes the
#: state another way is still skipped rather than imported as a live step.
_STATUS_DISABLED = 5


def _is_disabled(obj: dict) -> bool:
    status = obj.get("Status")
    if isinstance(status, str) and status.strip().upper() == "DISABLED":
        return True
    if isinstance(status, int) and not isinstance(status, bool) \
            and status == _STATUS_DISABLED:
        return True
    return obj.get("IsDisabled") is True or obj.get("Disabled") is True


def _plain(x: float):
    """A float as an int when it is whole (120.0 -> 120), as a flow stores it."""
    return int(x) if float(x).is_integer() else x


def load_tree(text: str) -> tuple[dict, dict[str, dict]]:
    """``(root, ids)``: the parsed file and its ``$id`` table (design 2).

    Refuses a file that is not NINA's, too large, nested too deep, or that has
    a ``$ref`` naming no ``$id``. ``Parent`` is never followed: the structure
    comes from nesting, and a ``Parent`` reference is a cycle by construction."""
    if not isinstance(text, str):
        raise NinaImportError("not_nina", "the file is not text")
    if len(text) > MAX_TEXT_BYTES or len(text.encode("utf-8", "replace")) > MAX_TEXT_BYTES:
        raise NinaImportError(
            "too_large", f"the file is larger than {MAX_TEXT_BYTES // (1024 * 1024)} "
                         f"MiB, which no sequence is")
    try:
        root = json.loads(text.lstrip("\ufeff"))
    except RecursionError:
        raise NinaImportError("too_deep", "the file is nested too deeply to be a "
                                          "NINA sequence") from None
    except ValueError:
        raise NinaImportError("not_nina", "the file is not JSON, so it is not a "
                                          "NINA sequence") from None
    if not isinstance(root, dict) or not _cls(root).startswith(_CONTAINER_NS):
        raise NinaImportError(
            "not_nina", "the file is JSON but its root is not a NINA sequencer "
                        "container: expected a sequence, a saved target or a template")
    ids: dict[str, dict] = {}
    refs: list[str] = []
    stack: list[tuple[object, int]] = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise NinaImportError("too_deep", f"the file is nested more than "
                                              f"{MAX_DEPTH} levels deep")
        if isinstance(node, dict):
            if isinstance(node.get("$id"), str):
                ids.setdefault(node["$id"], node)
            if isinstance(node.get("$ref"), str):
                refs.append(node["$ref"])
            for key, value in node.items():
                if key == "Parent":
                    continue
                if isinstance(value, (dict, list)):
                    stack.append((value, depth + 1))
        elif isinstance(node, list):
            for value in node:
                if isinstance(value, (dict, list)):
                    stack.append((value, depth + 1))
    dangling = [r for r in refs if r not in ids]
    if dangling:
        raise NinaImportError("bad_reference",
                              "a reference in the file names an object the file "
                              "does not hold")
    return root, ids


# -------------------------------------------------------- the class tables

_SEQ = NINA_NS + "SequenceItem."
#: Instruction short names that carry a mapping, read by the dispatch below.
_NOTE_ENGINE = {
    "WarmCamera": "every run parks the mount and warms the camera at the end of "
                  "the night, with or without this step.",
    "ParkScope": "every run parks the mount and warms the camera at the end of "
                 "the night, with or without this step.",
    "UnparkScope": "the run unparks the mount before its first slew.",
    "CloseDomeShutter": "the run closes the roof as the dome policy says.",
    "ParkDome": "the run closes the roof as the dome policy says.",
    "WaitUntilSafe": "every run polls the rig's safety monitor and holds or "
                     "aborts on its own.",
    "SolveAndSync": "the run syncs the mount from its own solves.",
    "StopGuiding": "guiding stops when the target ends.",
}
_NOT_CARRIED_ITEMS = (
    "FindHome", "SetTracking", "SlewScopeToAltAz", "MoveFocuserAbsolute",
    "MoveFocuserRelative", "MoveFocuserByTemperature", "SetSwitchValue",
    "DewHeater", "SetReadoutMode", "SetUSBLimit")
_DOME_NOT_CARRIED = (
    "SlewDomeAzimuth", "FindHomeDome", "SynchronizeDome",
    "EnableDomeSynchronization", "DisableDomeSynchronization")
_CALIBRATION_ITEMS = ("OpenCover", "CloseCover", "ToggleLight", "SetBrightness")
_WAIT_ITEMS = ("WaitForTime", "WaitForSunAltitude", "WaitForAltitude",
               "WaitUntilAboveHorizon", "WaitForMoonAltitude", "WaitForTimeSpan")
_TARGET_ITEMS = ("Center", "SlewScopeToRaDec", "CenterAndRotate", "SolveAndRotate",
                 "RunAutofocus", "StartGuiding", "Dither", "SwitchFilter",
                 "TakeExposure", "TakeSubframeExposure")
_EXPOSURE_CONTAINERS = ("SequentialContainer", "ParallelContainer", "SmartExposure",
                        "TakeManyExposures")
_CALIBRATION_CONTAINERS = ("TrainedFlatExposure", "TrainedDarkFlatExposure")
KNOWN_ITEMS = frozenset(
    set(_NOTE_ENGINE) | set(_NOT_CARRIED_ITEMS) | set(_DOME_NOT_CARRIED)
    | set(_CALIBRATION_ITEMS) | set(_WAIT_ITEMS) | set(_TARGET_ITEMS)
    | {"CoolCamera", "MoveRotatorMechanical", "OpenDomeShutter", "Annotation",
       "MessageBox", "ExternalScript"})
KNOWN_CONTAINERS = frozenset(
    set(_EXPOSURE_CONTAINERS) | set(_CALIBRATION_CONTAINERS)
    | {"DeepSkyObjectContainer", "SequenceRootContainer", "StartAreaContainer",
       "TargetAreaContainer", "EndAreaContainer"})
KNOWN_CONDITIONS = frozenset({
    "LoopCondition", "TimeCondition", "TimeSpanCondition", "AltitudeCondition",
    "AboveHorizonCondition", "MoonAltitudeCondition", "MoonIlluminationCondition",
    "SafetyMonitorCondition", "LoopWhileUnsafe"})
KNOWN_TRIGGERS = frozenset({
    "AutofocusAfterHFRIncreaseTrigger", "AutofocusAfterExposures",
    "AutofocusAfterTimeTrigger", "AutofocusAfterFilterChange",
    "AutofocusAfterTemperatureChangeTrigger", "DitherAfterExposures",
    "RestoreGuiding", "MeridianFlipTrigger", "CenterAfterDriftTrigger",
    "SynchronizeDomeTrigger"})

#: Sun altitudes the DUSK WINDOW offers, and what each is called there.
_SUN_WINDOWS = ((-18.0, "Astro dusk"), (-12.0, "Nautical dusk"), (-6.0, "Civil dusk"))
#: Comparator numbers (``ComparisonOperatorEnum``): the integers the file holds.
_CMP_LT, _CMP_LE, _CMP_GT, _CMP_GE = 1, 2, 3, 4

#: Output port a stage hands the run cursor on by.
_STAGE_OUT = {"autofocus": "focused", "guide": "guiding", "capture": "complete",
              "cycle": "complete"}


# ----------------------------------------------------- the reader's records

@dataclass
class _Stage:
    kind: str                 # autofocus | guide | capture | cycle
    params: dict
    frames: int = 0           # per panel
    bare: bool = False        # a bare SwitchFilter + TakeExposure pair (mergeable)


@dataclass
class _Target:
    name: str
    ra_h: float
    dec: float
    path: str
    stages: list[_Stage] = field(default_factory=list)
    rotation: float | None = None       # AstroDeck rotation, the file's angle
    wants_angle: bool = False           # a CenterAndRotate / SolveAndRotate
    filter: str | None = None           # the last SwitchFilter in the lane
    has_af: bool = False
    has_guide: bool = False
    max_time: int | None = None         # minutes, from a TimeSpanCondition
    time_cond: dict | None = None       # the file's own clock end
    grid: nina_mosaic.Grid | None = None
    panels: int = 1
    #: ``(fov_x_deg, fov_y_deg, text)`` of the camera field the request carried.
    optics: tuple[float, float, str] | None = None

    def params(self) -> dict:
        pc = panel_csv
        out: dict = {"name": self.name,
                     "ra": pc.node_ra(self.ra_h), "dec": pc.node_dec(self.dec)}
        if self.grid is not None:
            g = self.grid
            out.update(rows=g.rows, cols=g.cols)
            if g.skip:
                out["skip"] = pc.cells_text(g.skip)
            if self.optics is not None and g.overlap_pct is not None:
                out.update(overlap=_plain(g.overlap_pct), fovX=self.optics[0],
                           fovY=self.optics[1], fovFrom=self.optics[2])
        if self.wants_angle or self.grid is not None:
            out["angle"] = "Rotate to PA" if self.wants_angle else "Camera fixed at PA"
            out["rotation"] = self.rotation if self.rotation is not None else 0.0
        if self.max_time:
            out["maxTime"] = self.max_time
        if self.grid is not None:
            out["order"] = "Grid order"
        return out


def _minutes(hh: int, mm: int) -> int:
    return hh * 60 + mm


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


# ------------------------------------------------------------- the importer

class _Importer:
    def __init__(self, ids: dict[str, dict], optics):
        self.ids = ids
        self.optics = optics
        self.warns: list[Warn] = []
        self._seen: dict[tuple, Warn] = {}
        self.path: list[str] = []
        self.visits = 0
        self.targets: list[_Target] = []
        # the window
        self.start: tuple | None = None          # ("sun", name, offset) | ("clock", mins)
        self.stop: tuple | None = None           # ("clock", mins) | ("dawn",)
        self.min_alt: float | None = None
        self.flow_time_cond: dict | None = None  # a clock end on a group or area
        self.wants_dome = False
        # file-wide facts
        self.has_flip = False
        self.af_trigger = False
        self.cadences: list[int] = []
        self.hfr: list[float] = []
        self.annotations = 0
        self.area = "targets"

    # ---- plumbing

    def warn(self, code: str, text: str, typ: str = "") -> None:
        if code not in CODES:
            raise AssertionError(f"unknown warning code {code!r}")
        key = (code, typ, text)
        seen = self._seen.get(key)
        if seen is not None:
            seen.count += 1
            return
        w = Warn(code, text, typ, " / ".join(self.path))
        self._seen[key] = w
        self.warns.append(w)

    def deref(self, value):
        self.visits += 1
        if self.visits > MAX_VISITS:
            raise NinaImportError("too_deep", "the file holds more objects than "
                                              "any sequence does")
        if isinstance(value, dict) and "$ref" in value and "$id" not in value:
            return self.ids.get(value["$ref"])
        return value

    def values(self, container, key: str, report: bool = True) -> list[dict]:
        """The objects of ``container[key]``, a Newtonsoft list or a plain one.
        A DISABLED step, container, condition or trigger is left out and named
        in one note; ``report=False`` leaves it out silently (counting and
        scanning code that reads no step)."""
        raw = self.deref(container.get(key)) if isinstance(container, dict) else None
        if isinstance(raw, dict):
            raw = raw.get("$values")
        if not isinstance(raw, list):
            return []
        out = []
        for entry in raw:
            entry = self.deref(entry)
            if isinstance(entry, dict):
                if _is_disabled(entry):
                    if report:
                        cls = _cls(entry) or "(no type)"
                        self.warn("disabled_skipped",
                                  f"{_short(cls)}: disabled in NINA, so it was "
                                  f"not imported.", cls)
                    continue
                out.append(entry)
        return out

    def child(self, obj, key: str) -> dict:
        got = self.deref(obj.get(key)) if isinstance(obj, dict) else None
        return got if isinstance(got, dict) else {}

    def count_children(self, obj, depth: int = 0) -> int:
        """How many objects an unknown object held under its ``Items`` and
        ``TriggerRunner``, counted without reading any of their properties."""
        if depth > 12:
            return 0
        n = 0
        for key in ("Items", "TriggerRunner"):
            holder = obj.get(key)
            holder = self.deref(holder)
            if key == "TriggerRunner" and isinstance(holder, dict):
                n += 1 + self.count_children(holder, depth + 1)
                continue
            for entry in self.values(obj, key, report=False):
                n += 1 + self.count_children(entry, depth + 1)
        return n

    def unknown(self, obj: dict, what: str = "") -> None:
        cls = _cls(obj) or "(no type)"
        n = self.count_children(obj)
        self.warn("unknown_type",
                  f"{cls}: unknown to AstroDeck (a plugin, or a NINA type this "
                  f"importer has no row for). It and its {n} children were dropped.",
                  cls)

    def known(self, cls: str, table) -> bool:
        return cls.startswith(NINA_NS) and _short(cls) in table

    # ---- coordinates

    def coords(self, holder: dict, key: str = "InputCoordinates") -> tuple[float, float]:
        c = self.child(holder, key)
        h, m, s = _num(c.get("RAHours")), _num(c.get("RAMinutes")), _num(c.get("RASeconds"))
        dd, dm, ds = (_num(c.get("DecDegrees")), _num(c.get("DecMinutes")),
                      _num(c.get("DecSeconds")))
        neg = c.get("NegativeDec")
        if None in (h, m, s, dd, dm, ds) or not isinstance(neg, (bool, type(None))):
            raise NinaImportError("bad_coordinates",
                                  "a target has coordinates that are missing or not numbers")
        if not (0 <= h <= 24 and 0 <= m < 60 and 0 <= s < 60 and 0 <= dm < 60
                and 0 <= ds < 60 and abs(dd) <= 90):
            raise NinaImportError("bad_coordinates",
                                  "a target has coordinates outside the sky's range")
        ra = h + m / 60.0 + s / 3600.0
        dec = abs(dd) + dm / 60.0 + ds / 3600.0
        if ra >= 24.0 + 1e-9 or dec > 90.0 + 1e-9:
            raise NinaImportError("bad_coordinates",
                                  "a target has coordinates outside the sky's range")
        if bool(neg) or dd < 0:
            dec = -dec
        return ra % 24.0, dec

    def pos_angle(self, target_obj: dict) -> float | None:
        """AstroDeck's rotation for a target's angle (design 6): the file's
        ``PositionAngle`` is east of north, so ``rotation = -PA``; the legacy
        ``Rotation`` is already AstroDeck's."""
        pa = _num(target_obj.get("PositionAngle"))
        if pa is not None:
            return panel_csv.rotation_from_pa_east(pa)
        rot = _num(target_obj.get("Rotation"))
        if rot is not None:
            return panel_csv.turn_deg(rot)
        return None

    # ---- the walk

    def run_root(self, root: dict) -> str:
        short = _short(_cls(root))
        name = _clean(root.get("Name"))
        if short == "SequenceRootContainer":
            self.read_conditions(root, None, flow_scope=True)
            self.read_triggers(root)
            for area in self.values(root, "Items"):
                a = _short(_cls(area))
                self.area = {"StartAreaContainer": "start",
                             "EndAreaContainer": "end"}.get(a, "targets")
                if a in ("StartAreaContainer", "TargetAreaContainer", "EndAreaContainer"):
                    self.path = [_clean(area.get("Name")) or a.replace("AreaContainer", "")]
                    self.read_conditions(area, None, flow_scope=True)
                    self.read_triggers(area)
                    self.read_items(self.values(area, "Items"))
                else:
                    self.path = []
                    self.read_items([area])
        elif short == "DeepSkyObjectContainer":
            self.area = "targets"
            self.read_items([root])
        else:
            self.area = "targets"
            self.read_conditions(root, None, flow_scope=True)
            self.read_triggers(root)
            self.read_items(self.values(root, "Items"))
        if short == "DeepSkyObjectContainer" and self.targets:
            name = name or self.targets[0].name
        return name

    def read_items(self, items: list[dict]) -> None:
        """Items at area level: targets, groups of targets, setup steps."""
        dsos = [i for i in items if _short(_cls(i)) == "DeepSkyObjectContainer"
                and _cls(i).startswith(NINA_NS)]
        names = [_clean(self.child(d, "Target").get("TargetName")
                        or d.get("Name")) for d in dsos]
        consumed: set[int] = set()
        for item in items:
            cls = _cls(item)
            short = _short(cls)
            if id(item) in consumed:
                continue
            if short == "DeepSkyObjectContainer" and cls.startswith(NINA_NS):
                k = next(i for i, d in enumerate(dsos) if d is item)
                run = nina_mosaic.numbered_run(names, k)
                if run and nina_mosaic.broken_after(names, k, run):
                    self.warn("mosaic_not_a_grid",
                              f"Panel-like containers ({_clean(names[k], 40)} and "
                              f"the {run - 1} after it) import as separate "
                              f"targets: the numbering is broken after panel "
                              f"{run}.")
                    run = 0
                if run and self.read_mosaic(dsos[k:k + run], names[k:k + run]):
                    consumed.update(id(d) for d in dsos[k:k + run])
                else:
                    self.read_target([item])
                continue
            if not self.known(cls, KNOWN_CONTAINERS | KNOWN_ITEMS):
                self.unknown(item)
            elif short in ("SequentialContainer", "ParallelContainer"):
                self.read_group(item)
            elif short in _CALIBRATION_CONTAINERS:
                self.calibration(item, cls)
            elif short in ("SmartExposure", "TakeManyExposures"):
                self.warn("not_carried", f"{short}: an exposure set outside a "
                                         f"target has no target to shoot.", cls)
            elif short in ("StartAreaContainer", "TargetAreaContainer",
                           "EndAreaContainer", "SequenceRootContainer"):
                self.unknown(item)
            else:
                self.instruction(item, None, 1)

    def read_group(self, item: dict) -> None:
        """A container above the targets: transparent, and its conditions and
        triggers apply to each target inside it (design 4.1)."""
        cls = _cls(item)
        name = _clean(item.get("Name"))
        if _short(cls) == "ParallelContainer" and self.holds(item, (
                "TakeExposure", "SlewScopeToRaDec", "Center", "StartGuiding")):
            self.warn("approximated",
                      "ParallelContainer: its items ran at the same time in NINA "
                      "and run one after another here.", cls)
        if name:
            self.path.append(name)
        self.read_conditions(item, None, flow_scope=True)
        self.read_triggers(item)
        self.read_items(self.values(item, "Items"))
        if name:
            self.path.pop()

    def holds(self, obj: dict, shorts: tuple[str, ...], depth: int = 0) -> bool:
        if depth > 16:
            return False
        for entry in self.values(obj, "Items", report=False):
            if _short(_cls(entry)) in shorts or self.holds(entry, shorts, depth + 1):
                return True
        return False

    def calibration(self, item: dict, cls: str) -> None:
        self.warn("calibration_not_carried",
                  f"{_short(cls)}: flats and darks are the CALIBRATION QUEUE's in "
                  f"AstroDeck and were not imported.", cls)

    # ---- one target

    def read_target(self, containers: list[dict], grid=None,
                    names: list[str] | None = None) -> None:
        item = containers[0]
        tobj = self.child(item, "Target")
        name = (_clean(tobj.get("TargetName")) or _clean(item.get("Name"))
                or f"Target {len(self.targets) + 1}")
        ra, dec = self.coords(tobj)
        t = _Target(name=name, ra_h=ra, dec=dec, path="")
        t.rotation = self.pos_angle(tobj)
        self.path.append(name)
        t.path = " / ".join(self.path)
        mult = self.read_conditions(item, t)
        self.read_triggers(item)
        self.read_lane(self.values(item, "Items"), t, mult, tobj)
        if mult > 1 and len(t.stages) > 1:
            self.warn("approximated",
                      f"A loop of {mult} passes over {len(t.stages)} sets was "
                      f"flattened: counts multiplied, interleaving lost.",
                      _cls(item))
        if not any(s.kind in ("capture", "cycle") for s in t.stages):
            self.warn("not_carried",
                      "DeepSkyObjectContainer: holds no exposure the importer could "
                      "carry, so the target has no capture stage.", _cls(item))
        self.path.pop()
        self.targets.append(t)
        if grid is not None:
            self.finish_mosaic(t, grid, names or [])
        elif t.wants_angle and t.rotation is not None:
            self.half_turn(t.rotation, _cls(item))

    def half_turn(self, rotation: float, cls: str) -> None:
        pa = panel_csv.pa_east_from_rotation(rotation)
        if 90.0 < pa < 270.0:
            self.warn("half_turn", panel_csv.HALF_TURN_WARNING.format(
                pa=f"{pa:g}", rotation=f"{rotation:g}"), cls)

    def read_lane(self, items: list[dict], t: _Target, mult: int, tobj: dict,
                  loop_takes: int = 0) -> None:
        for item in items:
            cls = _cls(item)
            short = _short(cls)
            if short in _EXPOSURE_CONTAINERS and cls.startswith(NINA_NS):
                self.read_container(item, t, mult)
            elif short in _CALIBRATION_CONTAINERS and cls.startswith(NINA_NS):
                self.calibration(item, cls)
            elif short in ("DeepSkyObjectContainer", "UnknownSequenceContainer") \
                    or not self.known(cls, KNOWN_ITEMS | KNOWN_CONTAINERS):
                self.unknown(item)
            else:
                self.instruction(item, t, mult, loop_takes, tobj)

    def read_container(self, item: dict, t: _Target, mult: int) -> None:
        cls = _cls(item)
        children = self.values(item, "Items")
        self.read_triggers(item)
        ok, body, dithers, odd = self.classify_set(children)
        conds = self.values(item, "Conditions")
        loops = [c for c in conds if _short(_cls(c)) == "LoopCondition"
                 and _cls(c).startswith(NINA_NS)]
        iterations = _whole(loops[0].get("Iterations")) if loops else None
        if iterations is not None and iterations < 1:
            iterations = 1
        timed = [c for c in conds if _short(_cls(c)) in ("TimeCondition", "TimeSpanCondition")
                 and _cls(c).startswith(NINA_NS)]
        if ok and body:
            if timed and not loops:
                raise NinaImportError(
                    "unbounded_repeat",
                    f"A set repeats until a time with no frame count "
                    f"({_short(cls)}). Give the set a count in NINA, or add its "
                    f"frames in AstroFlows.")
            for c in timed:
                self.warn("not_carried",
                          f"{_short(_cls(c))} on an exposure set: AstroDeck bounds "
                          f"a set by its count only.", _cls(c))
            for c in conds:
                if c not in loops and c not in timed:
                    self.read_condition(c, t)
            for o in odd:
                self.unknown(o)
            self.emit_set(item, t, body, dithers, (iterations or 1) * mult)
            return
        # Not a plain exposure set: transparent, with the loop multiplied in.
        n = iterations or 1
        before = len(t.stages)
        for c in conds:
            if c not in loops:
                self.read_condition(c, t)
        takes = sum(1 for c in children if _short(_cls(c)) == "TakeExposure")
        self.read_lane(children, t, n * mult, {}, loop_takes=takes)
        added = len(t.stages) - before
        if n > 1 and added > 1:
            self.warn("approximated",
                      f"A loop of {n} passes over {added} sets was flattened: "
                      f"counts multiplied, interleaving lost.", cls)

    def classify_set(self, children: list[dict]):
        """``(ok, body, dithers, unknown)``: is this a plain set of
        SwitchFilter and TakeExposure steps (design 4.4)? Annotations and
        Dither steps are allowed and unknown steps leave the set recognised."""
        body, odd, dithers = [], [], 0
        for c in children:
            cls = _cls(c)
            short = _short(cls)
            if not cls.startswith(NINA_NS) or short not in (KNOWN_ITEMS | KNOWN_CONTAINERS):
                odd.append(c)
            elif short in ("Annotation", "MessageBox"):
                continue
            elif short == "Dither":
                dithers += 1
            elif short in ("SwitchFilter", "TakeExposure"):
                body.append(c)
            else:
                return False, [], 0, []
        return True, body, dithers, odd

    def take(self, item: dict) -> dict | None:
        """One TakeExposure as ``{exposure, gain, bin}`` or None when dropped."""
        cls = _cls(item)
        image = str(item.get("ImageType") or "LIGHT").upper()
        if image in ("DARK", "BIAS", "FLAT", "DARKFLAT"):
            self.calibration_item(cls, image)
            return None
        if image != "LIGHT":
            self.warn("not_carried", f"TakeExposure: a {_clean(image, 20)} frame "
                                     f"has no AstroFlows equivalent and was dropped.", cls)
            return None
        exposure = _num(item.get("ExposureTime"))
        if exposure is None or not 0 < exposure <= 3600:
            self.warn("not_carried", "TakeExposure: its exposure time is missing "
                                     "or out of range, so it was dropped.", cls)
            return None
        gain = _whole(item.get("Gain"))
        offset = _whole(item.get("Offset"))
        if offset is not None and offset >= 0:
            self.warn("not_carried", f"TakeExposure: camera offset {offset} is not "
                                     f"carried. The camera driver's offset applies.", cls)
        b = self.child(item, "Binning")
        bx, by = _whole(b.get("X")), _whole(b.get("Y"))
        bx = 1 if bx is None else bx
        if bx not in (1, 2, 4):
            near = min((1, 2, 4), key=lambda v: abs(v - bx))
            self.warn("approximated", f"TakeExposure: binning {bx} is not offered; "
                                      f"{near} is used.", cls)
            bx = near
        if by is not None and by != bx:
            self.warn("approximated", f"TakeExposure: binning {bx} by {by} is not "
                                      f"offered; {bx} by {bx} is used.", cls)
        return {"exposure": _plain(exposure),
                "gain": None if gain is None or gain < 0 else gain,
                "bin": str(bx)}

    def calibration_item(self, cls: str, image: str) -> None:
        self.warn("calibration_not_carried",
                  f"TakeExposure: {_clean(image, 20).lower()} frames are the "
                  f"CALIBRATION QUEUE's in AstroDeck and were not imported.", cls)

    def switch_filter(self, item: dict, t: _Target) -> None:
        name = _clean(self.child(item, "Filter").get("_name"), 40)
        if not name:
            self.warn("filter_missing",
                      "SwitchFilter names no filter. The exposure keeps the "
                      "CAPTURE LOOP default L.", _cls(item))
            t.filter = None
        else:
            t.filter = name

    def emit_set(self, item: dict, t: _Target, body: list[dict], dithers: int,
                 passes: int) -> None:
        cls = _cls(item)
        slots: list[dict] = []
        current = t.filter
        for step in body:
            if _short(_cls(step)) == "SwitchFilter":
                self.switch_filter(step, t)
                current = t.filter
                continue
            got = self.take(step)
            if got is None:
                continue
            got["filter"] = current
            slots.append(got)
        if not slots:
            return
        if dithers:
            self.cadences.append(len(slots))
        t.filter = current
        passes = max(1, passes)
        first = slots[0]
        if len(slots) == 1:
            self.add_capture(t, first, passes, bare=False)
            return
        names = [s["filter"] for s in slots]
        plain = all(n and not any(ch.isspace() for ch in n) and "," not in n
                    for n in names) and len(set(names)) == len(names)
        if not plain:
            self.warn("approximated",
                      "A set of several filters could not be written as a FILTER "
                      "CYCLE (a filter name with a space or a comma, a repeated "
                      "filter or a missing one): its slots are shot one filter "
                      "after another, interleaving lost.", cls)
            for s in slots:
                self.add_capture(t, s, passes, bare=False)
            return
        if any(s["gain"] != first["gain"] or s["bin"] != first["bin"] for s in slots):
            self.warn("approximated",
                      "FILTER CYCLE: gain and binning are one value for the whole "
                      "cycle; the first slot's are used.", cls)
        secs = []
        for s in slots:
            whole = max(1, int(round(s["exposure"])))
            if whole != s["exposure"]:
                self.warn("approximated",
                          "FILTER CYCLE: exposures are whole seconds; "
                          f"{s['exposure']:g} s became {whole} s.", cls)
            secs.append(whole)
        params = {"plan": ", ".join(f"{n} {sec}" for n, sec in zip(names, secs)),
                  "cycles": passes, "perCycle": 1, "bin": first["bin"]}
        if first["gain"] is not None:
            params["gain"] = first["gain"]
        t.stages.append(_Stage("cycle", params, frames=passes * len(slots)))

    def add_capture(self, t: _Target, slot: dict, count: int, bare: bool) -> None:
        last = t.stages[-1] if t.stages else None
        key = ("filter", "exposure", "gain", "bin")
        if (bare and last is not None and last.kind == "capture" and last.bare
                and all(last.params.get(k) == slot.get(k) for k in key
                        if slot.get(k) is not None)):
            last.params["count"] += count
            last.frames += count
            return
        params = {"exposure": slot["exposure"], "bin": slot["bin"],
                  "count": count, "goal": 0}
        if slot["gain"] is not None:
            params["gain"] = slot["gain"]
        if slot.get("filter"):
            params["filter"] = slot["filter"]
        elif slot.get("filter") is None:
            self.warn("filter_missing",
                      "A TakeExposure follows no SwitchFilter. It keeps the "
                      "CAPTURE LOOP default L.", "NINA.Sequencer.SequenceItem.Imaging.TakeExposure")
        t.stages.append(_Stage("capture", params, frames=count, bare=bare))

    # ---- instructions

    def instruction(self, item: dict, t: _Target | None, mult: int,
                    loop_takes: int = 0, tobj: dict | None = None) -> None:
        cls = _cls(item)
        short = _short(cls)
        if not self.known(cls, KNOWN_ITEMS):
            self.unknown(item)
            return
        if short in _NOTE_ENGINE:
            self.warn("engine_does_it", f"{short}: {_NOTE_ENGINE[short]}", cls)
        elif short == "CoolCamera":
            temp, dur = _num(item.get("Temperature")), _num(item.get("Duration"))
            tail = (f"cooling to {temp:g} C over {dur:g} min" if temp is not None
                    and dur is not None else "its cooling")
            self.warn("cooling_not_carried",
                      f"CoolCamera: {tail} is not carried. AstroDeck cools to the "
                      f"rig's own setpoint. Set Target C on the Capture tab so "
                      f"lights match your darks.", cls)
        elif short in _NOT_CARRIED_ITEMS:
            self.warn("not_carried", f"{short} has no AstroFlows equivalent and "
                                     f"was dropped.", cls)
        elif short == "MoveRotatorMechanical":
            self.warn("not_carried",
                      "MoveRotatorMechanical: AstroDeck turns the rotator to a sky "
                      "angle, not a mechanical one. Set the angle on the TARGET.", cls)
        elif short == "OpenDomeShutter":
            self.wants_dome = True
        elif short in _DOME_NOT_CARRIED:
            self.warn("not_carried", f"{short}: a bound dome follows the mount; "
                                     f"there is no step to say otherwise.", cls)
        elif short in _CALIBRATION_ITEMS:
            self.warn("calibration_not_carried",
                      f"{short}: flats and darks are the CALIBRATION QUEUE's in "
                      f"AstroDeck and were not imported.", cls)
        elif short in ("Annotation", "MessageBox"):
            self.annotations += 1
        elif short == "ExternalScript":
            self.warn("script_not_run", "ExternalScript: AstroDeck does not run "
                                        "scripts, and the script text was not copied.", cls)
        elif short in _WAIT_ITEMS:
            self.wait(item, short, cls, t)
        elif t is None:
            self.warn("not_carried", f"{short} sits outside any target and was "
                                     f"dropped.", cls)
        else:
            self.target_instruction(item, short, cls, t, mult, loop_takes, tobj or {})

    def target_instruction(self, item, short, cls, t, mult, loop_takes, tobj) -> None:
        if short in ("Center", "SlewScopeToRaDec"):
            self.warn("absorbed", f"{short}: the TARGET slews and centres before "
                                  f"its first frame.", cls)
            if item.get("Inherited") is False:
                own = self.child(item, "Coordinates")
                try:
                    ra, dec = self.coords({"InputCoordinates": own})
                except NinaImportError:
                    ra = dec = None
                if ra is None or self.apart(t, ra, dec) > 1.0:
                    self.warn("not_carried", f"{short}: AstroDeck centres on the "
                                             f"target's coordinates only.", cls)
        elif short in ("CenterAndRotate", "SolveAndRotate"):
            t.wants_angle = True
            own = self.pos_angle(item) if item.get("Inherited") is False else None
            if own is not None:
                t.rotation = own
            rot = t.rotation if t.rotation is not None else 0.0
            self.warn("converted",
                      f"{short}: position angle "
                      f"{panel_csv.pa_east_from_rotation(rot):g} east of north "
                      f"became AstroDeck rotation {rot:g}.", cls)
        elif short == "RunAutofocus":
            if t.has_af or t.stages:
                self.warn("not_carried",
                          "RunAutofocus between sets: AstroDeck focuses at the "
                          "start of a target and when a rule asks. Add a CONDITION "
                          "and REFOCUS to refocus between sets.", cls)
            else:
                t.has_af = True
                t.stages.append(_Stage("autofocus", {}))
        elif short == "StartGuiding":
            if not t.has_guide:
                t.has_guide = True
                t.stages.append(_Stage("guide", {}))
        elif short == "Dither":
            if loop_takes or mult > 1:
                self.cadences.append(max(1, loop_takes))
            else:
                self.warn("not_carried", "Dither outside a loop has no cadence "
                                         "and was dropped.", cls)
        elif short == "SwitchFilter":
            self.switch_filter(item, t)
        elif short == "TakeExposure":
            slot = self.take(item)
            if slot is not None:
                slot["filter"] = t.filter
                self.add_capture(t, slot, mult, bare=True)
        elif short == "TakeSubframeExposure":
            self.warn("not_carried", "TakeSubframeExposure: AstroDeck shoots full "
                                     "frames.", cls)

    def apart(self, t: _Target, ra: float, dec: float) -> float:
        """Arcminutes between a step's own coordinates and the target's."""
        from ..catalog.framing import project
        xi, eta = project(ra, dec, t.ra_h, t.dec)
        return math.hypot(xi, eta) * 60.0

    # ---- waits and the window

    def provider(self, item: dict) -> str:
        p = self.child(item, "SelectedProvider")
        cls = _short(_cls(p)).lower() if p else "timeprovider"
        if cls in ("timeprovider", ""):
            return "time"
        if "sunset" in cls:
            return "sunset"
        if "dusk" in cls:
            return ("nautical" if "nautical" in cls
                    else "civil" if "civil" in cls else "astro")
        return "other"

    def hhmm(self, item: dict) -> int | None:
        h, m = _whole(item.get("Hours")), _whole(item.get("Minutes"))
        if h is None or m is None or not (0 <= h <= 23 and 0 <= m <= 59):
            return None
        return _minutes(h, m)

    def wait(self, item: dict, short: str, cls: str, t: _Target | None) -> None:
        data = self.child(item, "Data")
        offset, cmp_ = _num(data.get("Offset")), _whole(data.get("Comparator"))
        if short == "WaitForTime":
            kind = self.provider(item)
            mins = _whole(item.get("MinutesOffset")) or 0
            if not self.window_slot(short, cls, t):
                return
            if kind == "time":
                at = self.hhmm(item)
                if at is None:
                    self.warn("not_carried", "WaitForTime: its time is not a clock "
                                             "time of day.", cls)
                    return
                self.start = ("clock", at)
                self.warn("converted", f"WaitForTime: seconds were dropped; the "
                                       f"window opens at {_clock(at)}.", cls)
            elif kind in ("astro", "nautical", "civil"):
                name = {"astro": "Astro dusk", "nautical": "Nautical dusk",
                        "civil": "Civil dusk"}[kind]
                self.start = ("sun", name, mins)
                self.warn("converted", f"WaitForTime: the provider's cached clock "
                                       f"time was ignored; the window opens {mins} "
                                       f"minutes from {name.lower()}.", cls)
            elif kind == "sunset":
                self.start = ("sun", "Civil dusk", mins)
                self.warn("approximated", f"WaitForTime: sunset is about half an "
                                          f"hour before civil dusk; the window opens "
                                          f"{mins} minutes from civil dusk.", cls)
            else:
                self.warn("not_carried", "WaitForTime: a wait for a time after "
                                         "midnight has no start form.", cls)
        elif short == "WaitForSunAltitude":
            if cmp_ != _CMP_GT or offset is None:
                self.warn("not_carried", "WaitForSunAltitude: a wait for the Sun "
                                         "to rise has no start form.", cls)
                return
            if not self.window_slot(short, cls, t):
                return
            exact = next((n for v, n in _SUN_WINDOWS if abs(v - offset) < 0.5), None)
            if exact:
                self.start = ("sun", exact, 0)
                self.warn("converted", f"WaitForSunAltitude: the window opens at "
                                       f"{exact.lower()}.", cls)
            else:
                near = min(_SUN_WINDOWS, key=lambda s: abs(s[0] - offset))[1]
                self.start = ("sun", near, 0)
                self.warn("approximated", f"WaitForSunAltitude: the Sun at "
                                          f"{offset:g} degrees is not a window "
                                          f"AstroDeck offers; the nearest is "
                                          f"{near.lower()}.", cls)
        elif short in ("WaitForAltitude", "WaitUntilAboveHorizon"):
            above = short == "WaitUntilAboveHorizon" or cmp_ in (_CMP_GT, _CMP_GE)
            if offset is None or not above:
                self.warn("not_carried", f"{short} has no AstroFlows equivalent "
                                         f"and was dropped.", cls)
                return
            self.min_altitude(offset, cls, short)
        elif short == "WaitForTimeSpan":
            self.warn("not_carried", "WaitForTimeSpan: a plain delay has no node.", cls)
        else:   # WaitForMoonAltitude
            self.warn("not_carried", f"{short} has no AstroFlows equivalent and "
                                     f"was dropped.", cls)

    def window_slot(self, short: str, cls: str, t: _Target | None) -> bool:
        """May this wait become the window's start? One start, before any
        target (design 4.3)."""
        if self.start is not None or self.targets or t is not None \
                or self.area == "end":
            self.warn("not_carried", f"{short}: the window has one start.", cls)
            return False
        return True

    def min_altitude(self, x: float, cls: str, short: str) -> None:
        low = max(0.0, min(89.0, x))
        self.min_alt = low if self.min_alt is None else max(self.min_alt, low)
        extra = (" The custom horizon is not in the file." if short
                 == "AboveHorizonCondition" else "")
        self.warn("approximated",
                  f"{short}: carried as the window's minimum altitude of "
                  f"{_plain(low):g} degrees for every target. NINA applied it to "
                  f"one.{extra}", cls)

    # ---- conditions

    def read_conditions(self, container: dict, t: _Target | None,
                        flow_scope: bool = False) -> int:
        """The loop multiplier of a DSO container's conditions; the rest are
        read in place."""
        mult = 1
        for c in self.values(container, "Conditions"):
            got = self.read_condition(c, t, flow_scope)
            if got:
                mult *= got
        return mult

    def read_condition(self, c: dict, t: _Target | None, flow_scope: bool = False):
        cls = _cls(c)
        short = _short(cls)
        if not self.known(cls, KNOWN_CONDITIONS):
            self.unknown(c)
            return None
        data = self.child(c, "Data")
        if short == "LoopCondition":
            n = _whole(c.get("Iterations"))
            if t is None:
                self.warn("not_carried", "LoopCondition: repeating a group of "
                                         "targets has no node.", cls)
                return None
            return max(1, n or 1)
        if short in ("AltitudeCondition", "AboveHorizonCondition"):
            x = _num(data.get("Offset"))
            if x is None:
                self.warn("not_carried", f"{short} has no altitude and was "
                                         f"dropped.", cls)
            else:
                self.min_altitude(x, cls, short)
        elif short in ("MoonAltitudeCondition", "MoonIlluminationCondition"):
            self.warn("not_carried", f"{short} has no AstroFlows equivalent and "
                                     f"was dropped.", cls)
        elif short in ("SafetyMonitorCondition", "LoopWhileUnsafe"):
            self.warn("engine_does_it", f"{short}: every run polls the rig's "
                                        f"safety monitor and holds or aborts on "
                                        f"its own.", cls)
        elif short == "TimeSpanCondition":
            secs = sum((_num(c.get(k)) or 0.0) * f for k, f in
                       (("Hours", 3600), ("Minutes", 60), ("Seconds", 1)))
            if t is None or secs <= 0:
                self.warn("not_carried", "TimeSpanCondition: a time span on a "
                                         "group has no node.", cls)
            else:
                m = int(math.ceil(secs / 60.0))
                t.max_time = m if t.max_time is None else min(t.max_time, m)
                self.warn("converted", f"TimeSpanCondition: the target stops "
                                       f"after {m} minutes.", cls)
        elif short == "TimeCondition":
            kind = self.provider(c)
            cond: dict | None
            if kind == "time":
                at = self.hhmm(c)
                cond = None if at is None else {"kind": "clock", "at": at, "cls": cls}
            elif kind == "astro" or (kind == "other" and "dawn" in
                                     _short(_cls(self.child(c, "SelectedProvider"))).lower()):
                astro = _short(_cls(self.child(c, "SelectedProvider"))).lower() \
                    in ("dawnprovider", "astronomicaldawnprovider")
                cond = {"kind": "dawn", "astro": astro, "cls": cls}
            elif kind == "other" and "sunrise" in _short(_cls(self.child(
                    c, "SelectedProvider"))).lower():
                cond = {"kind": "dawn", "astro": False, "cls": cls}
            else:
                cond = None
            if cond is None:
                self.warn("not_carried", "TimeCondition: this provider has no end "
                                         "form.", cls)
            elif t is None:
                self.flow_time_cond = cond
            else:
                t.time_cond = cond
        return None

    # ---- triggers

    def read_triggers(self, container: dict) -> None:
        for trig in self.values(container, "Triggers"):
            cls = _cls(trig)
            short = _short(cls)
            if not self.known(cls, KNOWN_TRIGGERS):
                self.unknown(trig)
                continue
            if short == "AutofocusAfterHFRIncreaseTrigger":
                self.af_trigger = True
                amount, size = _num(trig.get("Amount")), _whole(trig.get("SampleSize"))
                if amount is None or amount <= 0:
                    self.warn("not_carried", f"{short}: an increase of "
                                             f"{'0' if amount is None else f'{amount:g}'} "
                                             f"percent is no rule.", cls)
                    continue
                threshold = min(5.0, round(1.0 + amount / 100.0, 4))
                self.hfr.append(threshold)
                low = (" A factor below 1.10 can fire on seeing alone."
                       if threshold < 1.10 else "")
                self.warn("approximated",
                          f"{short}: NINA fits a trend over the last "
                          f"{size if size else 'few'} frames against the best HFR "
                          f"since the last focus. AstroDeck compares each frame's "
                          f"HFR with the HFR at focus (factor {threshold:g}) and "
                          f"ignores the window.{low}", cls)
            elif short == "AutofocusAfterExposures":
                self.af_trigger = True
                n = _whole(trig.get("AfterExposures"))
                self.warn("not_carried", f"{short}: a refocus every "
                                         f"{n if n else 'n'} frames has no node. "
                                         f"AstroDeck refocuses at the start of a "
                                         f"target and on a rule.", cls)
            elif short == "AutofocusAfterTimeTrigger":
                self.af_trigger = True
                n = _num(trig.get("Amount"))
                self.warn("not_carried", f"{short}: a refocus every "
                                         f"{f'{n:g}' if n else 'n'} minutes has no "
                                         f"node. AstroDeck refocuses at the start of "
                                         f"a target and on a rule.", cls)
            elif short == "AutofocusAfterFilterChange":
                self.af_trigger = True
                self.warn("not_carried", f"{short}: AstroDeck does not refocus on "
                                         f"a filter change.", cls)
            elif short == "AutofocusAfterTemperatureChangeTrigger":
                self.af_trigger = True
                self.warn("engine_does_it", f"{short}: AstroDeck's temperature "
                                            f"refocus (refocus_on_temp_delta_c in "
                                            f"the rig's standards) is set on the "
                                            f"rig, not in the flow.", cls)
            elif short == "DitherAfterExposures":
                n = _whole(trig.get("AfterExposures"))
                if n is None or n < 1:
                    self.warn("not_carried", f"{short} has no frame count and was "
                                             f"dropped.", cls)
                else:
                    self.cadences.append(n)
                    self.warn("converted", f"{short}: dithering every {n} frames.", cls)
            elif short == "RestoreGuiding":
                self.warn("engine_does_it", f"{short}: the engine restarts guiding "
                                            f"itself when it is lost.", cls)
            elif short == "MeridianFlipTrigger":
                self.has_flip = True
                self.warn("engine_does_it", f"{short}: AstroDeck flips on its own; "
                                            f"the flip settings are in the NINA "
                                            f"profile, not in the file.", cls)
            elif short == "CenterAfterDriftTrigger":
                d, n = _num(trig.get("DistanceArcMinutes")), _whole(trig.get("AfterExposures"))
                self.warn("not_carried",
                          f"{short}: re-centring after "
                          f"{f'{d:g}' if d is not None else 'some'} arcminutes of "
                          f"drift every {n if n else 'n'} frames has no node. "
                          f"AstroDeck centres at a target's start and after a flip "
                          f"or a hold.", cls)
            else:   # SynchronizeDomeTrigger
                self.warn("not_carried", f"{short}: a bound dome follows the "
                                         f"mount; there is no step to say "
                                         f"otherwise.", cls)

    # ---- mosaics

    def read_mosaic(self, group: list[dict], names: list[str]) -> bool:
        """One TARGET with a grid from sibling panels, or False when they are
        not a grid (they then import one by one, with the reason)."""
        n = len(group)
        label = f"{n} panel-like containers ({_clean(names[0], 40)} to {_clean(names[-1], 40)})"
        try:
            tobjs = [self.child(g, "Target") for g in group]
            centres = [self.coords(t) for t in tobjs]
            panels = []
            for tobj, (ra, dec) in zip(tobjs, centres):
                rot = self.pos_angle(tobj)
                panels.append(nina_mosaic.Panel(ra, dec, 0.0 if rot is None else rot))
            sigs = {self.signature(g) for g in group}
            if len(sigs) != 1:
                raise nina_mosaic.NotAGrid("their steps are not identical")
            optics = None
            if self.optics is not None:
                optics = (self.optics["fov_x_deg"], self.optics["fov_y_deg"])
            grid = nina_mosaic.grid_from_centres(panels, optics)
        except nina_mosaic.NotAGrid as e:
            self.warn("mosaic_not_a_grid", f"{label} import as separate targets: {e}.")
            return False
        self.read_target(group[:1], grid=grid, names=names)
        return True

    def signature(self, container: dict, depth: int = 0) -> str:
        """The container's steps with names, coordinates and counters left out:
        what the framing assistant clones, and what must agree (design 5.3)."""
        skip = {"$id", "$ref", "Parent", "Name", "Target", "TargetName", "Coordinates",
                "InputCoordinates", "PositionAngle", "Rotation", "CompletedIterations",
                "ExposureCount", "ExposureInfoList", "Status", "TriggerRunner"}

        def sig(o, d):
            if d > 24:
                return None
            o = self.deref(o)
            if isinstance(o, dict):
                if "$values" in o:
                    return [sig(v, d + 1) for v in o["$values"]]
                return {k: sig(v, d + 1) for k, v in sorted(o.items()) if k not in skip}
            if isinstance(o, list):
                return [sig(v, d + 1) for v in o]
            return o
        return json.dumps(sig(container, depth), sort_keys=True, default=str)

    def finish_mosaic(self, t: _Target, grid: nina_mosaic.Grid, names: list[str]) -> None:
        t.grid = grid
        t.ra_h, t.dec = grid.ra_h, grid.dec
        t.rotation = grid.rotation
        t.panels = len(names)
        if self.optics is not None:
            t.optics = (self.optics["fov_x_deg"], self.optics["fov_y_deg"],
                        self.optics["from"])
        t.name = nina_mosaic.common_name(names) or t.name
        if t.max_time:
            self.warn("not_carried", "TimeSpanCondition on a mosaic: a maximum "
                                     "time bounds a single target, and a mosaic's "
                                     "panels end by their passes.")
            t.max_time = None
        if grid.angles_differ:
            self.warn("angles_differ", "The panels carry different angles (a "
                                       "preserved alignment): the most common, "
                                       f"rotation {grid.rotation:g}, is used.")
        if t.wants_angle:
            self.half_turn(grid.rotation, "")
        mapping = ", ".join(f"{i + 1} is {r}-{c}" for i, (r, c) in enumerate(grid.cells))
        if any(i != (r - 1) * grid.cols + (c - 1) for i, (r, c) in enumerate(grid.cells)):
            self.warn("panels_renumbered",
                      f"NINA numbers panels from the top left of a frame with east "
                      f"on the left; AstroDeck counts columns east. NINA panel "
                      f"{mapping} (row-column).")
        if self.optics is not None:
            if grid.overlap_mismatch:
                self.warn("overlap_mismatch",
                          f"The camera field given is not the one NINA framed for: "
                          f"{grid.overlap_mismatch}. The column overlap is used; "
                          f"the block needs re-framing.")
        else:
            self.warn("frame_this_block",
                      "Panels are tiled from the camera's field and this file "
                      "records none: frame this block before running.")

    # ---- finishing

    def finish_window(self) -> None:
        """Resolve each clock end against the targets (design 4.3)."""
        last = len(self.targets) - 1
        prev = self.start[1] if self.start and self.start[0] == "clock" else None
        for i, t in enumerate(self.targets):
            cond = t.time_cond
            if cond is None and i == last:
                cond = self.flow_time_cond
            saved, self.path = self.path, t.path.split(" / ") if t.path else []
            try:
                if cond is None:
                    prev = None
                elif cond["kind"] == "dawn":
                    if i == last:
                        self.stop = ("dawn",)
                        if not cond["astro"]:
                            self.warn("approximated",
                                      "TimeCondition: a sunrise or civil dawn end is "
                                      "carried as the window's stop at dawn.", cond["cls"])
                    else:
                        self.warn("not_carried", "TimeCondition: a dawn end on an "
                                                 "earlier target has no form.", cond["cls"])
                    prev = None
                elif i == last:
                    self.stop = ("clock", cond["at"])
                    self.warn("converted", f"TimeCondition: the window stops at "
                                           f"{_clock(cond['at'])}.", cond["cls"])
                else:
                    if prev is None:
                        self.warn("not_carried",
                                  "TimeCondition: the previous boundary is not a "
                                  "clock time, so no maximum time could be "
                                  "carried.", cond["cls"])
                    else:
                        span = (cond["at"] - prev) % 1440 or 1440
                        if t.grid is not None:
                            self.warn("not_carried",
                                      "TimeCondition on a mosaic: a maximum time "
                                      "bounds a single target.", cond["cls"])
                        else:
                            t.max_time = span if t.max_time is None else min(t.max_time, span)
                            self.warn("approximated",
                                      f"TimeCondition: carried as a maximum of "
                                      f"{span} minutes from {_clock(prev)}, counted "
                                      f"from the target's first attempt.", cond["cls"])
                    prev = cond["at"]
            finally:
                self.path = saved


# --------------------------------------------------------------- the graph

def _build(imp: _Importer, name: str) -> tuple[FlowGraph, dict]:
    nodes: list[FlowNode] = []
    edges: list[FlowEdge] = []

    def node(kind: str, x: float, y: float, params: dict) -> str:
        nid = f"n{len(nodes) + 1}"
        nodes.append(FlowNode(id=nid, type=kind, x=x, y=y, params=params))
        return nid

    def edge(a: str, ap: str, b: str, bp: str) -> None:
        edges.append(FlowEdge(id=f"e{len(edges) + 1}", **{"from": a}, fromPort=ap,
                              to=b, toPort=bp))

    dusk = None
    if imp.start is not None or imp.stop is not None or imp.min_alt is not None:
        p: dict = {"start": "Astro dusk", "offset": 0,
                   "minAlt": _plain(imp.min_alt or 0.0)}
        if imp.start and imp.start[0] == "sun":
            p.update(start=imp.start[1], offset=int(imp.start[2]))
        elif imp.start:
            p.update(start="Clock time", startClock=_clock(imp.start[1]))
        if imp.stop and imp.stop[0] == "clock":
            p.update(stop="Clock time", stopClock=_clock(imp.stop[1]))
        elif imp.stop:
            p.update(stop="Dawn")
        dusk = node("dusk", 30, 70, p)
    prev: tuple[str, str] | None = (dusk, "window") if dusk else None
    if imp.wants_dome:
        dome = node("dome", 30, 270, {})
        if prev:
            edge(prev[0], prev[1], dome, "run")
        prev = (dome, "open")

    cadence = None
    if imp.cadences:
        cadence, differ = panel_csv.most_common(imp.cadences)
        if differ:
            imp.warn("approximated",
                     f"Different dither cadences "
                     f"({', '.join(str(c) for c in sorted(set(imp.cadences)))}); "
                     f"{cadence} is used for every target.")
    guiding = any(t.has_guide for t in imp.targets)
    if guiding and cadence is None:
        cadence = 0
        imp.warn("dither_cadence",
                 "The file guides and never dithers: the dither cadence is 0, so "
                 "AstroDeck does not start dithering every 3 frames.")

    first_capture: tuple[int, float, float] | None = None
    capture_ids: list[str] = []
    for i, t in enumerate(imp.targets):
        y = 70 + 300 * i
        tid = node("target", 270, y, t.params())
        if prev:
            edge(prev[0], prev[1], tid, "arm")
        last = (tid, "target")
        x = 270
        for st in t.stages:
            x += 240
            params = dict(st.params)
            if st.kind == "guide":
                params["dither"] = cadence or 0
            sid = node(st.kind, x, y, params)
            edge(last[0], last[1], sid, "run")
            last = (sid, _STAGE_OUT[st.kind])
            if st.kind in ("capture", "cycle"):
                capture_ids.append(sid)
                if first_capture is None:
                    first_capture = (len(nodes), x, y)
        prev = last

    if imp.hfr and capture_ids:
        _, cx, cy = first_capture
        cond = node("condition", cx, cy + 200,
                    {"when": "HFR above (x focus)", "threshold": min(imp.hfr),
                     "window": "5 frames", "once": "Every time"})
        for cid in capture_ids:
            edge(cid, "frame", cond, "events")
        ref = node("refocus", cx + 240, cy + 200, {})
        edge(cond, "fire", ref, "do")
    elif imp.hfr:
        imp.warn("not_carried", "AutofocusAfterHFRIncreaseTrigger: the file has no "
                                "exposure for the rule to watch.")

    settings: dict = {}
    with_af = [t for t in imp.targets if t.has_af]
    if not with_af and not imp.af_trigger:
        settings[QUICK_AUTOFOCUS] = False
        imp.warn("autofocus_not_asked", "The file has no autofocus: the flow's "
                                        "autofocus is off.")
    elif len(with_af) < len(imp.targets):
        imp.warn("autofocus_added", "A target had no autofocus, and AstroDeck "
                                    "focuses at the start of every target.")
    if guiding:
        settings[QUICK_DITHER_EVERY] = cadence or 0
    if not imp.has_flip:
        imp.warn("meridian_flip_added",
                 "This file has no meridian flip, and AstroDeck flips a German "
                 "mount on its own: a flow cannot turn that off.")
    if len(nodes) > MAX_NODES or len(edges) > MAX_EDGES:
        raise NinaImportError(
            "too_many_nodes", f"the flow this file makes has {len(nodes)} nodes and "
                              f"{len(edges)} wires; a flow holds at most {MAX_NODES} "
                              f"and {MAX_EDGES}")
    return FlowGraph(nodes=nodes, edges=edges, settings=settings), settings


def _summary(imp: _Importer, graph: FlowGraph, warnings: list[dict]) -> dict:
    frames = sum(s.frames * t.panels for t in imp.targets for s in t.stages)
    lines = [f"{len(imp.targets)} target{'' if len(imp.targets) == 1 else 's'}, "
             f"{frames} frames in all."]
    if imp.stop is None:
        lines.append("The file has no stop time: the window stops at dawn."
                     if any(n.type == "dusk" for n in graph.nodes) else
                     "The file has no start or stop time: start the flow by hand.")
    return {"targets": len(imp.targets), "frames": frames,
            "nodes": len(graph.nodes), "wires": len(graph.edges),
            "warn": sum(1 for w in warnings if w["level"] == "warn"),
            "note": sum(1 for w in warnings if w["level"] == "note"),
            "lines": lines}


def _optics(optics) -> dict | None:
    if optics is None:
        return None
    try:
        fx, fy = float(optics["fov_x_deg"]), float(optics["fov_y_deg"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("optics must hold fov_x_deg and fov_y_deg as numbers") from None
    if not (math.isfinite(fx) and math.isfinite(fy)
            and 0 < fx <= panel_csv.FOV_MAX_DEG and 0 < fy <= panel_csv.FOV_MAX_DEG):
        raise ValueError(f"optics must be above 0 and at most "
                         f"{panel_csv.FOV_MAX_DEG:g} degrees")
    return {"fov_x_deg": fx, "fov_y_deg": fy,
            "from": _clean(optics.get("from"), 80) or "supplied with the import"}


def import_nina(text: str, *, optics=None) -> NinaImport:
    """The draft flow, the warnings and the summary for a NINA file (design 3).

    ``optics`` is the rig's camera field ``{fov_x_deg, fov_y_deg, from}``, used
    only to measure a mosaic's overlap. Raises ``NinaImportError``."""
    root, ids = load_tree(text)
    optics = _optics(optics)
    imp = _Importer(ids, optics)
    name = imp.run_root(root)
    if not imp.targets:
        raise NinaImportError("no_targets", "the file holds no target: a flow is "
                                            "built around a DeepSkyObjectContainer")
    imp.finish_window()
    graph, _ = _build(imp, name)
    if imp.annotations:
        imp.warn("annotations_dropped",
                 f"{imp.annotations} annotations and message boxes were dropped.")
    if _progress(ids):
        imp.warn("progress_ignored", "NINA's own progress counters were dropped; "
                                     "the session ledger starts empty.")
    warnings = [w.as_dict() for w in imp.warns]
    flow = FlowRecord(name=(name or DEFAULT_NAME)[:120], tagline=TAGLINE, graph=graph,
                      created_ts=0.0, updated_ts=0.0)
    return NinaImport(flow, warnings, _summary(imp, graph, warnings))


def _progress(ids: dict[str, dict]) -> bool:
    """Does any loop or exposure carry NINA's own progress counter?"""
    for obj in ids.values():
        short = _short(_cls(obj))
        if short == "LoopCondition" and (_num(obj.get("CompletedIterations")) or 0) > 0:
            return True
        if short == "TakeExposure" and (_num(obj.get("ExposureCount")) or 0) > 0:
            return True
    return False
