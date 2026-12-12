# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Score a replayed result directory against the case's own truth.

The scorer reads ``truth/`` and ``result/`` and nothing else. It never reads
the scanner's source, never trusts a transform the scanner exported, and never
drops an expected landmark or an expected boundary bin from a denominator: an
omission is reported as an omission, because a metric computed only over the
parts that worked is a claim about the parts that worked.

What each number means is set out in CONTRACT.md's "scores.json" section. Four
things are worth repeating here because they are the places a plausible-looking
implementation goes quietly wrong.

- Solid angle, not pixels. An equirectangular raster over-samples the sky near
  the pole by ``1 / cos(alt)``, so every area and every coverage fraction here
  is weighted by ``cos(alt)``. Counting raster cells equally would let a
  scanner buy coverage by painting the zenith.
- Uncertain boundary bins are unresolved, not open and not blocked. They are
  excluded from the signed error and from both false-area figures, their area
  is reported on its own, and a positive case fails on them. Unknown cannot
  satisfy coverage.
- The observable region comes from the scene and the delivered frames, not
  from whatever the scanner chose to accept.
- A missing file is evidence of absence, not an excuse to skip a metric: no
  capture log means no hold was captured, and a blank panorama means every
  landmark was omitted.

Version 2 (CONTRACT.md "Version 2"). A case is scored the version 2 way when
its route is a pan, its ``horizon.json`` is version 2, or it carries a
``grading`` block or a ``visibility.json``; every other case takes the legacy
path below byte for byte and writes the same ``scores.json`` keys it always
did. The version 2 additions are the places a plausible-looking implementation
goes quietly wrong, so the reasons are kept beside the code:

- The polyline is graded over Measured bins only, and an EMPTY Measured set
  is not a clean result: a scanner that blocks everything has measured
  nothing, and 36 or more visible bins say there was something to measure.
- Coverage on a pan route is judged against the CLAIMED footprint (the slit
  the scanner paints), not the frustum of every frame. A perfect slit painter
  covers 0.9397 of the frustum, so the frustum rule cannot be passed by the
  design it is meant to grade.
- The overlay is graded after ONE global yaw is removed, because the scan
  frame's zero is arbitrary for the relative modes. Absolute yaw belongs to
  the north gates.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image

from . import blobs as blobs_module
from . import frames_post
from .cases import CASES_DIR
from .geometry import angle_between, sky_angles, sky_vector
from .palette import PALETTE
# The face-normal tolerance the truth paints a surface landmark with. Imported
# rather than copied: the expected-area model has to move with it.
from .truth import _NORMAL_DOT

__all__ = ["delivery_window", "first_line_per_frame", "footprint_pass",
           "global_yaw_deg", "matrix_to_quat", "quat_to_matrix", "rotate_about_up",
           "rotation_angle_deg", "score_case", "truth_matrix"]

#: The result panorama's shape, from CONTRACT.md's "Result directory". These
#: four are the one definition of the raster mapping in this package:
#: ``sim.report`` and ``sim.corrupt`` import them rather than restate them, so
#: a raster that changed shape could not be read one way by the scorer and
#: another way by the page that draws its answer.
PANORAMA_WIDTH = 1080
PANORAMA_HEIGHT = 300
PANORAMA_ALT_TOP = 90.0
PANORAMA_ALT_SPAN = 100.0

#: Largest per-channel difference at which a pixel is still that palette colour.
COLOUR_TOLERANCE = 40
#: A blob below this fraction of the expected disc area at its altitude is
#: noise rather than a landmark.
MIN_DISC_FRACTION = 0.4
#: How far a blob may sit from a landmark of its own colour and still be it.
MATCH_RADIUS_DEG = 8.0

#: The azimuth and altitude step of the truth horizon and of the cells the
#: false-area figures are summed over, in degrees.
HORIZON_CELL_DEG = 0.1
#: A measured boundary this far below the truth is a missed obstruction.
MISSED_OBSTRUCTION_DEG = 1.0
#: The range of north offsets searched, and its step, in degrees.
NORTH_OFFSET_LIMIT_DEG = 10.0

#: Provisional gates, spec section 9. Fixed for comparability.
GATE_LANDMARK_P95 = 0.5
GATE_LANDMARK_P99 = 1.0
GATE_HORIZON_P95 = 1.0
GATE_OVERLAY_SETTLED_P95 = 0.5
GATE_OVERLAY_MOVING_P95 = 1.0
#: No overlay sample, moving or settled, may be this far out. A percentile
#: cannot see one frame, and one frame that flicks the aim dot across a cell
#: is a fault the user sees.
GATE_OVERLAY_MAX = 10.0
GATE_CAPTURE_P95_MS = 1500
GATE_COVERAGE = 0.95

#: Above this truth turn rate a frame counts as moving rather than settled.
MOVING_RATE_DEG_S = 2.0
#: How late after a hold closes a capture may still land and count.
CAPTURE_GRACE_MS = 1500

# --- Version 2 (pan routes and the 720-bin profile), spec 7.6 -----------------

#: The published profile: 720 bins of half a degree. Bin ``i`` covers
#: ``[i / 2, (i + 1) / 2)`` degrees of azimuth.
PROFILE_BINS = 720
PROFILE_BIN_DEG = 360.0 / PROFILE_BINS
#: ``BinState`` of the scanner's ``HorizonDraft``, by value. Overhead is
#: reserved; Edited and Kept are bins a person or an earlier scan settled.
STATE_MEASURED, STATE_LOW, STATE_UNKNOWN, STATE_TALL = 0, 1, 2, 3
STATE_OVERHEAD, STATE_EDITED, STATE_KEPT = 4, 5, 6
STATE_NAMES = {0: "measured", 1: "low", 2: "unknown", 3: "tall",
               4: "overhead", 5: "edited", 6: "kept"}
#: ``no_unresolved_boundary`` fails on any of these: a bin the scanner blocked
#: because it could not say.
UNRESOLVED_STATES = (STATE_LOW, STATE_UNKNOWN, STATE_TALL, STATE_OVERHEAD)
#: ``measured_share`` counts these as a boundary the scanner stood behind.
SETTLED_STATES = (STATE_MEASURED, STATE_EDITED)

GATE_HORIZON_P99 = 2.0
#: A percentile gate is "below" its limit with this much float noise forgiven:
#: a polyline shifted exactly one degree reads 1.0 plus or minus the last bit
#: of an interpolation, and a verdict that depends on that bit is a coin toss.
GATE_EPSILON = 1e-9
#: The empty-Measured rule (RS M1): this many visible bins or more, and a
#: result with nothing Measured has failed rather than abstained.
EMPTY_MEASURED_VISIBLE_BINS = 36
GATE_MEASURED_SHARE = 0.85
#: ``unknown_where_unobservable`` counts a not-visible bin the scanner published as Measured only when it is farther than this many half-degree
#: bins from a visible bin (#1417). Every one of the chart yard's 16 such bins was within 5 bins (2.5 degrees) of a visible one: a fringe at the edges of
#: the unobservable runs, the width of the strip a scan hedges its edges by (``hedge_deg``, #1058), where a limit of 5 per cent of the dark bins sat inside
#: the fringe's usual size and the verdict turned on one bin. Deep inside a run nothing may be Measured: the limit is zero.
UNOBSERVABLE_FRINGE_BINS = 5
#: A landmark whose deciding blob is within this fraction of the size floor, over it or under it, is marginal (#1416): a pose change of 0.2 degree moved
#: the chart yard's RF2 from 6 pixels (1.49 times a floor of 4.017) to 4 (0.996 times), and the verdict with it.
MARGINAL_BAND = 0.5
#: A boundary is only expected to be Measured when this much sky above it is
#: inside the footprint (spec 5.2: the top 6 degrees must match the sky model).
SKY_ABOVE_MEASURED_DEG = 6.0

#: The claimed footprint (RS B2): the slit a scanner paints from one frame.
#: Half-width across the short axis, and the fraction of the long half-axis.
FOOTPRINT_HALF_WIDTH_DEG = 3.0
FOOTPRINT_LONG_FRACTION = 0.9
#: The live-fill rule looks at the central part of the slit only.
LIVE_HALF_WIDTH_DEG = 2.0
GATE_LIVE_FILL_P95_MS = 1000
#: A cell the scan entered and the scanner never reported seen.
LIVE_FILL_NEVER_MS = 10000.0
#: ``first_seen.bin`` counts deciseconds since Begin.
FIRST_SEEN_UNIT_MS = 100.0

GATE_OVERLAY_COMPLETE = 0.95
GATE_LOOP_RESIDUAL_DEG = 0.25
GATE_FOCAL_ERR = 0.005
GATE_NORTH_ERR_DEG = 1.0
NORTH_SIGMA_FACTOR = 2.5
#: Expected landmarks on a pan route keep this much clear sky around the disc.
LANDMARK_FOOTPRINT_MARGIN_DEG = 1.5
#: The scene's own flags, read from ``manifest.grading``.
GRADING_FLAGS = ("still_pivot", "fully_observable", "daylight",
                 "north_graded", "expect_closure")
#: #1492, the unsafe direction: no Measured bin may publish a floor more than this many degrees BELOW the truth's highest obstruction over the bin
#: (a false open: the engine would image into it). Not hedged, not banded: a Measured bin that sits low is an error at any distance from an edge.
FALSE_OPEN_LIMIT_DEG = 0.5
#: Larger deficits the per-bin counts of ``false_open`` also report, so a report can say how far the worst bins reach.
FALSE_OPEN_COUNT_STEPS_DEG = (0.0, 1.0, 2.0)
#: The gates a ruling may give a limit: the boundary percentile each one reads.
RULED_PERCENTILE = {"horizon_p95_lt_1": "p95", "measured_is_honest": "p99"}
#: The ring correction needs at least this much turn to the closing keyframe.
RING_MIN_TURN_DEG = 1.0


# --------------------------------------------------------------------------
# Reading the case and the result
# --------------------------------------------------------------------------


def _read_json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list:
    if not path.is_file():
        return []
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


def _load_panorama(path: Path):
    """The result panorama as ``(H, W, 4)`` uint8, and what was wrong with it.

    Anything that is not a 1080 x 300 raster with an alpha channel scores as
    EMPTY, and `note` says which. Converting an alpha-less image to RGBA would
    invent alpha 255 for every pixel and hand a scanner that wrote the wrong
    format a perfect coverage score; a panorama of the wrong size would be
    read against the wrong azimuths. Neither is a thing to guess at.
    """
    empty = np.zeros((PANORAMA_HEIGHT, PANORAMA_WIDTH, 4), dtype=np.uint8)
    if not path.is_file():
        return empty, {"width": None, "height": None, "mode": None,
                       "note": "no panorama.png: nothing was painted"}
    with Image.open(path) as image:
        width, height = image.size
        info = {"width": width, "height": height, "mode": image.mode, "note": None}
        if "A" not in image.getbands():
            info["note"] = (f"panorama is {image.mode}, which carries no alpha: "
                            "scored as empty")
            return empty, info
        if (width, height) != (PANORAMA_WIDTH, PANORAMA_HEIGHT):
            info["note"] = (f"panorama is {width} x {height}, not "
                            f"{PANORAMA_WIDTH} x {PANORAMA_HEIGHT}: scored as empty")
            return empty, info
        return np.array(image.convert("RGBA")), info


def _raster_grid(height: int, width: int) -> tuple[np.ndarray, np.ndarray]:
    """Azimuths per column and altitudes per row, in CONTRACT.md's mapping."""
    az = (np.arange(width) + 0.5) / width * 360.0
    alt = PANORAMA_ALT_TOP - np.arange(height) / max(height - 1, 1) * PANORAMA_ALT_SPAN
    return az, alt


def _percentile(values, q):
    if len(values) == 0:
        return None
    return float(np.percentile(np.asarray(values, dtype=np.float64), q))


def _number_or_none(value):
    """``value`` when it is a finite number (a bool is not one), otherwise None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def _combined_digest(parts) -> str:
    """SHA-256 over concatenated hex digests, ``cases.py``'s own recipe."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(str(part).encode("ascii"))
    return digest.hexdigest()


# --------------------------------------------------------------------------
# Landmarks
# --------------------------------------------------------------------------


def _expected_disc_areas(scene: dict, c_ref: np.ndarray) -> dict:
    """Each landmark's true angular area in square degrees, and its palette.

    A background disc of angular radius ``r`` covers ``pi r^2``. A surface
    disc is a flat disc of radius ``radius_m`` at distance ``D`` seen at an
    angle, so it covers ``pi radius_m^2 |n . d| / D^2`` steradians: the
    foreshortening belongs in the expected area, because leaving it out claims
    a grazing disc should be two or three times the size it can possibly be.

    A disc on a curved face is clipped again. ``sim.truth`` paints a surface
    landmark only where the hit face's normal is within ``acos(_NORMAL_DOT)``
    of the declared one, so on a host of radius ``R`` only a band
    ``R sin(acos(_NORMAL_DOT))`` wide survives. Where that band is narrower
    than the disc, the expected area is scaled by the ratio of the two widths.
    That was written as "a lower bound on the clipped area"; measured against
    the paint (tests/test_sphere_disc_truth.py) it runs 0.4 to 1.2 per cent
    OVER, because the disc is measured along the curved surface. A 40 per cent
    filter does not feel that, but the model is close, not a bound. Without it the chart yard's
    ``T1``, a 0.08 m disc on a 0.25 m trunk, is measured against an unclipped
    model it can only ever fill 44 per cent of.

    How many times that ratio applies is the difference between the two curved
    hosts. A cylinder curves in one direction only: the band limits the disc
    across the cylinder and the disc keeps its full extent along the axis, so
    the factor is the ratio. A sphere curves in both, so the same limit
    applies twice and the factor is the ratio squared. Using the linear factor
    for a sphere would expect a cap several times the area it can possibly
    have, and the 40 per cent filter would then discard the landmark it had
    not yet identified.
    """
    band = math.sin(math.acos(_NORMAL_DOT))
    objects = {obj["id"]: obj for obj in scene.get("objects", [])}
    areas: dict[str, tuple[float, int]] = {}
    for landmark in scene.get("landmarks", []):
        radius = float(landmark["radius_deg"])
        areas[landmark["id"]] = (math.pi * radius * radius, int(landmark["palette"]))
    for landmark in scene.get("surface_landmarks", []):
        offset = np.asarray(landmark["centre"], dtype=np.float64) - c_ref
        distance = float(np.linalg.norm(offset))
        normal = np.asarray(landmark["normal"], dtype=np.float64)
        normal = normal / np.linalg.norm(normal)
        facing = abs(float((offset / distance) @ normal))
        radius = float(landmark["radius_m"])
        host = objects.get(landmark["object"], {})
        clipped = 1.0
        if host.get("kind") == "cylinder":
            clipped = min(1.0, float(host["radius"]) * band / radius)
        elif host.get("kind") == "sphere":
            clipped = min(1.0, (float(host["radius"]) * band / radius) ** 2)
        steradians = math.pi * radius * radius * facing * clipped / (distance * distance)
        areas[landmark["id"]] = (steradians * (180.0 / math.pi) ** 2,
                                 int(landmark["palette"]))
    return areas


