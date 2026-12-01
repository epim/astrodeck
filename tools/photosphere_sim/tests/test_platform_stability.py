# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The committed fixtures are the same bytes on every machine (#1331).

The fixtures are compared as bytes, and two machines do not agree on the last bit
of ``sin``, ``cos`` or a matrix product. Before this module the only proof was a
hosted runner that happened to land on another processor: twelve tests went red
on some Windows runs and on Linux, and green on the others. Here the other
machine is made on purpose, three ways, and every committed case (the list is
read from the fixtures directory, so a new fixture is covered without editing
this file) must still rebuild to its committed non-pixel bytes:

- ``PerturbedMathLibrary``: every ``sin``, ``cos``, ``atan2`` ... result moves one
  unit in the last place, upward, downward and alternating
  (``platform_perturb.perturbed``). Works on any machine.
- ``OtherBlasKernel``: a child process with ``OPENBLAS_CORETYPE=NEHALEM``, a kernel
  without FMA3, so every ``@`` rounds differently. Skipped, with the reason, where
  the switch cannot be proved to have taken effect.
- ``OtherCRuntimePath``: a child process with the Windows C runtime's FMA3 paths
  turned off. Windows only; skipped where the processor has no such path.

Neither child passes without having switched: the first reads the core OpenBLAS
reports, the second counts the ``sin`` and ``cos`` results that moved.

MUTATIONS, one per amplifier the fixtures had:

- ``sensors._device_rate_deg_s``: take the angle from ``math.acos`` of the trace
  again (a still phone reads 7.2e-05 deg/s on some machines): ``OtherBlasKernel``.
- ``cases._write_jsonl`` and ``_write_json``: write full precision: all three layers.
- ``geometry.wrap_360``: a bare ``x % 360.0``, without the seam: ``PerturbedMathLibrary``.
- ``trajectory._append_move``: drop the ``- 1e-6`` of the ceiling:
  ``PerturbedMathLibrary``.
- ``platform_perturb.perturbed``: yield without patching anything:
  ``PerturbedMathLibrary.test_the_harness_moves_results``.
- ``visibility.luma_of``: the float32 matrix-vector product of ``frames_post`` again
  (it moved 637 of 3602 values of the treeline ``visibility.json`` by up to 5e-05
  on hosted runners with AVX512, which this machine does not have):
  ``ContrastDoesNotDependOnTheKernel``. Every layer above also rebuilds
  ``truth/visibility.json`` from the committed frames.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import platform
import re
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

from sim import visibility
from tests import platform_perturb as pp

ROOT = pathlib.Path(__file__).resolve().parents[1]

BLAS_CORE = "NEHALEM"


def _x86() -> bool:
    return platform.machine().lower() in ("amd64", "x86_64")


class PerturbedMathLibrary(unittest.TestCase):
    """Every transcendental result off by one ulp: the fixtures do not notice."""

    def rebuild_under(self, pattern: str) -> None:
        self.assertTrue(pp.committed_cases(), "no fixture cases: the layer would pass on nothing")
        with pp.perturbed(pattern) as counter, tempfile.TemporaryDirectory() as tmp:
            stale = pp.differences(pp.build_everything(pathlib.Path(tmp)))
        self.assertGreater(counter.moved, 0, "the harness moved no result: this proves nothing")
        self.assertEqual(stale, [], f"{pattern}: files that are not the committed bytes")

    def test_every_result_one_ulp_up(self):
        self.rebuild_under("up")

    def test_every_result_one_ulp_down(self):
        self.rebuild_under("down")

    def test_every_other_result_up_and_down(self):
        self.rebuild_under("alternating")

    def test_the_harness_moves_results(self):
        """MUTATION: ``perturbed`` yields without patching. A layer that perturbs nothing is green."""
        plain = (math.sin(1.0), math.atan2(1.0, 2.0))
        for pattern in pp.PATTERNS:
            with self.subTest(pattern=pattern), pp.perturbed(pattern) as counter:
                moved = (math.sin(1.0), math.atan2(1.0, 2.0))
                self.assertNotEqual(moved, plain)
                self.assertGreater(counter.moved, 0)
        self.assertEqual((math.sin(1.0), math.atan2(1.0, 2.0)), plain, "the patch was not undone")

    def test_a_pattern_the_harness_does_not_know_is_refused(self):
        with self.assertRaises(ValueError):
            with pp.perturbed("sideways"):
                pass


