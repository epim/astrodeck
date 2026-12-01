# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Build a case directory (CONTRACT.md's "Case directory" section) from a
case definition, a scene, a route and a renderer.

``build_case`` is the only thing another module is meant to call; the
``*_DIR`` constants and :func:`flat_renderer` are exposed too because the CLI
(:mod:`sim.__main__`) and the tests need them without duplicating path logic.

Nothing here depends on the current working directory: every scene, route and
case-definition path is resolved against this package's own location, so
``build_case`` behaves the same whether it is driven by the CLI (run from
``tools/photosphere_sim``) or by a test (run from the repository root).
"""

from __future__ import annotations

import hashlib
import json
import platform
import shutil
from pathlib import Path
from typing import Callable, Iterator

import numpy as np
import PIL
from PIL import Image

from . import frames_post
from . import scene as scene_module
from . import sensors
from . import trajectory as trajectory_module
from . import truth as truth_module
from .geometry import ANGLE_DECIMALS, Camera

__all__ = ["CASES_DIR", "ROUTES_DIR", "SCENES_DIR", "build_case", "flat_renderer"]

ROOT = Path(__file__).resolve().parent.parent
SCENES_DIR = ROOT / "scenes"
ROUTES_DIR = ROOT / "routes"
CASES_DIR = ROOT / "cases"


def flat_renderer(scene, camera: Camera, frames) -> Iterator[np.ndarray]:
    """Mid-grey (128, 128, 128) frames of the camera's size, one per frame.

    Exists for tests and for Task 6 to use before Task 4's real renderer
    lands; it reads neither the scene nor any frame's pose, which is exactly
    what makes its output byte-identical across builds and across the two
    routes and both field of view cases.
    """
    grey = np.full((camera.height, camera.width, 3), 128, dtype=np.uint8)
    for _ in frames:
        yield grey.copy()


#: Decimals every float of a file in :data:`QUANTISED_FILES` is written to. The
#: committed fixtures are compared as bytes, and the last bit of a float is not
#: the same on every machine: the maths library's sin and cos and the BLAS
#: kernel of ``@`` are picked by processor (#1331). A millionth of a unit is a
#: microdegree, a micrometre, or 0.2 arcsecond of direction in a unit vector:
#: far under anything the scanner reads and far over that last bit. It also
#: means a stored basis is orthonormal to about 1e-6, not 1e-9.
FIXTURE_DECIMALS = ANGLE_DECIMALS

#: The files whose floats are quantised. ``reference-horizon.json`` is left at
#: full precision because no maths library has moved it and a UI test derives a
#: copy from it; ``visibility.json`` is already rounded to the same six
#: decimals by :mod:`sim.visibility`; the rest are copies of a definition or
#: hold no float.
QUANTISED_FILES = frozenset({
    "observations.jsonl", "trajectory.jsonl", "camera.json", "landmarks.json",
    "reference.json", "holds.json"})


def _quantised(value):
    """``value`` with every float rounded to :data:`FIXTURE_DECIMALS`, and no negative zero."""
    if isinstance(value, float):
        return round(value, FIXTURE_DECIMALS) + 0.0
    if isinstance(value, dict):
        return {key: _quantised(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_quantised(item) for item in value]
    return value


def _as_written(path: Path, data):
    return _quantised(data) if path.name in QUANTISED_FILES else data


def _write_jsonl(path: Path, records: list) -> None:
    records = _as_written(path, records)
    lines = "\n".join(json.dumps(record, separators=(",", ":")) for record in records)
    text = lines + "\n" if records else ""
    path.write_text(text, encoding="utf-8", newline="\n")


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(_as_written(path, data), separators=(",", ":")),
                    encoding="utf-8", newline="\n")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_concatenated_digests(paths: list) -> str:
    """SHA-256 of the concatenation of each path's own SHA-256 hex digest, in
    the order given. This is CONTRACT.md's recipe for the ``frames`` hash;
    the same recipe is used for ``truth``, over every file under ``truth/``
    sorted by relative path, since the contract does not spell that one out
    but the two need the same determinism guarantee."""
    digest = hashlib.sha256()
    for path in paths:
        digest.update(_sha256_hex(path.read_bytes()).encode("ascii"))
    return digest.hexdigest()


def _delivery_ms(record: dict):
    """The time a record reaches the page: a frame's presentation time, an
    event's receive time. ``observations.jsonl`` is sorted by it."""
    return record["t_present_ms"] if record["kind"] == "frame" else record["t_receive_ms"]