def _floor_px(smallest, alt, cell_az_equator, cos_floor, cell_alt):
    cell_az = cell_az_equator * max(math.cos(math.radians(alt)), cos_floor)
    return MIN_DISC_FRACTION * smallest / (cell_az * cell_alt)


def _nearest_candidate(direction, candidates, truth_dirs):
    nearest, best = None, MATCH_RADIUS_DEG
    for name in candidates:
        separation = angle_between(direction, truth_dirs[name])
        if separation <= best:
            nearest, best = name, separation
    return nearest, best


def _score_landmarks(scene: dict, landmarks: list, c_ref: np.ndarray,
                     panorama: np.ndarray) -> dict:
    height, width = panorama.shape[:2]
    cell_alt = PANORAMA_ALT_SPAN / max(height - 1, 1)
    cell_az_equator = 360.0 / width
    # A cell's true width in azimuth shrinks to nothing at the pole, and a
    # blob centred exactly there would divide by cos(90). The narrowest a cell
    # is taken to be is its width half a cell below the pole.
    cos_floor = math.cos(math.radians(90.0 - cell_alt / 2.0))

    areas = _expected_disc_areas(scene, c_ref)
    by_colour: dict[int, list[str]] = {}
    for name, (_, index) in areas.items():
        by_colour.setdefault(index, []).append(name)
    smallest_overall = min((area for area, _ in areas.values()), default=0.0)

    truth_dirs = {lm["id"]: sky_vector(lm["az"], lm["alt"]) for lm in landmarks}
    matches: dict[str, list[dict]] = {lm["id"]: [] for lm in landmarks}
    spurious = 0
    # A blob under the size floor is dropped from the verdict, and kept here
    # for the row of the landmark it is nearest to, so the row can say how close
    # to the floor its landmark came.
    under: dict[str, list[dict]] = {lm["id"]: [] for lm in landmarks}
    smallest_by_colour: dict[int, float] = {}

    rgb = panorama[:, :, :3]
    alpha = panorama[:, :, 3]
    for index, colour in enumerate(PALETTE):
        candidates = by_colour.get(index, [])
        smallest = min((areas[name][0] for name in candidates), default=smallest_overall)
        smallest_by_colour[index] = smallest
        for blob in blobs_module.find(rgb, alpha, colour,
                                      tolerance=COLOUR_TOLERANCE, min_pixels=1):
            alt = PANORAMA_ALT_TOP - blob.cy / max(height - 1, 1) * PANORAMA_ALT_SPAN
            az = (blob.cx + 0.5) / width * 360.0
            floor = _floor_px(smallest, alt, cell_az_equator, cos_floor, cell_alt)
            nearest, best = _nearest_candidate(sky_vector(az, alt), candidates, truth_dirs)
            if blob.pixels < floor:
                if nearest is not None:
                    under[nearest].append({"pixels": blob.pixels, "floor_px": floor, "error_deg": best})
                continue
            if nearest is None:
                spurious += 1
                continue
            matches[nearest].append({"az": az, "alt": alt, "error_deg": best,
                                     "pixels": blob.pixels, "floor_px": floor})

    per_landmark = []
    errors = []
    omitted, duplicated, marginal, found, slivers = [], [], [], 0, 0
    for landmark in landmarks:
        name = landmark["id"]
        observable = bool(landmark["observable"])
        hits = sorted(matches[name], key=lambda m: m["error_deg"])
        # A landmark whose centre is occluded may still show a clipped sliver
        # of its disc. Nothing can be demanded of that sliver and its centroid
        # is not the landmark's direction, so it is neither credited nor
        # blamed: "sliver" says which entries those are, and they are the
        # difference between these 52 rows and the aggregates above.
        if observable:
            status = "found" if len(hits) == 1 else ("duplicate" if hits else "omitted")
        else:
            status = "sliver" if hits else "not_observable"
        best = hits[0] if hits else None
        area, idx = areas.get(name, (0.0, -1))
        if best is not None:
            blob_px, floor_px = best["pixels"], best["floor_px"]
        elif under[name]:
            nearest_under = min(under[name], key=lambda u: u["error_deg"])
            blob_px, floor_px = nearest_under["pixels"], nearest_under["floor_px"]
        else:
            blob_px = None
            floor_px = (_floor_px(smallest_by_colour[idx], landmark["alt"], cell_az_equator, cos_floor, cell_alt)
                        if idx in smallest_by_colour else None)
        # A pan route's blob is judged against its floor with a band (#1416): a landmark whose deciding blob is within MARGINAL_BAND of the floor,
        # counted or not, is marginal. One that no blob counted for is `marginal` and not `omitted`: its verdict is the blob's size against a floor
        # it sits on, which a pose change of a fraction of a degree moves, and the row says how close it is. A counted one stays `found` and is graded.
        is_marginal = (observable and "in_footprint" in landmark and blob_px is not None and floor_px is not None
                       and abs(blob_px - floor_px) <= MARGINAL_BAND * floor_px)
        if is_marginal and status == "omitted":
            status = "marginal"
        cell = cell_az_equator * max(math.cos(math.radians(landmark["alt"])), cos_floor)
        row = {
            "id": name,
            "observable": observable,
            "truth": {"az": landmark["az"], "alt": landmark["alt"]},
            "measured": None if best is None else {"az": best["az"], "alt": best["alt"]},
            "error_deg": None if best is None else best["error_deg"],
            "expected_px": area / (cell * cell_alt),
            "status": status,
        }
        # Only a pan route narrows the expectation to the claimed footprint,
        # and says so, and records the blob the status rests on and the floor
        # it was held to: a legacy row keeps exactly the keys it always had.
        if "in_footprint" in landmark:
            row["in_footprint"] = bool(landmark["in_footprint"])
            row["blob_px"] = blob_px
            row["floor_px"] = floor_px
            row["marginal"] = bool(is_marginal)
        per_landmark.append(row)
        if status == "found":
            found += 1
            errors.append(best["error_deg"])
        elif status == "duplicate":
            duplicated.append(name)
        elif status == "omitted":
            omitted.append(name)
        elif status == "marginal":
            marginal.append(name)
        elif status == "sliver":
            slivers += 1

    return {
        "expected": sum(1 for lm in landmarks if lm["observable"]),
        "found": found,
        "omitted": omitted,
        "duplicated": duplicated,
        "marginal": marginal,
        "slivers": slivers,
        "spurious": spurious,
        "errors_deg": {
            "median": _percentile(errors, 50),
            "p95": _percentile(errors, 95),
            "p99": _percentile(errors, 99),
            "max": float(max(errors)) if errors else None,
        },
        "per_landmark": per_landmark,
    }


# --------------------------------------------------------------------------
# Horizon
# --------------------------------------------------------------------------


def _measured_profile(measured: dict | None, truth_bins: int):
    """The measured boundary read as a consumer reads it, with its mask.

    Returns ``(alt, resolved, bins)``. ``points`` is the published polyline and
    is read through :func:`_polyline_alt`, the reading the finder, the dome, the
    ranked list and the engine floor give a saved horizon: linear between the
    points, wrapped at 360 (#900). It used to be read as steps, bin ``i`` of
    ``N`` holding one value over ``[i * 360 / N, (i + 1) * 360 / N)``, which no
    consumer does, so an edge falling between two bin centres was graded as a
    sliver and the planner's half-open reading of it was never graded.

    ``bins`` is the scan's own bin count: the file's declared ``bins`` where it
    declares one (a polyline of edge points is longer than the bins it was
    drawn from), else the number of points. It is what ``uncertain_bins``
    indexes and the resolution the obstacle rule must respect. A point with no
    ``az`` sits at its bin's centre. With no measured profile at all nothing is
    resolved: silence is not a flat horizon.
    """
    if not measured or not measured.get("points"):
        return np.zeros(truth_bins), np.zeros(truth_bins, dtype=bool), 0
    points = measured["points"]
    declared = measured.get("bins")
    bins = int(declared) if isinstance(declared, int) and declared > 0 else len(points)
    line = [(float(p["az"]) if "az" in p else (i + 0.5) * 360.0 / len(points), float(p["alt"]))
            for i, p in enumerate(points)]
    uncertain = np.zeros(bins, dtype=bool)
    for index in measured.get("uncertain_bins", []) or []:
        if 0 <= int(index) < bins:
            uncertain[int(index)] = True
    # Written as a scanner writes its own centres, multiply then divide, so a
    # truth bin that sits exactly on a control point reads that point's value to
    # the last bit and not the last bit of an interpolation: the area buckets
    # below turn a one-ulp difference into a different cell.
    centres = (np.arange(truth_bins) + 0.5) * 360.0 / truth_bins
    owner = np.minimum((centres / (360.0 / bins)).astype(np.int64), bins - 1)
    return _polyline_alt(line, centres), ~uncertain[owner], bins


def _area_below(cos_cumulative: np.ndarray, centres: np.ndarray,
                altitudes: np.ndarray) -> np.ndarray:
    """Cos-weighted area of the altitude cells below each altitude, in sr."""
    index = np.searchsorted(centres, altitudes, side="left")
    return cos_cumulative[index]


def _longest_run_deg(under: np.ndarray, step: float) -> float:
    """The widest CONTIGUOUS stretch of azimuth ``under`` is true over.

    Azimuth wraps, so a stretch running through north is ONE stretch and not
    two: an obstacle spanning 350 to 10 degrees that is lost over all 20 of
    them has lost a 20 degree stretch, and reporting two runs of 10 would let
    the obstacle's own position in the array decide its verdict.

    A bin that is not under-reported breaks the run, and so does a bin with no
    resolved measurement over it (``under`` is already false there): an
    unresolved bin is not evidence of a miss, and joining two stretches across
    one would claim a width nothing measured. That is the conservative
    direction for a term that fails a case.
    """
    if not under.any():
        return 0.0
    if under.all():
        return float(under.size) * step
    # Rotating the array so that it begins at a gap turns the circular
    # problem into a linear one: every run is then interior and none is split
    # across the ends.
    rolled = np.roll(under, -int(np.argmin(under)))
    best = run = 0
    for value in rolled:
        run = run + 1 if value else 0
        if run > best:
            best = run
    return float(best) * step


#: THE NARROWEST OBSTRUCTION THE PLANNER IS REQUIRED TO HONOUR, in degrees of
#: azimuth (issue #53). The owner's ruling, 2026-09-23: "the distance one could
#: reasonably put two of the dots on the horizon editor" - an obstruction
#: narrower than a person can draw is one no horizon can carry, scanned or not.
#: Derived from the editor's finest setting, the photo review at full zoom:
#: the strip is 1040 px x zoom wide for 360 degrees, zoom tops out at 4, and a
#: tap within 18 px of a dot grabs it rather than adding one (the editor's
#: REVIEW_* constants). 18 / (1040 * 4 / 360) = 1.5577 degrees. The UI suite's
#: horizonEditorFloor test reads this line against those constants - that
#: direction, because this package must never read production code.
EDITOR_MIN_WIDTH_DEG = 18.0 / (1040.0 * 4.0 / 360.0)


