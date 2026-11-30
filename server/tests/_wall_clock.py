# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The virtual ``time`` module the native-guider tests give ``guide.native``.

``time()`` is settable; everything else is the real module, EXCEPT
``monotonic``, which is refused unless the test says it knows. A bound the code
under test measures in ``monotonic`` runs in real seconds against a virtual
``time()``, and a test then passes by waiting (#1256: four tests held a worker
for 150 s each on the guide start's probation, and asserted nothing about it).
Three test files carried their own copy, and two of them let ``monotonic`` fall
through to the real clock (#1274). There is one copy here.

Two ways to say "I know":

  * ``real_monotonic=True``: ``monotonic`` is the real one. Right when the bound
    it measures is zeroed or short, so the real seconds do not accumulate.
  * ``monotonic=<seconds>``: ``monotonic`` is virtual and reads ``self.mono``,
    which a test moves itself. Right when a test must control both clocks.
"""
from __future__ import annotations

import time


class _WallClock:
    """A virtual ``time.time``; everything else is the real ``time`` module,
    and ``monotonic`` is refused until a test opts in (see the module doc)."""

    def __init__(self, wall: float = 50_000.0, *,
                 real_monotonic: bool = False,
                 monotonic: float | None = None) -> None:
        self.wall = wall
        self.mono = monotonic
        self._real_monotonic = real_monotonic

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        if self.mono is not None:
            return self.mono
        if not self._real_monotonic:
            raise AssertionError(
                "the code under test read time.monotonic through a clock "
                "that virtualises only time(): its bound runs in real "
                "seconds. Pass real_monotonic=True once that bound is "
                "zeroed or short, or monotonic=<seconds> to control it")
        return time.monotonic()

    def __getattr__(self, name):
        return getattr(time, name)