def _read_delivered_frames(frames_dir: Path, frames: list) -> Iterator[np.ndarray]:
    """The case's frames as written to disk, one ``(H, W, 3)`` uint8 array each."""
    for frame in frames:
        with Image.open(frames_dir / f"{frame.frame_id}.png") as image:
            yield np.asarray(image.convert("RGB"))


def build_case(case_def: dict, out_root: Path, renderer: Callable) -> Path:
    """Write one case directory under ``out_root`` and return its path.

    ``renderer(scene, camera, frames)`` must yield one ``(H, W, 3)`` uint8
    array per frame, in ``frames`` order. Writes ``input/`` and ``truth/`` and
    ``manifest.json``; ``result/`` is the replay's to create, not this
    function's.

    A case definition may carry three optional blocks (the panorama scanner's
    spec 13.2), each used only when present:

    - ``realism``: the sensor faults of :mod:`sim.sensors`. A case WITHOUT one
      takes exactly the code path it always has and writes the bytes it always
      wrote, with its gyro noise drawn from ``default_rng(0)`` through
      ``gyro_noise_deg_s`` (the legacy rule). A case with one seeds every
      source from its own ``seed`` instead (issue #901), and the block's
      ``motion.noise_deg_s`` replaces ``gyro_noise_deg_s``;
    - ``grading`` and ``scanner_options``: what the scorer and the replay need
      to know about the case. ``scanner_options`` is also written as
      ``input/scanner.json``, the file the replay reads.

    All three are copied into ``manifest.json`` as written.

    A ``realism`` block may itself carry a ``frames`` block (spec 13.5): the
    camera's exposure blur, auto-exposure, noise, rolling shutter and
    stabiliser, and the aliasing option. A case that has one renders each frame
    as :mod:`sim.frames_post` asks (several sub-frame renders, drawn from poses
    the stabiliser has moved, then developed) and writes
    ``truth/visibility.json`` (spec 13.8) from the frames as delivered. A case
    without one takes the loop it always has.

    A ``pan`` route (spec 13.3) also writes ``truth/route.json``, the route
    definition as built; no other kind does, so a legacy case's ``truth/``
    keeps exactly the files, and the hash, it always had.
    """
    realism = case_def.get("realism")
    # Resolved before anything is created or rendered, so a block that cannot
    # mean anything fails in milliseconds and leaves nothing behind.
    spec = sensors.resolve_realism(realism) if realism is not None else None
    frames_spec = None
    if spec is not None and spec.get("frames") is not None:
        frames_spec = frames_post.resolve_frames(spec["frames"])
    out_dir = Path(out_root) / case_def["case_id"]
    frames_dir = out_dir / "input" / "frames"
    truth_dir = out_dir / "truth"
    frames_dir.mkdir(parents=True, exist_ok=True)
    truth_dir.mkdir(parents=True, exist_ok=True)

    scene_path = SCENES_DIR / f"{case_def['scene']}.json"
    scene = scene_module.load(scene_path)
    route = json.loads((ROUTES_DIR / f"{case_def['route']}.json").read_text(encoding="utf-8"))
    camera_def = case_def["camera"]
    camera = Camera(camera_def["width"], camera_def["height"], camera_def["fov_short_deg"])
    fps = case_def["fps"]

    # The case's own seed, for the one thing a route draws: a pan route's
    # tremor (child 3 of the same SeedSequence the sensors use). The other
    # route kinds ignore it and build the bytes they always have.
    traj = trajectory_module.build(route, fps, seed=case_def["seed"])

    # ``strict`` for two reasons: a renderer that yields the wrong number of
    # frames is a defect rather than a short case, and it makes zip ask the
    # renderer for one frame past the last, which is what lets a generator
    # holding a browser open (``sim.render.CaseRenderer``) run its own
    # shutdown here instead of whenever the garbage collector gets to it.
    if frames_spec is None:
        for frame, image in zip(traj.frames, renderer(scene, camera, traj.frames), strict=True):
            Image.fromarray(image, mode="RGB").save(frames_dir / f"{frame.frame_id}.png")
    else:
        # Imported here as the CLI imports the Chromium driver: a build that
        # does not use it does not pay for it.
        from . import render as render_module

        post = frames_post.FramePost(frames_spec, camera, traj, case_def["seed"])
        drawn = render_module.render_exposures(
            renderer, scene, camera, post.exposures(), scale=post.factor)
        for k, (frame, images) in enumerate(zip(traj.frames, drawn, strict=True)):
            Image.fromarray(post.process(k, images), mode="RGB").save(
                frames_dir / f"{frame.frame_id}.png")

    frame_obs = [
        {
            "kind": record["kind"],
            "frame_id": record["frame_id"],
            "t_capture_ms": record["t_capture_ms"],
            "t_present_ms": record["t_present_ms"],
            "width": camera.width,
            "height": camera.height,
            "file": record["file"],
        }
        for record in sensors.frame_records(
            traj, capture_time=spec["capture_time"] if spec is not None else None)
    ]
    if spec is None:
        orientation_obs = sensors.orientation_events(traj)
        # The SECOND witness (issue #105). Orientation is change-driven, so a phone
        # holding still goes silent and its samples alone cannot tell a steady view
        # from a lost sensor; `devicemotion` fires at a fixed rate whether or not
        # anything moved. Until this existed no recorded case could exercise the
        # gyro witness at all, and the replay could only report that it changed
        # nothing where there was no gyro.
        motion_obs = sensors.motion_events(
            traj, noise_deg_s=float(case_def.get("gyro_noise_deg_s", 0.0) or 0.0))
        observations = sorted(frame_obs + orientation_obs + motion_obs, key=_delivery_ms)
    else:
        # The same file order as above (frames, then readings, stable over
        # equal delivery times); the replay puts readings first regardless.
        observations = sorted(
            frame_obs + sensors.realism_readings(traj, spec, case_def["seed"]),
            key=_delivery_ms)
    observations_path = out_dir / "input" / "observations.jsonl"
    _write_jsonl(observations_path, observations)
    if case_def.get("scanner_options") is not None:
        _write_json(out_dir / "input" / "scanner.json", case_def["scanner_options"])

    last_present_ms = max(r["t_present_ms"] for r in frame_obs)
    actions = [{"t_ms": 0, "action": "begin"},
              {"t_ms": last_present_ms + 1000, "action": "finish"}]
    _write_jsonl(out_dir / "input" / "actions.jsonl", actions)

    # The scene as one set of bytes on every checkout: the file follows the
    # checkout's line endings (CRLF under autocrlf), and this copy is hashed
    # into the manifest.
    (truth_dir / "scene.json").write_bytes(
        scene_path.read_bytes().replace(bytes([13, 10]), bytes([10])))
    _write_json(truth_dir / "camera.json", {
        "width": camera.width, "height": camera.height, "fov_short_deg": camera.fov_short_deg,
        "fx": camera.fx, "fy": camera.fy, "cx": camera.cx, "cy": camera.cy, "distortion": None,
    })
    _write_json(truth_dir / "reference.json", {"c_ref": [float(v) for v in traj.c_ref]})

    trajectory_records = [
        {
            "frame_id": frame.frame_id,
            "t_capture_ms": frame.t_capture_ms,
            "position": [float(v) for v in frame.position],
            "right": [float(v) for v in frame.basis.right],
            "up": [float(v) for v in frame.basis.up],
            "forward": [float(v) for v in frame.basis.forward],
            "az": frame.az,
            "alt": frame.alt,
            "angular_rate_deg_s": frame.angular_rate_deg_s,
        }
        for frame in traj.frames
    ]
    _write_jsonl(truth_dir / "trajectory.jsonl", trajectory_records)

    _write_json(truth_dir / "landmarks.json", truth_module.landmark_directions(scene, traj.c_ref))
    reference_horizon = truth_module.horizon(scene, traj.c_ref)
    _write_json(truth_dir / "reference-horizon.json", reference_horizon)
    _write_json(truth_dir / "holds.json", [
        {"index": h.index, "az": h.az, "alt": h.alt, "from_ms": h.from_ms, "to_ms": h.to_ms}
        for h in traj.holds
    ])
    if frames_spec is not None:
        # Imported here because the scorer, which it takes the footprint from,
        # imports this module.
        from . import visibility as visibility_module

        _write_json(truth_dir / "visibility.json", visibility_module.build(
            traj.frames, _read_delivered_frames(frames_dir, traj.frames), camera,
            reference_horizon, frames_spec["noise_sigma"]))
    if route["kind"] == "pan":
        # The route as it was built. The scorer reads ``kind: "pan"`` from it,
        # and only from it, to know the case is a pan case.
        _write_json(truth_dir / "route.json", route)

    frame_names = sorted(p.name for p in frames_dir.glob("*.png"))
    truth_paths = sorted((p for p in truth_dir.rglob("*") if p.is_file()),
                         key=lambda p: p.relative_to(truth_dir).as_posix())
    hashes = {
        "frames": _hash_concatenated_digests([frames_dir / name for name in frame_names]),
        "observations": _sha256_hex(observations_path.read_bytes()),
        "truth": _hash_concatenated_digests(truth_paths),
    }

    # Every library whose output is hashed into this case, so that a case
    # directory says what produced it. ``numpy`` and ``Pillow`` are in the
    # list because they are on the path from a pose to a PNG on disk: the
    # truth arrays are numpy's arithmetic and every frame is Pillow's encoder,
    # so two case directories whose hashes differ can be told apart by this
    # block rather than by guesswork. ``webgl_renderer`` is the string the
    # page itself reports for the GL implementation that drew the frames
    # (SwiftShader under the headless Chromium), which is the one version
    # here that no package manifest records. A renderer that knows those
    # three says so; ``flat_renderer`` does not, and leaves them null.
    versions = {"three": None, "chromium": None, "webgl_renderer": None,
                "python": platform.python_version(),
                "numpy": np.__version__, "pillow": PIL.__version__,
                "app_commit": None}
    versions.update(getattr(renderer, "versions", None) or {})

    manifest = {
        "schema": 1,
        "case_id": case_def["case_id"],
        "seed": case_def["seed"],
        "scene": case_def["scene"],
        "route": case_def["route"],
        "camera": {"width": camera.width, "height": camera.height,
                   "fov_short_deg": camera.fov_short_deg},
        "fps": fps,
        "expected": case_def["expected"],
        # The profile the case declares, carried here so a scored result
        # names it from the case directory it was scored in rather than from
        # whatever ``cases/`` happens to hold on the machine doing the
        # scoring.
        "profile": case_def.get("profile"),
        "hashes": hashes,
        "versions": versions,
    }
    # What the case was graded and degraded against, carried like ``profile``
    # so a result can name it from the case directory alone. Only when the
    # definition has them: a legacy manifest keeps exactly its old keys.
    # ``rulings`` are the case's per-gate rulings, read by the scorer.
    for key in ("grading", "realism", "scanner_options", "rulings"):
        if case_def.get(key) is not None:
            manifest[key] = case_def[key]
    _write_json(out_dir / "manifest.json", manifest)

    return out_dir