def _score_obstacles(reference: dict, truth_bins: int, step: float,
                     alt: np.ndarray, resolved: np.ndarray,
                     product_bins: int, expected: np.ndarray | None = None) -> list:
    """Every declared test obstacle, scored against its own silhouette.

    The envelope cannot answer this question. The chart yard's trunk stands
    under its canopy, so the envelope over the trunk's azimuths is the canopy
    at 45.8 degrees while the trunk's own top is 21.5: a boundary that
    describes the canopy and nothing else looks identical to one that found
    both. ``profile`` from ``reference-horizon.json`` is where THAT object is
    the first thing hit, bin by bin, and the deficit is measured against it.

    ``deficit = profile - measured``, over the bins the object is visible in
    and the measurement resolved. The verdict has two terms, and either one
    misses the obstacle:

    - the MEDIAN deficit above ``MISSED_OBSTRUCTION_DEG``, not the minimum: a
      few bins at the edge of an obstacle straddle a coarse measured bin and
      go deeply negative or positive without the obstacle being lost;
    - ``width_missed_deg`` at or above ``resolvable_width_deg``, the wider of
      the scene's declared ``min_width_deg`` and one product bin
      (``360 / product_bins``, ``product_bins`` being the number of points
      the scanner's own boundary carries in this result). The median cannot
      see this one. The chart yard's roof spans 146 degrees, so a 10 degree
      notch cut out of it leaves 1366 of 1466 bins right and the median at
      zero, while the whole of the declared minimum width is gone. An
      obstacle is found when it is found, not when most of it is.

    Issue #64: the width term is keyed on the longest contiguous
    under-reported RUN, not on the total of every under-reported bin.
    CONTRACT.md has always stated the rule as "a stretch at least this wide",
    and a stretch is what the planner would meet: the product's profile is
    interpolated between neighbouring azimuth bins, so a stretch wide enough
    to cross is a false-open the planner would slew into, while a scatter of
    tenth-degree bins along a roof edge is jitter at the silhouette, a
    different defect that must not be able to masquerade as the first. The
    two are reported apart -- ``width_missed_deg`` is the longest run and
    ``width_missed_total_deg`` the sum of every under-reported bin -- so the
    jitter is still visible in the score, it just does not decide the
    verdict. Measured on the cached cases at `322e374d`: chartyard-arc075-60's
    roof-south is 41.8 degrees of total over runs of 13.3, 10.2, 7.2, 5.7 and
    5.4, and stays MISSED on its longest run alone; chartyard-still-60's is
    2.6 of total in two runs of 1.3, and was already found.

    Issue #53: the scanner reports 30 azimuth bins, 12 degrees each, and the
    planner interpolates that same resolution, so a stretch of an obstacle
    narrower than one product bin cannot be represented by the product at
    all, whatever the scanner does. Fix round 1 keyed ``resolvable`` on the
    scene's DECLARED ``min_width_deg``, which was wrong: several chart-yard
    obstacles declare a small width as a label (roof-south and wall-east both
    say 10) while their own silhouette is far wider than one bin, and an
    obstacle that is actually wide enough for the product to see is
    resolvable regardless of what number the scene happens to have written
    next to it. What decides resolvability is the obstacle's own visible
    extent -- ``visible_width_deg``, the count of truth bins where it is the
    first thing hit, times the truth's own step -- not the declared value:
    ``resolvable = visible_width_deg >= 360 / product_bins``. The declared
    value still sets the verdict's WIDTH THRESHOLD once an obstacle is
    resolvable (``resolvable_width_deg = max(min_width_deg, 360 /
    product_bins)``), because a resolvable obstacle can still be held to a
    wider minimum than one bin if the scene asks for it; it just cannot be
    the thing that makes an otherwise-wide obstacle unresolvable. An
    obstacle whose own silhouette never reaches one product bin (the chart
    yard's two poles and its trunk, all under 3.2 degrees wide against a 12
    degree bin) is ``resolvable: false``: both verdict terms are suppressed
    for it and its deficit numbers -- and ``visible_width_deg`` and
    ``resolvable_width_deg`` themselves -- are reported for information
    only, never folded into ``missed`` or ``missed_obstructions``.

    The width term, and the wider resolvable-width floor, cost a correct
    boundary nothing: the ideal's measured profile is at or above the
    envelope everywhere, so every deficit is at or below zero and every
    missed width is 0.0, at 3600 bins and at 30.

    ``product_bins`` is 0 when the result carries no boundary at all -- no
    ``result/horizon.json``, or one with an empty ``points`` array. There is
    then no product resolution to defer to, so nothing is excused: every
    obstacle is ``resolvable``, ``resolvable_width_deg`` falls back to the
    scene's declared ``min_width_deg`` (``None`` where the scene declares
    none), and every VISIBLE obstacle is ``missed`` because nothing was
    resolved over it. A scanner that reported no boundary has not found the
    obstacles; suppressing the verdict for want of a bin width would let a
    silent scanner score better than a wrong one.

    ``expected`` is the version 2 addition: a boolean mask over the truth bins
    saying where a scanner could be asked to have measured anything. An
    obstacle is only visible, and so only expected, where its bins are inside
    it; one that lies wholly in the dark, or wholly above the footprint, has
    nothing to miss. ``None`` is every bin, which is the legacy rule.
    """
    bin_width_deg = (360.0 / product_bins) if product_bins else None
    scored = []
    for obstacle in reference.get("obstacles", []):
        if "profile" not in obstacle:
            raise ValueError(
                f"reference-horizon.json carries no profile for "
                f"{obstacle['id']}: this case predates the per-obstacle "
                "silhouette, rebuild it with make-case")
        profile = np.asarray(obstacle["profile"], dtype=np.float64)
        if profile.size != truth_bins:
            raise ValueError(f"{obstacle['id']} profile has {profile.size} bins, "
                             f"not the truth's {truth_bins}")
        visible = profile > -10.0
        if expected is not None:
            visible = visible & expected
        measurable = visible & resolved
        visible_width_deg = float(np.count_nonzero(visible)) * step

        declared = obstacle.get("min_width_deg")
        declared_val = float(declared) if declared is not None else None
        # Issue #53: the declared label is floored at what the editor can
        # represent. A label under it (the chart yard's pole-far, 0.25) asks
        # the scan for something no horizon can carry.
        if declared_val is not None:
            declared_val = max(declared_val, EDITOR_MIN_WIDTH_DEG)
        has_min_width = declared_val is not None and declared_val > 0.0

        if bin_width_deg is not None:
            # The obstacle's OWN silhouette decides resolvability, never the
            # declared label: a wide obstacle the scene under-labels (the
            # chart yard's roof and wall both declare 10 while spanning
            # 146 and 84 degrees) is exactly as resolvable as one correctly
            # labelled. Dropping this comparison (treating every obstacle as
            # unresolvable, or every obstacle as resolvable) is the named
            # mutation `tests/test_score.py`'s `ResolvableWidth` class pins.
            resolvable = visible_width_deg >= bin_width_deg
            resolvable_width_deg = max(declared_val, bin_width_deg) if has_min_width else bin_width_deg
        else:
            resolvable = True
            resolvable_width_deg = declared_val

        entry = {
            "id": obstacle["id"],
            "truth_alt_peak": float(obstacle.get("alt_max", -10.0)),
            "deficit_median": None,
            "deficit_p95": None,
            "width_missed_deg": None,
            "width_missed_total_deg": None,
            "min_width_deg": declared,
            "visible_width_deg": visible_width_deg,
            "resolvable": resolvable,
            "resolvable_width_deg": resolvable_width_deg,
            # Visible but with nothing resolved over it is a miss: no evidence
            # where evidence was expected. Suppressed the same way when the
            # obstacle's own silhouette is narrower than the product can ever
            # resolve.
            "missed": bool(resolvable and visible.any()),
        }
        if measurable.any():
            deficit = np.clip(profile[measurable], 0.0, 90.0) - alt[measurable]
            median = float(np.median(deficit))
            # Back on the truth's own azimuth axis, because a RUN is a fact
            # about neighbouring azimuths and the compressed `deficit` array
            # has already closed every gap the obstacle has.
            under = np.zeros(truth_bins, dtype=bool)
            under[measurable] = deficit > MISSED_OBSTRUCTION_DEG
            width_missed_total = float(np.count_nonzero(under) * step)
            width_missed = _longest_run_deg(under, step)
            # No `has_min_width` guard here: CONTRACT.md's documented formula
            # is `resolvable and width_missed_deg >= resolvable_width_deg`,
            # full stop. `resolvable_width_deg` is already well-defined with
            # no declared `min_width_deg` at all (it falls back to
            # `bin_width_deg` above), so a resolvable obstacle with nothing
            # declared can still be caught by the width term at one product
            # bin -- an extra guard here would silently exempt it instead.
            # Issue #64: the comparison is against the longest RUN and never
            # against `width_missed_total`, which is reported beside it.
            too_narrow = (resolvable and resolvable_width_deg is not None
                          and width_missed >= resolvable_width_deg)
            entry.update({
                "deficit_median": median,
                "deficit_p95": _percentile(deficit, 95),
                "width_missed_deg": width_missed,
                "width_missed_total_deg": width_missed_total,
                "missed": bool(resolvable and (median > MISSED_OBSTRUCTION_DEG or too_narrow)),
            })
        elif not visible.any():
            entry["width_missed_deg"] = 0.0
            entry["width_missed_total_deg"] = 0.0
        scored.append(entry)
    return scored


def _score_horizon(reference: dict, measured: dict | None) -> dict:
    truth_raw = np.asarray(reference["alt_max"], dtype=np.float64)
    truth_bins = int(reference.get("bins", truth_raw.size))
    # The scanner's boundary floor is 0 and its ceiling is the zenith; -10 in
    # the truth means no ray hit anything, not that the sky reaches below the
    # horizontal.
    truth = np.clip(truth_raw, 0.0, 90.0)
    alt, resolved, bins = _measured_profile(measured, truth_bins)

    step = 360.0 / truth_bins
    centres = (np.arange(truth_bins) + 0.5) * step

    cell = math.radians(HORIZON_CELL_DEG)
    alt_centres = np.arange(0.0, 90.0, HORIZON_CELL_DEG) + HORIZON_CELL_DEG / 2.0
    cos_cumulative = np.concatenate(
        [[0.0], np.cumsum(np.cos(np.radians(alt_centres)) * cell * cell)])
    column_sr = float(cos_cumulative[-1])

    signed = alt[resolved] - truth[resolved]
    absolute = np.abs(signed)

    below_truth = _area_below(cos_cumulative, alt_centres, truth[resolved])
    below_measured = _area_below(cos_cumulative, alt_centres, alt[resolved])
    difference = below_truth - below_measured
    false_open = float(np.clip(difference, 0.0, None).sum())
    false_blocked = float(np.clip(-difference, 0.0, None).sum())
    unresolved = float(np.count_nonzero(~resolved) * column_sr)

    # `bins` is `_measured_profile`'s own count of points in the result's
    # horizon.json -- the number of azimuth columns THIS result actually
    # carries, whatever the scanner that produced it used. That is
    # `product_bins`: the resolution the obstacle rule's width term must
    # respect, not the case's or the truth's own bin count.
    obstacles = _score_obstacles(reference, truth_bins, step, alt, resolved, bins)
    missed = [o["id"] for o in obstacles if o["missed"]]

    steps = int(round(NORTH_OFFSET_LIMIT_DEG / step))
    north_offset = None
    best_mean = None
    for shift in sorted(range(-steps, steps + 1), key=lambda k: (abs(k), k)):
        rolled_alt = np.roll(alt, -shift)
        rolled_resolved = np.roll(resolved, -shift)
        if not rolled_resolved.any():
            continue
        mean = float(np.abs(rolled_alt[rolled_resolved] - truth[rolled_resolved]).mean())
        if best_mean is None or mean < best_mean:
            best_mean, north_offset = mean, shift * step

    return {
        "truth_bins": truth_bins,
        "measured_bins": bins,
        "measured_resolution_deg": (360.0 / bins) if bins else None,
        "signed_error_deg": {
            "median": float(np.median(signed)) if signed.size else None,
            "p95": _percentile(absolute, 95),
            "max": float(absolute.max()) if absolute.size else None,
        },
        "false_open_sr": false_open,
        "false_blocked_sr": false_blocked,
        "unresolved_sr": unresolved,
        "obstacles": obstacles,
        "missed_obstructions": missed,
        "north_offset_deg": north_offset,
        "note": ("truth alt_max clipped to [0, 90]: the scanner's floor is 0, "
                 "and -10 in the truth means no ray hit anything"),
    }


# --------------------------------------------------------------------------
# Overlay, capture, coverage
# --------------------------------------------------------------------------


def first_line_per_frame(events: list) -> list:
    """The event lines that count, in delivery order: the FIRST per frame id.

    A `frame_id` on more than one line was delivered more than once. The later
    lines are not samples and are not considered at all, so anything that
    reads `events.jsonl` has to drop them the same way -- the scorer here and
    the timeline `sim.report` draws. Two copies of this rule are two chances
    for a report to plot a point no percentile beside it can account for,
    which is why there is one.

    A line with no `frame_id` is kept: it names no frame, so it cannot be a
    repeat of one.
    """
    seen = set()
    kept = []
    for event in events:
        frame_id = event.get("frame_id")
        if frame_id is not None:
            if frame_id in seen:
                continue
            seen.add(frame_id)
        kept.append(event)
    return kept


def rotate_about_up(vector, deg: float) -> list:
    """Turn a world vector east by ``deg`` degrees about the vertical.

    Azimuth runs clockwise from north, so adding to the azimuth of
    ``[sin az cos alt, cos az cos alt, sin alt]`` is
    ``x' = x cos d + y sin d``, ``y' = y cos d - x sin d``. The scorer removes
    a global yaw with it and `sim.corrupt` puts one in, so there is one copy.
    """
    radians = math.radians(deg)
    cos, sin = math.cos(radians), math.sin(radians)
    x, y, z = (float(v) for v in vector)
    return [x * cos + y * sin, y * cos - x * sin, z]


def _heading_deg(vector) -> float | None:
    """Azimuth of a world direction, or ``None`` when it is vertical."""
    x, y = float(vector[0]), float(vector[1])
    if math.hypot(x, y) < 1e-9:
        return None
    return math.degrees(math.atan2(x, y))


def global_yaw_deg(events: list, truth: dict) -> float:
    """The one yaw that best explains reported against true forward heading.

    The circular mean of reported-minus-truth heading over every delivered
    frame that carries a basis (RS B3). The scan frame's zero is arbitrary for
    the relative predictor modes, so a result turned as a whole is not wrong
    about where the camera pointed relative to itself; where north is, the
    north gates grade. A mean of the raw differences would call 359 and 1
    degrees 180 apart, which is why it is taken on the circle.
    """
    sin_sum = cos_sum = 0.0
    count = 0
    for event in first_line_per_frame(events):
        basis, frame = event.get("basis"), truth.get(event.get("frame_id"))
        if basis is None or frame is None:
            continue
        reported, actual = _heading_deg(basis["forward"]), _heading_deg(frame["forward"])
        if reported is None or actual is None:
            continue
        difference = math.radians(reported - actual)
        sin_sum += math.sin(difference)
        cos_sum += math.cos(difference)
        count += 1
    if not count:
        return 0.0
    return math.degrees(math.atan2(sin_sum, cos_sum))