class ContrastDoesNotDependOnTheKernel(unittest.TestCase):
    """``truth/visibility.json`` is arithmetic on pixel levels, which are integers.

    The luma was a float32 matrix-vector product, whose rounding follows the BLAS
    kernel, so a processor with AVX512 wrote a different file from the same
    pixels. The luma is now the exact decimal ``(299 r + 587 g + 114 b) / 1000``.
    This computes it by two unrelated routes, numpy's int64 arithmetic and a
    Python loop on Python integers, and wants the same float64 bits.
    """

    @staticmethod
    def levels() -> list:
        rng = np.random.default_rng(1)
        corners = np.array([[0, 0, 0], [255, 255, 255], [255, 0, 0], [0, 255, 0], [0, 0, 255],
                            [1, 2, 3], [254, 253, 252]], dtype=np.uint8)
        noise = rng.integers(0, 256, size=(40, 50, 3), dtype=np.uint8)
        committed = np.array(Image.open(sorted(
            (pp.FIXTURES / "treeline-panshort-41" / "input" / "frames").glob("*.png"))[0]).convert("RGB"))
        return [corners.reshape(1, -1, 3), noise, committed]

    def test_luma_is_the_exact_decimal_of_the_integer_levels(self):
        """MUTATION: ``from .frames_post import luma_of`` in ``visibility``, the float32 product."""
        for image in self.levels():
            with self.subTest(shape=image.shape):
                exact = np.array([[(299 * int(r) + 587 * int(g) + 114 * int(b)) / 1000.0
                                   for r, g, b in row] for row in image])
                self.assertEqual(visibility.luma_of(image).tobytes(), exact.tobytes())

    def test_a_float_image_is_refused_because_its_luma_would_not_be_exact(self):
        with self.assertRaises(ValueError):
            visibility.luma_of(np.zeros((2, 2, 3), dtype=np.float32))

    def test_the_projection_sums_in_a_fixed_order(self):
        rng = np.random.default_rng(2)
        vectors, axis = rng.normal(size=(30, 3)), rng.normal(size=3)
        fixed = np.array([(v[0] * axis[0] + v[1] * axis[1]) + v[2] * axis[2] for v in vectors])
        self.assertEqual(visibility._dot3(vectors, axis).tobytes(), fixed.tobytes())


def _run_child(mode: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-W", "ignore", "-m", "tests.platform_perturb", mode],
                          cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True,
                          timeout=300)


def _answer(child: subprocess.CompletedProcess) -> dict:
    if child.returncode != 0:
        raise AssertionError(f"the child failed ({child.returncode}):\n{child.stderr[-2000:]}")
    return json.loads(child.stdout.strip().splitlines()[-1])


class OtherBlasKernel(unittest.TestCase):
    """OpenBLAS told to use a kernel without FMA3, which is another processor's matrix product."""

    def test_the_fixtures_rebuild_on_another_kernel(self):
        if not _x86():
            self.skipTest(f"OPENBLAS_CORETYPE names x86 kernels; this machine is {platform.machine()}")
        child = _run_child("blas", {"OPENBLAS_CORETYPE": BLAS_CORE, "OPENBLAS_VERBOSE": "2"})
        answer = _answer(child)
        reported = re.findall(r"Core:\s*(\w+)", child.stderr)
        if not reported:
            self.skipTest("this numpy's BLAS did not report a core (not OpenBLAS, or no verbose output)")
        if reported[-1].upper() != BLAS_CORE:
            self.skipTest(f"asked OpenBLAS for {BLAS_CORE} and it reported {reported[-1]}: "
                          "the switch did not take effect here")
        self.assertEqual(answer["differences"], [])


class OtherCRuntimePath(unittest.TestCase):
    """The Windows C runtime with its FMA3 sin and cos turned off."""

    def test_the_fixtures_rebuild_without_the_fma3_paths(self):
        if sys.platform != "win32":
            self.skipTest("the C runtime's FMA3 switch exists on Windows only")
        answer = _answer(_run_child("ucrt", {}))
        if answer["proof"]["results_changed"] == 0:
            self.skipTest("switching the FMA3 paths off moved no sin or cos result on this processor")
        self.assertEqual(answer["differences"], [])


if __name__ == "__main__":
    unittest.main()
