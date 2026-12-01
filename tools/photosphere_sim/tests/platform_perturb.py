# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""What a different machine does to the simulator's arithmetic, made repeatable (#1331).

Two machines disagree about the last bit of ``sin``, ``cos`` and friends (the C
library picks its code by processor) and about the last bit of a matrix product
(OpenBLAS picks its kernel by processor). ``perturbed`` stands in for the first:
inside it every result of the transcendental functions the simulator calls
moves by one unit in the last place, in a direction a pattern names. It is a
harsher machine than any real one, because every call is off by a bit and a real
library is off by a bit on a few percent of them, so a fixture that survives it
survives a real library.

``sqrt`` is left alone on purpose: IEEE 754 requires it correctly rounded, so no
machine differs there, and nudging it would only manufacture a difference.

``build_everything`` builds every committed case with the flat renderer and
``differences`` lists the non-pixel files that are not what is committed. The
pixel files (``input/frames``) and ``manifest.json`` (which hashes frames) are
not compared: nothing here draws a pixel. ``truth/visibility.json`` is a function
of pixels, so it is rebuilt from the COMMITTED frames, which need no browser, and
compared with the committed bytes (``visibility_stale``).
"""

from __future__ import annotations

import contextlib
import itertools
import json
import math
import pathlib
import random
import sys
import tempfile

import numpy as np

from sim import cases, frames_post, sensors, trajectory, visibility
from sim.geometry import Camera

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
CASES = ROOT / "cases"

PATTERNS = ("up", "down", "alternating")

#: What a pattern is not asked to compare: it depends on pixels, or hashes them.
NOT_COMPARED = frozenset({"truth/visibility.json", "manifest.json"})

_MATH = ("sin", "cos", "tan", "atan", "atan2", "asin", "acos", "exp", "log", "hypot")
_NUMPY = ("sin", "cos", "tan", "arctan", "arctan2", "arcsin", "arccos", "exp", "log", "hypot")


class Counter:
    """How many results the patched functions moved."""

    def __init__(self):
        self.moved = 0


def _nudge(function, pattern: str, counter: Counter, calls):
    def nudged(*args, **kwargs):
        result = function(*args, **kwargs)
        call = next(calls)
        if isinstance(result, np.ndarray) and result.dtype == np.float64:
            counter.moved += result.size
            if pattern == "up":
                return np.nextafter(result, np.inf)
            if pattern == "down":
                return np.nextafter(result, -np.inf)
            up = (np.arange(result.size).reshape(result.shape) + call) % 2 == 0
            return np.where(up, np.nextafter(result, np.inf), np.nextafter(result, -np.inf))
        if isinstance(result, float):
            counter.moved += 1
            toward = {"up": True, "down": False}.get(pattern, call % 2 == 0)
            return math.nextafter(result, math.inf if toward else -math.inf)
        return result
    return nudged


@contextlib.contextmanager
def perturbed(pattern: str):
    """Move every ``math`` and ``numpy`` transcendental result one ulp; yield the :class:`Counter`."""
    if pattern not in PATTERNS:
        raise ValueError(f"unknown pattern {pattern!r}")
    counter, calls = Counter(), itertools.count()
    saved = [(math, name, getattr(math, name)) for name in _MATH]
    saved += [(np, name, getattr(np, name)) for name in _NUMPY]
    try:
        for module, name, function in saved:
            setattr(module, name, _nudge(function, pattern, counter, calls))
        yield counter
    finally:
        for module, name, function in saved:
            setattr(module, name, function)


def committed_cases() -> list:
    """The name of every committed fixture case, read from the fixtures directory."""
    return sorted(p.name for p in FIXTURES.iterdir() if (p / "manifest.json").is_file())


def build_everything(out_root: pathlib.Path) -> dict:
    """Every committed case rebuilt under ``out_root`` with the flat renderer: ``{name: directory}``."""
    built = {}
    for name in committed_cases():
        definition = json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))
        built[name] = cases.build_case(definition, out_root, cases.flat_renderer)
    return built


def visibility_stale(name: str, built: pathlib.Path) -> bool:
    """Whether ``truth/visibility.json`` rebuilt from the committed frames is not the committed file.

    ``built`` is the rebuilt case directory, where the freshly computed
    ``reference-horizon.json`` is read from, as ``build_case`` does. A case with no
    ``frames`` block has no such file and is never stale.
    """
    definition = json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))
    realism = definition.get("realism")
    frames = sensors.resolve_realism(realism).get("frames") if realism is not None else None
    if frames is None:
        return False
    spec = frames_post.resolve_frames(frames)
    route = json.loads((ROOT / "routes" / f"{definition['route']}.json").read_text(encoding="utf-8"))
    traj = trajectory.build(route, definition["fps"], seed=definition["seed"])
    size = definition["camera"]
    camera = Camera(size["width"], size["height"], size["fov_short_deg"])
    images = cases._read_delivered_frames(FIXTURES / name / "input" / "frames", traj.frames)
    horizon = json.loads((built / "truth" / "reference-horizon.json").read_text(encoding="utf-8"))
    text = json.dumps(visibility.build(traj.frames, images, camera, horizon, spec["noise_sigma"]),
                      separators=(",", ":"))
    return text.encode("utf-8") != (FIXTURES / name / "truth" / "visibility.json").read_bytes()


def differences(built: dict) -> list:
    """``"<case>/<file>"`` for every compared file whose bytes are not the committed bytes."""
    stale = []
    for name, directory in sorted(built.items()):
        committed = FIXTURES / name
        for path in sorted(p for p in committed.rglob("*") if p.is_file()):
            relative = path.relative_to(committed).as_posix()
            if relative in NOT_COMPARED or relative.startswith("input/frames/"):
                continue
            rebuilt = directory / relative
            if not rebuilt.is_file() or rebuilt.read_bytes() != path.read_bytes():
                stale.append(f"{name}/{relative}")
        if visibility_stale(name, directory):
            stale.append(f"{name}/truth/visibility.json (rebuilt from the committed frames)")
    return stale


def switch_off_ucrt_fma() -> dict:
    """Turn off the C runtime's FMA3 paths for this process and say whether any result moved.

    Windows only. ``results_changed`` counts how many of 20000 ``sin`` and ``cos`` results differ
    after the switch; zero means the processor had no such path to turn off, and the caller must
    not take a clean build as evidence.
    """
    import ctypes

    rng = random.Random(1)
    probe = [rng.uniform(-50.0, 50.0) for _ in range(20000)]
    before = [(math.sin(x), math.cos(x)) for x in probe]
    runtime = ctypes.CDLL("ucrtbase")
    runtime._set_FMA3_enable.argtypes = [ctypes.c_int]
    runtime._set_FMA3_enable(0)
    after = [(math.sin(x), math.cos(x)) for x in probe]
    return {"results_changed": sum(1 for a, b in zip(before, after) if a != b)}


def _child(mode: str) -> None:
    """Entry point of ``python -m tests.platform_perturb <ucrt|blas>``: build, then print one JSON line.

    ``blas`` expects OPENBLAS_CORETYPE and OPENBLAS_VERBOSE=2 in the environment; the core
    OpenBLAS chose is on this process's stderr, where the parent reads it.
    """
    proof = {}
    if mode == "ucrt":
        proof = switch_off_ucrt_fma()
    elif mode == "blas":
        np.ones((3, 3)) @ np.ones((3, 3))
    else:
        raise SystemExit(f"unknown mode {mode!r}")
    with tempfile.TemporaryDirectory() as tmp:
        stale = differences(build_everything(pathlib.Path(tmp)))
    print(json.dumps({"proof": proof, "differences": stale}))


if __name__ == "__main__":
    _child(sys.argv[1])