def _score_overlay(events: list, frames: list, remove_yaw: bool = False,
                   window_ids: set | None = None, record_before_closure: bool = False,
                   closing_frame_id: str | None = None) -> dict:
    """Overlay attitude error per delivered frame, moving and settled apart.

    ``remove_yaw`` and ``window_ids`` are the pan-route additions (spec 7.6).
    With ``remove_yaw`` one global yaw (:func:`global_yaw_deg`) is taken out
    of every reported basis before it is compared, and the block gains
    ``yaw_removed_deg``. ``window_ids`` are the frame ids delivered between
    Begin and Finish: the block gains ``frames_in_window``,
    ``frames_with_basis`` and ``complete_fraction``, the share of those frames
    the scanner put a pose on (#898). The denominator is the frames delivered,
    never the lines the scanner wrote: a scanner that stops writing lines has
    not shrunk the denominator.

    Issue #59: the error is the MAXIMUM of the three angles between measured
    and true `forward`, `right` and `up`, not `forward` alone. `forward`
    alone is blind to roll: a basis whose `right` and `up` are rotated about
    `forward` by any amount, with `forward` itself left untouched, is a
    perfect match under a forward-only metric and is exactly the corruption
    `sim.corrupt`'s `roll` demonstrates. `max_forward_deg`, `max_right_deg`
    and `max_up_deg` report each axis's own worst angle beside the combined
    figure, because the combined maximum alone does not say which axis moved.

    A percentile over a thousand frames cannot see one bad frame, and one
    frame pointing a degree wrong is exactly the failure the overlay gate is
    about, so `max_deg` and `frames_over_gate` are reported beside them, and
    the maximum has a gate of its own.

    ``record_before_closure`` (a pan route) adds ``before_closure``, reported
    and gated by nothing: ``{closing_frame_id, moving}`` where ``moving`` is
    the block above over the moving frames whose line comes BEFORE the closing
    frame's, in delivery order, with the same global yaw removed and nothing
    else done to the poses (the ring's own correction is not in it). It is what
    the user saw before the ring closed. The closing frame itself is the first
    frame the closure applies to, so it is not counted. With no
    ``closing_frame_id``, or one that no line of ``events`` names, there is no
    closing frame to cut at and the value is null rather than the whole run.

    A frame id that arrives more than once is scored once, on its FIRST line.
    Counting a repeat as a second sample would let a scanner raise its own
    sample count by reprocessing a frame, and taking the later line would let
    a second answer overwrite the answer it already gave for that frame.
    `duplicate_frame_ids` is how many ids arrived more than once, and a gate
    reads it: a repeat delivery is a fault, not a free retry.
    """
    truth = {frame["frame_id"]: frame for frame in frames}
    repeats = {}
    for event in events:
        frame_id = event.get("frame_id")
        if frame_id is not None:
            repeats[frame_id] = repeats.get(frame_id, 0) + 1
    duplicate_ids = sum(1 for count in repeats.values() if count > 1)

    yaw = global_yaw_deg(events, truth) if remove_yaw else 0.0
    posed_ids = set()

    moving, settled = [], []
    moving_before, closing_reached = [], False
    missing = 0
    considered = 0
    for event in first_line_per_frame(events):
        frame_id = event.get("frame_id")
        if closing_frame_id is not None and frame_id == closing_frame_id:
            closing_reached = True
        considered += 1
        basis = event.get("basis")
        frame = truth.get(frame_id)
        # A line naming a frame the case never delivered is a sample with no
        # pose. It cannot be scored, and it cannot vanish from the
        # denominator either, so it counts as missing.
        if basis is None or frame is None:
            missing += 1
            continue
        posed_ids.add(frame_id)
        if remove_yaw:
            basis = {key: rotate_about_up(basis[key], -yaw)
                     for key in ("right", "up", "forward")}
        forward_error = angle_between(basis["forward"], frame["forward"])
        right_error = angle_between(basis["right"], frame["right"])
        up_error = angle_between(basis["up"], frame["up"])
        sample = {
            "error": max(forward_error, right_error, up_error),
            "forward": forward_error,
            "right": right_error,
            "up": up_error,
        }
        if float(frame["angular_rate_deg_s"]) > MOVING_RATE_DEG_S:
            moving.append(sample)
            if not closing_reached:
                moving_before.append(sample)
        else:
            settled.append(sample)

    def block(samples):
        errors = [s["error"] for s in samples]
        return {
            "median_deg": _percentile(errors, 50),
            "p95_deg": _percentile(errors, 95),
            "max_deg": float(max(errors)) if errors else None,
            "max_forward_deg": float(max(s["forward"] for s in samples)) if samples else None,
            "max_right_deg": float(max(s["right"] for s in samples)) if samples else None,
            "max_up_deg": float(max(s["up"] for s in samples)) if samples else None,
        }

    over_gate = (sum(1 for s in moving if s["error"] > GATE_OVERLAY_MOVING_P95)
                 + sum(1 for s in settled if s["error"] > GATE_OVERLAY_SETTLED_P95))
    result = {
        "samples": len(moving) + len(settled),
        "missing_fraction": (missing / considered) if considered else None,
        "frames_over_gate": over_gate,
        "duplicate_frame_ids": duplicate_ids,
        "moving": block(moving),
        "settled": block(settled),
    }
    if remove_yaw:
        result["yaw_removed_deg"] = yaw
    if window_ids is not None:
        with_basis = len(posed_ids & window_ids)
        result["frames_in_window"] = len(window_ids)
        result["frames_with_basis"] = with_basis
        result["complete_fraction"] = (with_basis / len(window_ids)) if window_ids else None
    if record_before_closure:
        result["before_closure"] = ({"closing_frame_id": closing_frame_id, "moving": block(moving_before)}
                                    if closing_reached else None)
    return result


def _score_capture(holds: list, captures: list) -> dict:
    """How each hold ended, walking the holds in time order.

    A hold is SATISFIED by the first unclaimed record inside its window whose
    outcome is `accepted` or `already-captured`, and a record is claimed once
    and never counted again. The 1500 ms grace makes consecutive windows
    overlap by most of a hold, so without the claim a single record answers
    for two holds.

    `already-captured` counts because the route revisits directions: an aim
    can land on a dome cell an earlier aim already photographed, and a scanner
    that declines to photograph it twice is right. Issue #54: counting only
    `accepted` failed 26 of the real still case's holds for correct behaviour.
    What the gate asks is that no hold ended in nothing, not that every hold
    produced a new frame, so the two outcomes are reported apart
    (`holds_captured`, `holds_already_covered`) and gated together.
    """
    accepted_total = sum(1 for c in captures if c.get("outcome") == "accepted")
    satisfying = [c for c in captures
                  if c.get("outcome") in ("accepted", "already-captured")]
    claimed = [False] * len(satisfying)
    latencies = []
    captured = already_covered = 0
    for hold in sorted(holds, key=lambda h: int(h["from_ms"])):
        opens, closes = int(hold["from_ms"]), int(hold["to_ms"])
        for position, capture in enumerate(satisfying):
            if claimed[position]:
                continue
            at = int(capture["at"])
            if opens <= at <= closes + CAPTURE_GRACE_MS:
                claimed[position] = True
                latencies.append(at - opens)
                if capture.get("outcome") == "accepted":
                    captured += 1
                else:
                    already_covered += 1
                break
    return {
        "holds": len(holds),
        "holds_satisfied": len(latencies),
        "holds_captured": captured,
        "holds_already_covered": already_covered,
        # The gate reads this one; it is the satisfied count, kept under its
        # original name so a scores.json from either round is comparable.
        "holds_with_capture": len(latencies),
        "latency_ms": {"p95": _percentile(latencies, 95),
                       "max": int(max(latencies)) if latencies else None},
        "accepted_frames": accepted_total,
    }


def _observable_mask(panorama_shape, camera: dict, frames: list) -> np.ndarray:
    """Which raster cells any delivered frame could have seen.

    A cell's direction is taken from ``c_ref`` and each frame's frustum from
    its truth attitude, ignoring parallax, as the definition of the observable
    region says. Identical attitudes are collapsed first: a still route holds
    the same pose for a dozen consecutive frames and they all see the same
    sky. The test is the pinhole one, ``u`` in ``[0, width]`` and ``v`` in
    ``[0, height]``, written without dividing by ``z``.
    """
    height, width = panorama_shape[:2]
    az, alt = _raster_grid(height, width)
    grid_az, grid_alt = np.meshgrid(np.radians(az), np.radians(alt))
    cos_alt = np.cos(grid_alt)
    cells = np.stack([np.sin(grid_az) * cos_alt,
                      np.cos(grid_az) * cos_alt,
                      np.sin(grid_alt)], axis=-1).reshape(-1, 3).astype(np.float32)

    covered = np.zeros(cells.shape[0], dtype=bool)
    if not frames:
        return covered.reshape(height, width)

    poses = np.unique(np.array(
        [list(f["right"]) + list(f["up"]) + list(f["forward"]) for f in frames],
        dtype=np.float64), axis=0).astype(np.float32)
    kx = float(camera["cx"]) / float(camera["fx"])
    ky = float(camera["cy"]) / float(camera["fy"])
    for start in range(0, poses.shape[0], 64):
        batch = poses[start:start + 64]
        z = cells @ batch[:, 6:9].T
        x = cells @ batch[:, 0:3].T
        y = cells @ batch[:, 3:6].T
        inside = (z > 0.0) & (np.abs(x) <= kx * z) & (np.abs(y) <= ky * z)
        covered |= inside.any(axis=1)
    return covered.reshape(height, width)


def _score_coverage(panorama: np.ndarray, camera: dict, frames: list,
                    summary: dict | None) -> dict:
    height, width = panorama.shape[:2]
    _, alt = _raster_grid(height, width)
    weight = np.repeat(np.cos(np.radians(alt))[:, None], width, axis=1)
    painted = panorama[:, :, 3] == 255

    total = float(weight.sum())
    alpha_fraction = float((weight * painted).sum() / total) if total else None

    observable = _observable_mask(panorama.shape, camera, frames)
    # Rows below altitude -10 are outside the observable region by definition;
    # the contract's raster stops exactly at -10, so this only ever matters if
    # the panorama is taller than the contract says.
    observable &= alt[:, None] >= -10.0
    observable_weight = float((weight * observable).sum())
    observable_fraction = (
        float((weight * observable * painted).sum() / observable_weight)
        if observable_weight else None)

    cells_fraction = None
    if summary and summary.get("cells_total"):
        cells_fraction = float(summary.get("cells_covered", 0)) / float(summary["cells_total"])

    return {
        "panorama_alpha_fraction": alpha_fraction,
        "observable_fraction_covered": observable_fraction,
        "cells_covered_fraction": cells_fraction,
    }


# --------------------------------------------------------------------------
# Version 2: the pan route's footprint, the profile and the diagnostics
# --------------------------------------------------------------------------


def delivery_window(case_dir) -> tuple[float, float]:
    """The ``(begin, finish)`` times, in ms, of the actions the replay was given.

    From ``input/actions.jsonl``, which is the case's own record of when the
    user pressed Begin and Finish, and not from anything the scanner reports
    about itself: a scanner that began late or finished early must not get to
    shrink the set of frames it is asked about. A case with no actions file
    (a hand-built one) is every frame.
    """
    actions = _read_jsonl(Path(case_dir) / "input" / "actions.jsonl")
    begin = next((a["t_ms"] for a in actions if a.get("action") == "begin"), None)
    finish = next((a["t_ms"] for a in actions if a.get("action") == "finish"), None)
    return (float("-inf") if begin is None else float(begin),
            float("inf") if finish is None else float(finish))


def footprint_pass(shape, camera: dict, frames: list,
                   first_half_width_deg: float = LIVE_HALF_WIDTH_DEG):
    """The claimed footprint region, and when each cell was first inside a slit.

    Returns ``(region, first_index)``, both shaped like the raster. A frame's
    claimed footprint (RS B2) is the directions in front of the camera whose
    camera-frame coordinates under the truth pose satisfy ``|x / z| <= tan 3``
    degrees and ``|y / z| <= 0.9 tan(long / 2)``: ``y`` is the long axis of
    the portrait image, so its half-extent is ``cy / fy``. ``region`` is the
    union of those over ``frames``. ``first_index`` is, per cell, the index in
    ``frames`` of the first frame whose slit narrowed to ``first_half_width_deg``
    contains it, or -1: the live-fill gate times the central part of the slit
    only, and ``sim.ideal`` times the whole claimed slit. The test is written
    without dividing by ``z``, and parallax is ignored, as for the legacy
    observable region.

    ``frames`` must be in delivery order. Poses are NOT collapsed here, since
    the order is the answer to "first".
    """
    height, width = shape[:2]
    az, alt = _raster_grid(height, width)
    grid_az, grid_alt = np.meshgrid(np.radians(az), np.radians(alt))
    cos_alt = np.cos(grid_alt)
    cells = np.stack([np.sin(grid_az) * cos_alt,
                      np.cos(grid_az) * cos_alt,
                      np.sin(grid_alt)], axis=-1).reshape(-1, 3).astype(np.float32)

    region = np.zeros(cells.shape[0], dtype=bool)
    first = np.full(cells.shape[0], -1, dtype=np.int64)
    if not frames:
        return region.reshape(height, width), first.reshape(height, width)

    poses = np.array([list(f["right"]) + list(f["up"]) + list(f["forward"])
                      for f in frames], dtype=np.float32)
    k_claimed = math.tan(math.radians(FOOTPRINT_HALF_WIDTH_DEG))
    k_first = math.tan(math.radians(first_half_width_deg))
    k_long = FOOTPRINT_LONG_FRACTION * float(camera["cy"]) / float(camera["fy"])
    for start in range(0, poses.shape[0], 32):
        batch = poses[start:start + 32]
        z = cells @ batch[:, 6:9].T
        x = np.abs(cells @ batch[:, 0:3].T)
        y = np.abs(cells @ batch[:, 3:6].T)
        along = (z > 0.0) & (y <= k_long * z)
        region |= (along & (x <= k_claimed * z)).any(axis=1)
        inside = along & (x <= k_first * z)
        hit = inside.any(axis=1) & (first < 0)
        first[hit] = start + inside[hit].argmax(axis=1)
    return region.reshape(height, width), first.reshape(height, width)


def quat_to_matrix(q) -> np.ndarray:
    """The rotation matrix of a ``[w, x, y, z]`` quaternion, camera to world.

    The camera frame is x right, y up, looking along -z, so the columns are
    ``right``, ``up`` and ``-forward`` (CONTRACT.md "Frames and units").
    """
    w, x, y, z = (float(v) for v in q)
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if norm == 0.0:
        raise ValueError("the zero quaternion is not a rotation")
    w, x, y, z = w / norm, x / norm, y / norm, z / norm
    return np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
        [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
        [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)],
    ])


def matrix_to_quat(matrix) -> list:
    """The ``[w, x, y, z]`` quaternion of a rotation matrix, ``w >= 0``."""
    m = np.asarray(matrix, dtype=np.float64)
    trace = float(m[0, 0] + m[1, 1] + m[2, 2])
    if trace > 0.0:
        s = math.sqrt(trace + 1.0) * 2.0
        q = [0.25 * s, (m[2, 1] - m[1, 2]) / s, (m[0, 2] - m[2, 0]) / s,
             (m[1, 0] - m[0, 1]) / s]
    elif m[0, 0] > m[1, 1] and m[0, 0] > m[2, 2]:
        s = math.sqrt(1.0 + m[0, 0] - m[1, 1] - m[2, 2]) * 2.0
        q = [(m[2, 1] - m[1, 2]) / s, 0.25 * s, (m[0, 1] + m[1, 0]) / s,
             (m[0, 2] + m[2, 0]) / s]
    elif m[1, 1] > m[2, 2]:
        s = math.sqrt(1.0 + m[1, 1] - m[0, 0] - m[2, 2]) * 2.0
        q = [(m[0, 2] - m[2, 0]) / s, (m[0, 1] + m[1, 0]) / s, 0.25 * s,
             (m[1, 2] + m[2, 1]) / s]
    else:
        s = math.sqrt(1.0 + m[2, 2] - m[0, 0] - m[1, 1]) * 2.0
        q = [(m[1, 0] - m[0, 1]) / s, (m[0, 2] + m[2, 0]) / s,
             (m[1, 2] + m[2, 1]) / s, 0.25 * s]
    norm = math.sqrt(sum(float(v) * float(v) for v in q))
    q = [float(v) / norm for v in q]
    return q if q[0] >= 0.0 else [-v for v in q]


def truth_matrix(frame: dict) -> np.ndarray:
    """A trajectory frame's camera-to-world rotation, ``[right, up, -forward]``."""
    return np.column_stack([np.asarray(frame["right"], dtype=np.float64),
                            np.asarray(frame["up"], dtype=np.float64),
                            -np.asarray(frame["forward"], dtype=np.float64)])


def rotation_angle_deg(matrix) -> float:
    """The angle of a rotation matrix in degrees.

    ``atan2`` of the sine and cosine rather than ``acos`` of the cosine alone:
    near zero ``acos`` has no precision left, and the loop gate lives at a
    quarter of a degree where an ideal result reads zero.
    """
    m = np.asarray(matrix, dtype=np.float64)
    sine = 0.5 * float(np.linalg.norm([m[2, 1] - m[1, 2], m[0, 2] - m[2, 0],
                                       m[1, 0] - m[0, 1]]))
    cosine = 0.5 * (float(m[0, 0] + m[1, 1] + m[2, 2]) - 1.0)
    return math.degrees(math.atan2(sine, cosine))


def _floats(values, size: int):
    """``values`` as a float64 vector of ``size`` with ``None`` as NaN, or ``None``."""
    if not isinstance(values, list) or len(values) != size:
        return None
    try:
        return np.array([math.nan if v is None else float(v) for v in values],
                        dtype=np.float64)
    except (TypeError, ValueError):
        return None


def _parse_horizon_v2(raw: dict) -> dict:
    """The version 2 ``horizon.json`` as arrays.

    A file that does not parse (a missing array, a wrong length) is an EMPTY
    boundary rather than an exception: every bin Unknown at 90, no polyline,
    and ``note`` says what was wrong. Silence is not a flat horizon, and a
    scanner that wrote something unreadable has measured nothing.
    """
    profile = _floats(raw.get("profile"), PROFILE_BINS)
    traced = _floats(raw.get("profile_traced"), PROFILE_BINS)
    state = _floats(raw.get("profile_state"), PROFILE_BINS)
    points = []
    for point in raw.get("points") or []:
        try:
            points.append((float(point["az"]) % 360.0, float(point["alt"])))
        except (KeyError, TypeError, ValueError):
            points = None
            break
    if profile is None or traced is None or state is None or points is None:
        note = ("horizon.json version 2 is unreadable (profile, profile_traced, "
                f"profile_state of {PROFILE_BINS} entries and a points list "
                "of az and alt are required): scored as an empty boundary")
        return {"profile": np.full(PROFILE_BINS, 90.0),
                "traced": np.full(PROFILE_BINS, math.nan),
                "state": np.full(PROFILE_BINS, STATE_UNKNOWN, dtype=np.int64),
                "points": [], "tau": None, "note": note, "hedge_deg": 0.0}
    hedge = raw.get("hedge_deg")
    hedge = float(hedge) if isinstance(hedge, (int, float)) and not isinstance(hedge, bool) and math.isfinite(hedge) and hedge > 0 else 0.0
    return {"profile": profile, "traced": traced,
            "state": np.nan_to_num(state, nan=STATE_UNKNOWN).astype(np.int64),
            "points": points, "tau": raw.get("tau"), "note": None, "hedge_deg": hedge}


def _polyline_alt(points: list, az) -> np.ndarray | None:
    """The published polyline at ``az``: linear between points, wrapped at 360.

    The same reading the planner gives a stored horizon. ``None`` for a
    polyline with no points, which has no altitude anywhere.
    """
    if not points:
        return None
    ordered = sorted(points)
    return np.interp(np.asarray(az, dtype=np.float64) % 360.0,
                     [p[0] for p in ordered], [p[1] for p in ordered],
                     period=360.0)


def _parse_visibility(raw: dict | None):
    """``(visible, footprint_top)`` as 720-long arrays, or ``None`` without a file."""
    if not raw:
        return None
    visible = raw.get("visible")
    top = _floats(raw.get("footprint_top_deg"), PROFILE_BINS)
    if not isinstance(visible, list) or len(visible) != PROFILE_BINS or top is None:
        raise ValueError("visibility.json needs 720 visible flags and 720 "
                         "footprint_top_deg values")
    return np.array([bool(v) for v in visible], dtype=bool), top


def _measured_dark_bins(visible: np.ndarray, state: np.ndarray) -> list[dict]:
    """The not-visible bins the scanner published as Measured, each with its circular distance in bins to the nearest visible bin (None when no bin is visible)."""
    visible_at = np.flatnonzero(visible)
    out = []
    for bin_index in np.flatnonzero(~visible & (state == STATE_MEASURED)):
        if visible_at.size == 0:
            distance = None
        else:
            gap = np.abs(visible_at - bin_index)
            distance = int(np.minimum(gap, PROFILE_BINS - gap).min())
        out.append({"bin": int(bin_index), "distance_bins": distance})
    return out


def _deep_dark_bins(dark_bins: list[dict]) -> int:
    """How many of the not-visible Measured bins ``_measured_dark_bins`` lists are beyond the fringe: no visible bin at all, or one farther than
    ``UNOBSERVABLE_FRINGE_BINS`` half-degree bins away (#1417). The gate ``unknown_where_unobservable`` is that count being zero."""
    return sum(1 for b in dark_bins if b["distance_bins"] is None or b["distance_bins"] > UNOBSERVABLE_FRINGE_BINS)


def _truth_bin_boundary(truth: np.ndarray, owner: np.ndarray) -> np.ndarray:
    """A, the maximum of the 0.1-degree truth over each of the 720 bins."""
    boundary = np.zeros(PROFILE_BINS, dtype=np.float64)
    np.maximum.at(boundary, owner, truth)
    return boundary


def _false_open(truth: np.ndarray, alt: np.ndarray, resolved: np.ndarray, owner: np.ndarray,
                limit_deg: float = FALSE_OPEN_LIMIT_DEG) -> dict:
    """#1492: how far below the truth each Measured bin publishes, counted per bin.

    ``truth`` and ``alt`` are on the truth's own azimuths (``alt`` is the
    published polyline sampled there), ``resolved`` marks the samples whose
    bin is Measured, ``owner`` maps a sample to its profile bin. A sample's
    deficit is ``truth - alt``: positive means the published floor is LOWER
    than the obstruction, which is the unsafe direction. A bin's deficit is
    the largest of its samples, so a bin with one bad sample is a false-open
    bin. Only Measured bins count; a bin published closed is not an error
    however far its traced altitude was from the truth. The gate
    ``false_open_max_deg`` is ``bins_over_limit == 0``.

    ``max_deg`` is the worst bin's deficit, ``None`` when no bin is Measured,
    and ``worst_bin`` that bin's index. ``bins`` lists the bins over the
    limit, so a report can say where.
    """
    deficit = np.full(PROFILE_BINS, -np.inf)
    sample_deficit = truth - alt
    np.maximum.at(deficit, owner[resolved], sample_deficit[resolved])
    measured = np.isfinite(deficit)
    over = measured & (deficit > limit_deg)
    out = {
        "limit_deg": limit_deg,
        "measured_bins": int(measured.sum()),
        "bins_over_limit": int(over.sum()),
        "bins": [int(i) for i in np.flatnonzero(over)],
        "max_deg": float(deficit[measured].max()) if measured.any() else None,
        "worst_bin": int(np.argmax(np.where(measured, deficit, -np.inf))) if measured.any() else None,
    }
    for step_deg in FALSE_OPEN_COUNT_STEPS_DEG:
        out[f"bins_gt_{step_deg:g}"] = int((measured & (deficit > step_deg)).sum())
    return out


def _score_horizon_v2(reference: dict, parsed: dict, visibility) -> dict:
    """The version 2 boundary: the polyline over Measured bins, and the profile.

    The polyline is sampled at the truth's own 0.1-degree azimuths and graded
    only where the bin under it is Measured: a bin the scanner blocked at 90
    because it could not say is not a measurement, and grading the polyline
    there would punish the honesty the profile exists to express.

    ``expected`` is the bins a perfect scanner is asked to have Measured:
    visible, with the boundary plus 6 degrees inside the footprint top. It
    feeds ``measured_share`` and decides which test obstacles can be missed.
    """
    truth_raw = np.asarray(reference["alt_max"], dtype=np.float64)
    truth_bins = int(reference.get("bins", truth_raw.size))
    truth = np.clip(truth_raw, 0.0, 90.0)
    step = 360.0 / truth_bins
    centres = (np.arange(truth_bins) + 0.5) * step
    owner = np.minimum((centres / PROFILE_BIN_DEG).astype(np.int64), PROFILE_BINS - 1)
    state = parsed["state"]

    polyline = _polyline_alt(parsed["points"], centres)
    resolved = (state == STATE_MEASURED)[owner]
    if polyline is None:
        # No polyline means no altitude anywhere: nothing is graded as
        # measured, and the profile check below cannot pass.
        alt = np.zeros(truth_bins)
        resolved = np.zeros(truth_bins, dtype=bool)
    else:
        alt = polyline

    visible = top = None
    if visibility is not None:
        visible, top = visibility
    boundary = _truth_bin_boundary(truth, owner)
    expected = None
    if visible is not None:
        expected = (visible & np.isfinite(top)
                    & (boundary + SKY_ABOVE_MEASURED_DEG <= top))

    # S48: a bin whose truth range exceeds GATE_HORIZON_P99 cannot be both
    # Measured and within the gate at every sample: a Measured bin's profile is
    # the maximum the tracer saw in it (binProfile takes the maximum of the
    # bin's columns), so the conservative polyline there is the bin maximum.
    # Every sample of such a bin is graded against the truth maximum over the
    # bin, which is the value a conservative profile is required to publish.
    bin_low = np.full(PROFILE_BINS, np.inf)
    np.minimum.at(bin_low, owner, truth)
    steep_bin = (boundary - bin_low) > GATE_HORIZON_P99
    steep_sample = steep_bin[owner]
    graded_truth = np.where(steep_sample, boundary[owner], truth)
    steep_measured = steep_bin & (state == STATE_MEASURED)

    # A scan that declares ``hedge_deg`` published each Measured bin as far as it could place it (#1058): within that many degrees of azimuth of a
    # taller edge a bin may publish the taller altitude, and that raise is the claim, not an error. So a sample is graded against the band from its own
    # truth up to the truth's maximum over the strip, and is an error only outside it: below the truth (a false open, the unsafe direction) or above the
    # strip's maximum. A scan with no ``hedge_deg`` has a band of one value and is graded as it always was.
    hedge_bins = int(math.ceil(parsed.get("hedge_deg", 0.0) / PROFILE_BIN_DEG - 1e-9))
    strip_boundary = boundary
    for shift in range(1, hedge_bins + 1):
        strip_boundary = np.maximum(strip_boundary, np.maximum(np.roll(boundary, shift), np.roll(boundary, -shift)))
    band_top = np.maximum(graded_truth, strip_boundary[owner]) if hedge_bins else graded_truth
    signed = alt[resolved] - np.clip(alt[resolved], graded_truth[resolved], band_top[resolved])
    absolute = np.abs(signed)

    cell = math.radians(HORIZON_CELL_DEG)
    alt_centres = np.arange(0.0, 90.0, HORIZON_CELL_DEG) + HORIZON_CELL_DEG / 2.0
    cos_cumulative = np.concatenate(
        [[0.0], np.cumsum(np.cos(np.radians(alt_centres)) * cell * cell)])
    column_sr = float(cos_cumulative[-1])
    below_truth = _area_below(cos_cumulative, alt_centres, truth[resolved])
    below_measured = _area_below(cos_cumulative, alt_centres, alt[resolved])
    difference = below_truth - below_measured
    unresolved_samples = np.isin(state, UNRESOLVED_STATES)[owner]

    # Rounded to 1e-9 degree before the obstacle rule: a deficit of exactly one
    # degree must not depend on the last bit of an interpolation.
    obstacles = _score_obstacles(
        reference, truth_bins, step, np.round(alt, 9), resolved, PROFILE_BINS,
        expected=None if expected is None else expected[owner])
    missed = [o["id"] for o in obstacles if o["missed"]]

    steps = int(round(NORTH_OFFSET_LIMIT_DEG / step))
    north_offset = None
    best_mean = None
    for shift in sorted(range(-steps, steps + 1), key=lambda k: (abs(k), k)):
        rolled_alt = np.roll(alt, -shift)
        rolled_resolved = np.roll(resolved, -shift)
        if not rolled_resolved.any():
            continue
        mean = float(np.abs(rolled_alt[rolled_resolved] - truth[rolled_resolved]).mean())
        if best_mean is None or mean < best_mean:
            best_mean, north_offset = mean, shift * step

    # G1 at the bin edges, and at any vertex inside a bin: between vertices the
    # line is linear, so its lowest point over a bin is at one of those.
    edges = np.arange(PROFILE_BINS) * PROFILE_BIN_DEG
    if polyline is None:
        below = PROFILE_BINS
    else:
        profile = parsed["profile"]
        left = _polyline_alt(parsed["points"], edges)
        right = _polyline_alt(parsed["points"], edges + PROFILE_BIN_DEG)
        low = (left < profile - 1e-6) | (right < profile - 1e-6)
        for point_az, point_alt in parsed["points"]:
            bin_index = min(int(point_az / PROFILE_BIN_DEG), PROFILE_BINS - 1)
            if point_alt < profile[bin_index] - 1e-6:
                low[bin_index] = True
        below = int(low.sum())

    counts = {STATE_NAMES[code]: int(np.count_nonzero(state == code))
              for code in STATE_NAMES}
    share = unobservable = None
    if expected is not None:
        wanted = int(expected.sum())
        settled = int((expected & np.isin(state, SETTLED_STATES)).sum())
        share = {"expected": wanted, "settled": settled,
                 "share": (settled / wanted) if wanted else None}
        dark = ~visible
        dark_total = int(dark.sum())
        dark_measured = int((dark & (state == STATE_MEASURED)).sum())
        dark_bins = _measured_dark_bins(visible, state)
        unobservable = {"not_visible": dark_total, "measured": dark_measured,
                        "share": (dark_measured / dark_total) if dark_total else None,
                        "bins": dark_bins,
                        "deep": _deep_dark_bins(dark_bins)}

    return {
        "version": 2,
        "truth_bins": truth_bins,
        "measured_bins": PROFILE_BINS,
        "measured_resolution_deg": PROFILE_BIN_DEG,
        "signed_error_deg": {
            "median": float(np.median(signed)) if signed.size else None,
            "p95": _percentile(absolute, 95),
            "p99": _percentile(absolute, 99),
            "max": float(absolute.max()) if absolute.size else None,
        },
        "error_samples": int(absolute.size),
        "steep_bins_graded": int(steep_measured.sum()),
        "empty_measured": not bool(resolved.any()),
        "visible_bins": None if visible is None else int(visible.sum()),
        "states": counts,
        "unresolved_bins": int(np.isin(state, UNRESOLVED_STATES).sum()),
        "below_profile_bins": below,
        "polyline_points": len(parsed["points"]),
        "tau": parsed["tau"],
        "measured_share": share,
        "unknown_where_unobservable": unobservable,
        "false_open_sr": float(np.clip(difference, 0.0, None).sum()),
        "false_open": _false_open(truth, alt, resolved, owner),
        "false_blocked_sr": float(np.clip(-difference, 0.0, None).sum()),
        "unresolved_sr": float(np.count_nonzero(unresolved_samples) * column_sr),
        "obstacles": obstacles,
        "missed_obstructions": missed,
        "north_offset_deg": north_offset,
        "note": parsed["note"] or (
            "truth alt_max clipped to [0, 90]; the polyline is graded at the "
            "truth's own azimuths over Measured bins only"),
    }


def _landmark_footprint(landmarks: list, scene: dict, c_ref: np.ndarray,
                        region: np.ndarray) -> list:
    """Landmarks with ``observable`` narrowed to the claimed footprint (7.6).

    A slit painter paints a band, so a landmark outside the band is not
    omitted, it was never asked for. Expected is: observable from ``c_ref``
    AND the whole disc, grown by 1.5 degrees, inside the footprint region. The
    region comes from the route's frusta and the truth poses, never from the
    scanner's alpha: a scanner must not be able to narrow its own exam. Each
    entry gains ``in_footprint`` so a report can say why a landmark is not
    expected.
    """
    radii = {lm["id"]: float(lm["radius_deg"]) for lm in scene.get("landmarks", [])}
    for lm in scene.get("surface_landmarks", []):
        distance = float(np.linalg.norm(np.asarray(lm["centre"], dtype=np.float64) - c_ref))
        radii[lm["id"]] = math.degrees(math.atan2(float(lm["radius_m"]), distance))
    height, width = region.shape
    angles = np.linspace(0.0, 2.0 * math.pi, 24, endpoint=False)

    def inside(az: float, alt: float, radius: float) -> bool:
        centre = sky_vector(az, alt)
        helper = (np.array([0.0, 0.0, 1.0]) if abs(centre[2]) < 0.99
                  else np.array([1.0, 0.0, 0.0]))
        u = np.cross(centre, helper)
        u /= np.linalg.norm(u)
        v = np.cross(centre, u)
        rho = math.radians(radius)
        probes = [centre] + [math.cos(rho) * centre
                             + math.sin(rho) * (math.cos(t) * u + math.sin(t) * v)
                             for t in angles]
        for probe in probes:
            probe_az, probe_alt = sky_angles(probe)
            row = int(round((PANORAMA_ALT_TOP - probe_alt) / PANORAMA_ALT_SPAN
                            * max(height - 1, 1)))
            column = int(probe_az / 360.0 * width) % width
            if not 0 <= row < height or not region[row, column]:
                return False
        return True

    narrowed = []
    for landmark in landmarks:
        radius = radii.get(landmark["id"], 0.0) + LANDMARK_FOOTPRINT_MARGIN_DEG
        covered = inside(float(landmark["az"]), float(landmark["alt"]), radius)
        entry = dict(landmark)
        entry["in_footprint"] = covered
        entry["observable"] = bool(landmark["observable"]) and covered
        narrowed.append(entry)
    return narrowed


def _heading_of_quat(q) -> float:
    """The azimuth of the optical axis of a camera-to-world quaternion."""
    forward = -quat_to_matrix(q)[:, 2]
    return math.degrees(math.atan2(forward[0], forward[1]))


def _score_loop(diagnostics: dict | None, truth: dict) -> dict:
    """The loop-closure residual against the truth poses (RS m4).

    ``qinv(q_early) q_late`` from the keyframes ``loop.match`` names, against
    the same relative rotation between their truth poses, as the angle of the
    rotation that carries one onto the other. A relative rotation is
    unchanged by any yaw applied to the whole world, so a result with the
    wrong north is not charged for it here. Closure by the gyro, or no
    closure, has no image match to measure and is reported as such.

    ``match_zncc`` and ``why`` are the report's ``loop.matchZncc`` and
    ``loop.why`` copied through, reported and gated by nothing (WP 16.3): how
    well the closure match read (the settled match's when the ring closed by
    image, otherwise the best refused read that reached the zncc test) and,
    for a ring that did not close by image, the reason. Each is null when the
    diagnostics do not carry it, which is every result written before the
    keys existed, and null when it is not a number or a string. The match
    floor is not in the diagnostics (``ACCEPT.closureZnccMin`` is provisional
    and lives in the scanner), so there is no margin here: a second copy of
    that number would be one nothing keeps.
    """
    loop = (diagnostics or {}).get("loop") or {}
    block = {"closed": bool(loop.get("closed")), "method": loop.get("method"),
             "match": loop.get("match"), "residual_deg": None, "note": None,
             "match_zncc": _number_or_none(loop.get("match_zncc")),
             "why": loop.get("why") if isinstance(loop.get("why"), str) else None}
    match = loop.get("match")
    if not match:
        return block
    try:
        keyframes = {int(k["id"]): k for k in diagnostics.get("keyframes") or []}
        early, late = keyframes[int(match["early_kf"])], keyframes[int(match["late_kf"])]
        reported = quat_to_matrix(early["q"]).T @ quat_to_matrix(late["q"])
        actual = truth_matrix(truth[early["frame_id"]]).T @ truth_matrix(truth[late["frame_id"]])
        block["residual_deg"] = rotation_angle_deg(reported.T @ actual)
    except (KeyError, TypeError, ValueError) as error:
        block["note"] = f"loop.match could not be resolved to truth poses: {error!r}"
    return block


def _horizontal_rate(frames: list, index: int) -> float:
    """The rate the view turns toward its ``right`` at ``frames[index]``, degrees per second.

    The truth forward axis's motion between the neighbouring frames along the
    frame's own right axis: the quantity the simulator's rolling shutter scales
    by (``frames_post.horizontal_rate_deg_s``), read from the written
    trajectory because the scorer has no trajectory object.
    """
    lo, hi = max(index - 1, 0), min(index + 1, len(frames) - 1)
    span_s = (float(frames[hi]["t_capture_ms"]) - float(frames[lo]["t_capture_ms"])) / 1000.0
    if hi == lo or span_s <= 0.0:
        return 0.0
    moved = np.asarray(frames[hi]["forward"], dtype=np.float64) - np.asarray(frames[lo]["forward"], dtype=np.float64)
    return math.degrees(float(moved @ np.asarray(frames[index]["right"], dtype=np.float64))) / span_s


def _effective_fx(camera: dict, readout_ms: float, frames: list, keyframe_ids) -> float:
    """The truth fx as the delivered frames show it over the ring's keyframes (S49).

    ``frames`` is the truth trajectory in time order; ``keyframe_ids`` the
    frames the scanner kept, in keyframe order (every frame when it kept none).
    Equal to ``camera["fx"]`` exactly when the case has no rolling shutter.
    """
    fx = float(camera["fx"])
    if not readout_ms or len(frames) < 2:
        return fx
    index = {f["frame_id"]: i for i, f in enumerate(frames)}
    chosen = [index[k] for k in keyframe_ids if k in index]
    if len(chosen) < 2:
        chosen = list(range(len(frames)))
    h_fov = 2.0 * math.degrees(math.atan2(float(camera["width"]) / 2.0, fx))
    rates = [_horizontal_rate(frames, i) for i in chosen]
    steps = [rotation_angle_deg(truth_matrix(frames[a]).T @ truth_matrix(frames[b]))
             for a, b in zip(chosen, chosen[1:])]
    return frames_post.effective_focal(fx, rates, steps, readout_ms, h_fov)


def _score_focal(diagnostics: dict | None, camera: dict, readout_ms: float = 0.0,
                 frames: list | None = None) -> dict:
    """The focal error, as a fraction, against the focal the scan could know (S49).

    The effective focal is the one a ring of the delivered frames closes at
    (``frames_post.effective_focal``), equal to the truth fx when the case has
    no rolling shutter. Only a scan whose loop closed by image measures it. A
    scan that closed by gyro, or did not close, never saw the ring's warp, so
    it is graded against the truth fx (#1062). ``error_fraction`` is
    ``|f_norm x short px - reference| / reference`` for that reference, which
    ``graded_against`` names, and is what ``focal_err_lt_0_5pct`` grades. The
    error against the truth fx itself is always reported beside it as
    ``error_fraction_true_fx``.

    ``f_lock_error_fraction`` and ``f_lock_error_fraction_true_fx`` (WP 16.3)
    are the same two fractions for the focal the ring's lock held when the
    closure started, reported and gated by nothing, against the same
    references. The report's ``f_norm`` is the closed focal after an image
    closure, and its ``closure_pct`` is ``(fClosed / fLock - 1) * 100``, in
    percent, so the lock is ``f_norm / (1 + closure_pct / 100)`` exactly. A
    ``closure_pct`` that is present and null (closed by gyro, or not closed)
    means no closure moved the focal: the lock IS ``f_norm``, and the two
    fractions equal ``error_fraction`` and ``error_fraction_true_fx``. A
    diagnostics with no ``closure_pct`` key (written before it existed) says
    nothing about the lock, and so does a value that cannot be a closure (not
    a number, or at or under -100): both fractions are null.
    """
    focal = (diagnostics or {}).get("focal") or {}
    closed_by_image = ((diagnostics or {}).get("loop") or {}).get("method") == "image"
    short_px = float(min(camera["width"], camera["height"]))
    keyframe_ids = [k.get("frame_id") for k in ((diagnostics or {}).get("keyframes") or [])
                    if isinstance(k, dict)]
    effective = _effective_fx(camera, readout_ms, frames or [], keyframe_ids)
    graded_against = "effective_fx" if closed_by_image else "truth_fx"
    block = {"f_norm": focal.get("f_norm"), "short_px": short_px,
             "truth_fx": float(camera["fx"]), "effective_fx": effective,
             "state": focal.get("state"), "graded_against": graded_against,
             "error_fraction": None, "error_fraction_true_fx": None,
             "f_lock_error_fraction": None, "f_lock_error_fraction_true_fx": None}
    if isinstance(block["f_norm"], (int, float)) and not isinstance(block["f_norm"], bool):
        measured = float(block["f_norm"]) * short_px
        reference = block[graded_against]
        block["error_fraction"] = abs(measured - reference) / reference
        block["error_fraction_true_fx"] = abs(measured - block["truth_fx"]) / block["truth_fx"]
        lock = _lock_px(measured, focal)
        if lock is not None:
            block["f_lock_error_fraction"] = abs(lock - reference) / reference
            block["f_lock_error_fraction_true_fx"] = abs(lock - block["truth_fx"]) / block["truth_fx"]
    return block


def _lock_px(closed_px: float, focal: dict) -> float | None:
    """The lock's focal in pixels from the report's focal block, or None when it cannot be told (``_score_focal``)."""
    if "closure_pct" not in focal:
        return None
    percent = focal["closure_pct"]
    if percent is None:
        return closed_px
    percent = _number_or_none(percent)
    if percent is None or percent <= -100.0:
        return None
    return closed_px / (1.0 + percent / 100.0)


def _score_north(diagnostics: dict | None, truth: dict) -> dict:
    """The north error: the circular mean of heading(q) minus truth heading.

    Over the diagnostics keyframes whose frame the case delivered. The
    reported ``sigma_deg`` is carried beside it, because the honesty gate asks
    whether the scanner knew how wrong it was.
    """
    north = (diagnostics or {}).get("north")
    sigma = north.get("sigma_deg") if isinstance(north, dict) else None
    block = {"error_deg": None, "keyframes": 0, "reported": isinstance(north, dict),
             "sigma_deg": float(sigma) if isinstance(sigma, (int, float)) else None}
    sin_sum = cos_sum = 0.0
    for keyframe in (diagnostics or {}).get("keyframes") or []:
        if not isinstance(keyframe, dict):
            continue
        frame = truth.get(keyframe.get("frame_id"))
        if frame is None:
            continue
        try:
            reported = _heading_of_quat(keyframe["q"])
        except (KeyError, TypeError, ValueError):
            continue
        actual = _heading_deg(frame["forward"])
        if actual is None:
            continue
        difference = math.radians(reported - actual)
        sin_sum += math.sin(difference)
        cos_sum += math.cos(difference)
        block["keyframes"] += 1
    if block["keyframes"]:
        block["error_deg"] = math.degrees(math.atan2(sin_sum, cos_sum))
    return block


def _score_live_fill(first_seen_path: Path, diagnostics: dict | None,
                     first_index: np.ndarray, window: list) -> dict:
    """Per raster cell, how long after the slit reached it the scanner said so.

    From the first delivered frame whose central 2-degree slit contains the
    cell, to ``begin_ms + first_seen x 100``. A cell the scan entered and the
    scanner never reported seen counts 10 000 ms, so omission is a number and
    not a missing sample. Under the frozen replay clock this grades
    keyframe-selection latency only, not compute (RS m2).
    """
    block = {"cells": int(np.count_nonzero(first_index >= 0)), "never": None,
             "p95_ms": None, "median_ms": None, "max_ms": None, "note": None}
    begin = (diagnostics or {}).get("begin_ms")
    if not first_seen_path.is_file():
        block["note"] = "no first_seen.bin"
        return block
    if not isinstance(begin, (int, float)) or isinstance(begin, bool):
        block["note"] = "diagnostics.json carries no begin_ms"
        return block
    data = first_seen_path.read_bytes()
    wanted = 2 * PANORAMA_HEIGHT * PANORAMA_WIDTH
    if len(data) != wanted:
        block["note"] = (f"first_seen.bin is {len(data)} bytes, not {wanted} "
                         f"({PANORAMA_WIDTH} x {PANORAMA_HEIGHT} little-endian uint16)")
        return block
    seen = np.frombuffer(data, dtype="<u2").reshape(PANORAMA_HEIGHT, PANORAMA_WIDTH)
    entered = first_index >= 0
    times = np.array([float(f["t_capture_ms"]) for f in window], dtype=np.float64)
    first_ms = (times[np.where(entered, first_index, 0)] if times.size
                else np.zeros(first_index.shape))
    reported = float(begin) + FIRST_SEEN_UNIT_MS * seen.astype(np.float64)
    delay = np.where(seen > 0, reported - first_ms, LIVE_FILL_NEVER_MS)[entered]
    block["never"] = int(np.count_nonzero((seen == 0) & entered))
    if delay.size:
        block["p95_ms"] = _percentile(delay, 95)
        block["median_ms"] = _percentile(delay, 50)
        block["max_ms"] = float(delay.max())
    return block


# --------------------------------------------------------------------------
# Gates
# --------------------------------------------------------------------------


def _below(value, threshold) -> bool:
    return value is not None and value < threshold


def _gates(landmarks: dict, horizon: dict, overlay: dict, capture: dict,
           coverage: dict) -> dict:
    # A percentile over an empty group is not a pass. Where evidence was
    # expected and none arrived, the gate fails; where a group is empty
    # because the route never produced one (a still case has no fast pan), the
    # gate is vacuously true. `samples == 0` tells the two apart.
    expected_landmarks = landmarks["expected"] > 0
    errors = landmarks["errors_deg"]
    worst_overlay = max((value for value in (overlay["settled"]["max_deg"],
                                             overlay["moving"]["max_deg"])
                         if value is not None), default=None)
    gates = {
        "landmarks_p95_lt_0_5": (_below(errors["p95"], GATE_LANDMARK_P95)
                                 if expected_landmarks else True),
        "landmarks_p99_lt_1": (_below(errors["p99"], GATE_LANDMARK_P99)
                               if expected_landmarks else True),
        "no_omissions": not landmarks["omitted"],
        "no_duplicates": not landmarks["duplicated"],
        "horizon_p95_lt_1": _below(horizon["signed_error_deg"]["p95"], GATE_HORIZON_P95),
        "no_missed_obstructions": not horizon["missed_obstructions"],
        "no_unresolved_boundary": horizon["unresolved_sr"] == 0.0,
        "overlay_settled_p95_lt_0_5": (
            overlay["samples"] > 0
            and (overlay["settled"]["p95_deg"] is None
                 or overlay["settled"]["p95_deg"] < GATE_OVERLAY_SETTLED_P95)),
        "overlay_moving_p95_lt_1": (
            overlay["samples"] > 0
            and (overlay["moving"]["p95_deg"] is None
                 or overlay["moving"]["p95_deg"] < GATE_OVERLAY_MOVING_P95)),
        # The one gate no percentile can reach. `frames_over_gate` stays
        # informational: it counts samples over their own class's p95
        # threshold, which is a diagnostic, while this is the limit past which
        # a single frame is a failing result.
        "overlay_max_lt_10": (overlay["samples"] > 0
                              and worst_overlay is not None
                              and worst_overlay < GATE_OVERLAY_MAX),
        "no_duplicate_frames": overlay["duplicate_frame_ids"] == 0,
        "capture_p95_le_1500": (
            capture["latency_ms"]["p95"] is not None
            and capture["latency_ms"]["p95"] <= GATE_CAPTURE_P95_MS
        ) if capture["holds"] else True,
        "every_hold_captured": capture["holds_with_capture"] == capture["holds"],
        "coverage_ge_0_95": (coverage["observable_fraction_covered"] is not None
                             and coverage["observable_fraction_covered"] >= GATE_COVERAGE),
    }
    gates["pass"] = all(gates.values())
    return gates


def _error_below(horizon: dict, key: str, limit: float) -> bool:
    """The percentile rule of the boundary gates: ``key`` of the error is below ``limit``.

    An empty Measured set passes only where nothing was asked for (fewer than
    EMPTY_MEASURED_VISIBLE_BINS visible bins). Without a visibility file every
    bin is taken as visible: a missing file is no reason to excuse a result
    that measured nothing.
    """
    visible = horizon["visible_bins"]
    asked_for_something = (PROFILE_BINS if visible is None else visible) >= EMPTY_MEASURED_VISIBLE_BINS
    errors = horizon["signed_error_deg"]
    if horizon["empty_measured"]:
        return not asked_for_something
    return errors[key] is not None and errors[key] < limit - GATE_EPSILON


def _gates_v2(gates: dict, *, pan: bool, horizon: dict, overlay: dict,
              coverage: dict, flags: dict, compass_bias: bool, has_diagnostics: bool,
              loop: dict | None, focal: dict | None, north: dict | None,
              live: dict | None) -> dict:
    """The legacy gates, amended and extended for version 2 (spec 7.6).

    ``gates`` is `_gates`' answer. A gate that does not apply to this case is
    absent rather than true, so a table of gates lists exactly what graded the
    case. The two hold gates are the exception on a pan route: there is no
    hold to photograph on a route that only turns, so they stay in the table,
    vacuously true, and ``capture`` still reports what the scanner logged.
    The two overlay gates that compare against a still pose are retired there
    (RS B3) and are removed, with their numbers still in ``overlay``.
    """
    gates = dict(gates)
    gates.pop("pass", None)

    if pan:
        gates.pop("overlay_settled_p95_lt_0_5", None)
        gates.pop("overlay_max_lt_10", None)
        gates["capture_p95_le_1500"] = True
        gates["every_hold_captured"] = True
        footprint = coverage.get("footprint_fraction_covered")
        gates["coverage_ge_0_95"] = footprint is not None and footprint >= GATE_COVERAGE
        complete = overlay.get("complete_fraction")
        gates["overlay_complete"] = complete is not None and complete >= GATE_OVERLAY_COMPLETE
        # #1060: before its ring closes a chain carries a scale error nothing
        # can observe; the closure measures it, and the gate reads the moving
        # overlay after that measurement is taken out (see _ring_scaled_events).
        moving = (overlay.get("after_ring_scale") or overlay)["moving"]
        gates["overlay_moving_p95_lt_1"] = (
            overlay["samples"] > 0
            and (moving["p95_deg"] is None or moving["p95_deg"] < GATE_OVERLAY_MOVING_P95))

    if horizon.get("version") == 2:
        gates["horizon_p95_lt_1"] = _error_below(horizon, "p95", GATE_HORIZON_P95)
        gates["never_below_profile"] = horizon["below_profile_bins"] == 0
        gates["measured_is_honest"] = _error_below(horizon, "p99", GATE_HORIZON_P99)
        if flags["daylight"] and flags["still_pivot"]:
            share = horizon["measured_share"]
            gates["measured_share"] = (
                share is not None
                and (share["share"] is None or share["share"] >= GATE_MEASURED_SHARE))
        false_open = horizon.get("false_open")
        if false_open is not None:
            gates["false_open_max_deg"] = false_open["bins_over_limit"] == 0
        unobservable = horizon["unknown_where_unobservable"]
        if unobservable is not None:
            gates["unknown_where_unobservable"] = unobservable["deep"] == 0
        if flags["fully_observable"]:
            gates["no_unresolved_boundary"] = horizon["unresolved_bins"] == 0
        else:
            gates.pop("no_unresolved_boundary", None)

    if pan:
        if flags["expect_closure"]:
            gates["loop_residual_lt_0_25"] = (
                loop["closed"] and loop["method"] == "image"
                and loop["residual_deg"] is not None
                and loop["residual_deg"] < GATE_LOOP_RESIDUAL_DEG)
        if flags["still_pivot"]:
            gates["focal_err_lt_0_5pct"] = (focal["error_fraction"] is not None
                                            and focal["error_fraction"] < GATE_FOCAL_ERR)
        if flags["north_graded"]:
            gates["north_err_lt_1"] = (north["error_deg"] is not None
                                      and abs(north["error_deg"]) < GATE_NORTH_ERR_DEG)
        if not compass_bias:
            if not has_diagnostics:
                honest = False
            elif not north["reported"]:
                honest = True
            else:
                honest = (north["error_deg"] is not None and north["sigma_deg"] is not None
                          and abs(north["error_deg"]) <= NORTH_SIGMA_FACTOR * north["sigma_deg"])
            gates["north_sigma_honest"] = honest
        gates["live_fill_p95_le_1000"] = (live["p95_ms"] is not None
                                          and live["p95_ms"] <= GATE_LIVE_FILL_P95_MS)

    gates["pass"] = all(gates.values())
    return gates


# --------------------------------------------------------------------------


def _ruling_kind(name: str, row) -> str:
    """The one kind of a ruling row (``limit_deg``, ``max_bins``, ``min_share`` or ``known_failure``), or ValueError."""
    if not isinstance(row, dict):
        raise ValueError(f"ruling for {name} is not an object")
    why = row.get("why")
    if not isinstance(why, str) or not why.strip():
        raise ValueError(f"ruling for {name} carries no reason")
    kinds = [k for k in ("limit_deg", "max_bins", "min_share", "known_failure") if k in row]
    if len(kinds) != 1:
        raise ValueError(f"ruling for {name} must hold exactly one of limit_deg, max_bins, min_share, known_failure")
    kind = kinds[0]
    if kind == "limit_deg" and name not in RULED_PERCENTILE:
        raise ValueError(f"ruling for {name} gives a limit and the gate reads no percentile")
    if kind == "max_bins" and name != "no_unresolved_boundary":
        raise ValueError(f"ruling for {name} caps bins and the gate does not count them")
    if kind == "min_share" and (name != "measured_share" or isinstance(row["min_share"], bool)
                                or not isinstance(row["min_share"], (int, float)) or not 0.0 <= row["min_share"] <= 1.0):
        raise ValueError(f"ruling for {name} gives a share floor of 0 to 1 and the gate does not read a share")
    if kind == "known_failure" and (row["known_failure"] is not True or not isinstance(row.get("issue"), int)):
        raise ValueError(f"ruling for {name} must be known_failure true and name its issue")
    return kind


def _apply_rulings(gates: dict, horizon: dict, rulings: dict | None) -> tuple[dict, dict]:
    """The case's per-gate rulings applied to the standard gates (#1059).

    ``gates`` holds the standard verdicts. A ruling replaces its gate's verdict
    with the ruled one, and the second answer says what was ruled and what the
    standard rule had said, so a reader sees both:

    - ``limit_deg``: the gate passes at that limit instead of its own, and the
      line's published ``tau`` must be at most ``tau_max_deg`` when the ruling
      gives one (a coarser line is not covered by a limit ruled for a finer one);
    - ``max_bins``: ``no_unresolved_boundary`` allows that many unresolved bins;
    - ``min_share``: ``measured_share`` passes at that share instead of its own 0.85 (a scan that hedges its edges, #1058,
      closes the bins within its strip of an unresolved one, which the share counts as not stood behind);
    - ``known_failure``: the gate must still FAIL under the standard rule and
      the case passes it for failing. A gate that has begun to pass makes its
      ruling ``stale`` and fails the case: the ruling names a defect that is gone.

    A ruling on a gate the case does not have, one with no reason and one that
    holds more or less than one kind raise ValueError: a ruling that could not
    apply must not read as a ruling that held.
    """
    gates = dict(gates)
    ruled = {}
    for name, row in (rulings or {}).items():
        if name not in gates or name == "pass":
            raise ValueError(f"ruling for {name}: the case has no such gate")
        kind = _ruling_kind(name, row)
        standard = bool(gates[name])
        entry = {"kind": kind, "standard_gate": standard, "why": row["why"]}
        if kind == "limit_deg":
            key = RULED_PERCENTILE[name]
            tau_max = row.get("tau_max_deg")
            entry.update(limit=row["limit_deg"], observed=horizon["signed_error_deg"][key])
            verdict = _error_below(horizon, key, row["limit_deg"])
            if tau_max is not None:
                entry.update(tau_max=tau_max, tau=horizon["tau"])
                verdict = verdict and horizon["tau"] is not None and horizon["tau"] <= tau_max
        elif kind == "max_bins":
            entry.update(limit=row["max_bins"], observed=horizon["unresolved_bins"])
            verdict = horizon["unresolved_bins"] <= row["max_bins"]
        elif kind == "min_share":
            share = (horizon.get("measured_share") or {}).get("share")
            entry.update(limit=row["min_share"], observed=share)
            verdict = share is None or share >= row["min_share"]
        else:
            entry.update(issue=row["issue"], observed=standard)
            verdict = not standard
            if standard:
                entry["stale"] = True
        gates[name] = verdict
        ruled[name] = entry
    return gates, ruled


def _closing_frame_id(diagnostics: dict | None) -> str | None:
    """The frame of the keyframe ``loop.match.late_kf`` names, the frame the ring's closure first applies to.

    None when there is no image match, no keyframe of that id, or the diagnostics
    are not shaped as the contract says: both users of it answer "no closing
    frame" and neither raises on a result the scanner wrote badly.
    """
    diagnostics = diagnostics or {}
    match = (diagnostics.get("loop") or {}).get("match")
    if not isinstance(match, dict):
        return None
    late = match.get("late_kf")
    return next((k.get("frame_id") for k in diagnostics.get("keyframes") or []
                 if isinstance(k, dict) and k.get("id") == late), None)


def _ring_scaled_events(events: list, diagnostics: dict | None) -> tuple[list, dict] | None:
    """The events with the ring's own measurement of its chain's scale taken out (#1060), or None.

    A chain whose scale is a little wrong draws a yaw error that grows with the
    turn until its ring closes, and nothing before the closure can observe it
    (applying the gyro scale to the predictor does not remove it: the focal lock
    absorbs part of it). The closure measures it: ``loop.pre_deg[2]`` is the yaw
    the closing keyframe had to be turned, and the closure turns it. So before
    the closing keyframe each reported basis is turned back by that residual in
    proportion to the heading turned since the first frame (unwrapped from the
    reported headings, never from truth), and from the closing keyframe on the
    bases are untouched. Only a ring closed by an image with a measured
    residual, and a closing keyframe that carries a basis, is corrected; a gyro
    closure measures no scale (tracker.ts) and anything else has nothing to
    correct by.

    Returns the corrected events and ``{"residual_deg", "turned_deg",
    "closing_frame_id"}``.
    """
    diagnostics = diagnostics or {}
    loop = diagnostics.get("loop") or {}
    pre, match = loop.get("pre_deg"), loop.get("match")
    if not (loop.get("closed") and loop.get("method") == "image" and pre and match):
        return None
    closing = _closing_frame_id(diagnostics)
    kept = first_line_per_frame(events)
    turned, previous, total = {}, None, 0.0
    for index, event in enumerate(kept):
        basis = event.get("basis")
        heading = None if basis is None else _heading_deg(basis["forward"])
        if heading is None:
            continue
        if previous is not None:
            total += (heading - previous + 180.0) % 360.0 - 180.0
        previous = heading
        turned[index] = total
    at = next((i for i, e in enumerate(kept) if e.get("frame_id") == closing and i in turned), None)
    if at is None or abs(turned[at]) < RING_MIN_TURN_DEG:
        return None
    residual = float(pre[2])
    corrected = []
    for index, event in enumerate(kept):
        if index <= at and index in turned:
            amount = residual * turned[index] / turned[at]
            event = dict(event, basis={key: rotate_about_up(event["basis"][key], -amount)
                                       for key in ("right", "up", "forward")})
        corrected.append(event)
    return corrected, {"residual_deg": residual, "turned_deg": turned[at], "closing_frame_id": closing}


def score_case(case_dir, result_dir=None) -> dict:
    """Score one result directory and write ``scores.json`` into it.

    ``result_dir`` defaults to ``case_dir / "result"``; Task 8's corruption
    tests point it at a copy instead, so nothing here assumes the result sits
    inside the case.

    A legacy case (no pan route, a version 1 horizon, no visibility file, no
    grading block) is scored exactly as it always was and writes the same
    keys. Anything else is a version 2 case: it additionally reads
    ``truth/route.json``, ``truth/visibility.json``, ``input/actions.jsonl``
    and the result's ``diagnostics.json`` and ``first_seen.bin``, and
    ``scores.json`` gains the blocks described in CONTRACT.md "Version 2".
    """
    case_dir = Path(case_dir)
    result_dir = Path(result_dir) if result_dir is not None else case_dir / "result"
    result_dir.mkdir(parents=True, exist_ok=True)
    truth_dir = case_dir / "truth"

    manifest = _read_json(case_dir / "manifest.json", {}) or {}
    scene = _read_json(truth_dir / "scene.json", {}) or {}
    camera = _read_json(truth_dir / "camera.json")
    c_ref = np.asarray(_read_json(truth_dir / "reference.json")["c_ref"], dtype=np.float64)
    landmarks = _read_json(truth_dir / "landmarks.json", []) or []
    reference_horizon = _read_json(truth_dir / "reference-horizon.json")
    holds = _read_json(truth_dir / "holds.json", []) or []
    frames = _read_jsonl(truth_dir / "trajectory.jsonl")

    route = _read_json(truth_dir / "route.json")
    pan = isinstance(route, dict) and route.get("kind") == "pan"
    visibility_raw = _read_json(truth_dir / "visibility.json")
    horizon_raw = _read_json(result_dir / "horizon.json")
    horizon_v2 = isinstance(horizon_raw, dict) and horizon_raw.get("version") == 2
    grading = manifest.get("grading") or {}
    extended = pan or horizon_v2 or visibility_raw is not None or bool(grading)
    flags = {name: bool(grading.get(name)) for name in GRADING_FLAGS}

    panorama, panorama_info = _load_panorama(result_dir / "panorama.png")
    summary = _read_json(result_dir / "summary.json")
    events = _read_jsonl(result_dir / "events.jsonl")

    region = first_index = None
    window = frames
    if pan:
        begin, finish = delivery_window(case_dir)
        window = [f for f in frames if begin <= float(f["t_capture_ms"]) <= finish]
        region, first_index = footprint_pass(panorama.shape, camera, window)
        landmarks = _landmark_footprint(landmarks, scene, c_ref, region)

    landmark_scores = _score_landmarks(scene, landmarks, c_ref, panorama)
    if horizon_v2:
        horizon_scores = _score_horizon_v2(reference_horizon, _parse_horizon_v2(horizon_raw),
                                           _parse_visibility(visibility_raw))
    else:
        horizon_scores = _score_horizon(reference_horizon, horizon_raw)
    diagnostics = _read_json(result_dir / "diagnostics.json")
    if pan:
        window_ids = {f["frame_id"] for f in window}
        overlay_scores = _score_overlay(events, frames, remove_yaw=True, window_ids=window_ids,
                                        record_before_closure=True,
                                        closing_frame_id=_closing_frame_id(diagnostics))
        ring = _ring_scaled_events(events, diagnostics)
        if ring is not None:
            scaled_events, ring_info = ring
            scaled = _score_overlay(scaled_events, frames, remove_yaw=True, window_ids=window_ids)
            overlay_scores["after_ring_scale"] = {**ring_info, "moving": scaled["moving"]}
    else:
        overlay_scores = _score_overlay(events, frames)
    capture_scores = _score_capture(holds, _read_jsonl(result_dir / "captures.jsonl"))
    coverage_scores = _score_coverage(panorama, camera, frames, summary)
    if pan:
        _, alt = _raster_grid(*panorama.shape[:2])
        weight = np.repeat(np.cos(np.radians(alt))[:, None], panorama.shape[1], axis=1)
        claimed = float((weight * region).sum())
        coverage_scores["footprint_fraction_covered"] = (
            float((weight * region * (panorama[:, :, 3] == 255)).sum() / claimed)
            if claimed else None)

    case_id = manifest.get("case_id", case_dir.name)
    hashes = manifest.get("hashes", {})
    # The profile belongs to the case directory, which is the thing being
    # scored. Reaching into this checkout's ``cases/`` is the fallback for a
    # directory built before the manifest carried it, and it is a fallback
    # rather than the rule because the definition on this machine need not be
    # the definition the case was built from.
    profile = manifest.get("profile")
    if profile is None:
        definition = _read_json(CASES_DIR / f"{case_id}.json", {}) or {}
        profile = definition.get("profile")

    scores = {
        "schema": 1,
        "case_id": case_id,
        "input_hash": _combined_digest([hashes.get("frames", ""),
                                        hashes.get("observations", "")]),
        "app_commit": ((summary or {}).get("app_commit")
                       or manifest.get("versions", {}).get("app_commit")),
        "profile": profile,
        "panorama": panorama_info,
        "landmarks": landmark_scores,
        "horizon": horizon_scores,
        "overlay": overlay_scores,
        "capture": capture_scores,
        "coverage": coverage_scores,
        "gates": _gates(landmark_scores, horizon_scores, overlay_scores,
                        capture_scores, coverage_scores),
    }

    if extended:
        truth_by_id = {f["frame_id"]: f for f in frames}
        loop = focal = north = live = None
        if pan:
            loop = _score_loop(diagnostics, truth_by_id)
            frames_block = (manifest.get("realism") or {}).get("frames")
            readout = (float(frames_post.resolve_frames(frames_block)["rolling_shutter_ms"])
                       if frames_block else 0.0)
            focal = _score_focal(diagnostics, camera, readout, frames)
            north = _score_north(diagnostics, truth_by_id)
            live = _score_live_fill(result_dir / "first_seen.bin", diagnostics,
                                    first_index, window)
        compass_bias = bool(((manifest.get("realism") or {}).get("absolute") or {})
                            .get("bias_deg"))
        scores["gates"] = _gates_v2(
            scores["gates"], pan=pan, horizon=horizon_scores, overlay=overlay_scores,
            coverage=coverage_scores, flags=flags, compass_bias=compass_bias,
            has_diagnostics=diagnostics is not None, loop=loop, focal=focal,
            north=north, live=live)
        # Rulings are about the version 2 boundary; a legacy scanner's version 1
        # horizon is graded by the standard gates.
        if manifest.get("rulings") and horizon_scores.get("version") == 2:
            scores["gates"], scores["rulings"] = _apply_rulings(
                scores["gates"], horizon_scores, manifest["rulings"])
            scores["gates"]["pass"] = all(v for k, v in scores["gates"].items() if k != "pass")
        scores["route"] = {"kind": route.get("kind") if isinstance(route, dict) else None}
        scores["flags"] = flags
        scores["visibility"] = {"present": visibility_raw is not None}
        if pan:
            scores["loop"], scores["focal"], scores["north"] = loop, focal, north
            scores["live_fill"] = live
        scores["cost_ms"] = (summary or {}).get("cost_ms")

    (result_dir / "scores.json").write_text(
        json.dumps(scores, separators=(",", ":")), encoding="utf-8", newline="\n")
    return scores
