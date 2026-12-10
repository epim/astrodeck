# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 (#1349): a sparse lit side keeps the obstruction verdict.

``find_obstruction`` lost its verdict when the block-by-block pass kept fewer
than ``OBSTRUCTION_MIN_LIT_STARS`` stars, even where the whole-frame pass held
real stars of the same lit side. That pass is the guard against a defocused
ring (whose rim the whole-frame detector counts as a dozen stars and the block
pass as none), so it cannot simply be dropped. A thin block pass now takes the
whole-frame pass's stars that cannot be a ring's rim: compact ones, interior to
the lit side, with the dark side holding no star at all.

The thin block pass is modelled by cutting the block pass's list to two stars
(``_thin``), because a real frame that thins it naturally with compact first
pass stars is the one the issue says nobody has committed. Everything else is
the real detector on synthetic frames, and the ring controls are the real
focus-sweep crops. Star counts are compared with what the same process
computes, never with a number from another machine (#1359).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).parent))
_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "frame_class"
if str(_FIXTURES) not in sys.path:
    sys.path.append(str(_FIXTURES))

import synth_frames as synth  # noqa: E402

import astrodeck.imaging.stars as stars_module
from astrodeck.imaging.stars import (OBSTRUCTION_MIN_LIT_STARS,
                                     SIZE_FINE_MAX_BOX_HFR, detect_stars,
                                     find_obstruction)
from test_w13_4_preview_reads_the_lit_part import _sweep  # noqa: E402

EDGE_ROW = 500


def _blob(img: np.ndarray, x: int, y: int, amplitude: float,
          sigma: float) -> None:
    half = int(4 * sigma) + 1
    ys, xs = np.mgrid[-half:half + 1, -half:half + 1]
    img[y - half:y + half + 1, x - half:x + half + 1] += (
        amplitude * np.exp(-(xs ** 2 + ys ** 2) / (2 * sigma ** 2)))


def tree_frame(stars: list[tuple[int, int]], *, sigma: float | None = None,
               amplitude: float = 6000.0, seed: int = 31) -> np.ndarray:
    """A 600 ADU sky above row ``EDGE_ROW`` and a 240 ADU tree below it, with
    a star at each ``(x, y)``. ``sigma`` None draws the fixture's own compact
    star; a number draws a wider, ring-like blob."""
    rng = np.random.default_rng(seed)
    size = synth.SIZE
    rows = np.arange(size)[:, None]
    img = np.where(rows < EDGE_ROW, rng.normal(600.0, 14.0, (size, size)),
                   rng.normal(240.0, 9.0, (size, size)))
    for x, y in stars:
        if sigma is None:
            synth._add_star(img, x, y, amplitude)
        else:
            _blob(img, x, y, amplitude, sigma)
    return synth._to_adu(img)


#: Interior of the lit side: rows 20 to 260 (block rows 0 and 1 of eight;
#: the edge is at row 500, in block row 3). Four stars, well apart.
INTERIOR = [(200, 60), (520, 140), (840, 200), (360, 240)]
#: In the block row the edge crosses (rows 384 to 511), which touches the tree.
EDGE_TOUCHING = [(200, 440), (520, 430), (840, 450), (360, 420)]


def _thin(monkeypatch, keep: int = 2) -> None:
    """The block-by-block pass keeps only ``keep`` stars, as on a sparse
    field whose lit blocks it judges against their own noise."""
    real = stars_module.detect_stars

    def thinned(data, *args, **kwargs):
        found = real(data, *args, **kwargs)
        return found[:keep] if kwargs.get("obstruction") is not None else found

    monkeypatch.setattr(stars_module, "detect_stars", thinned)


def test_the_fixture_frames_are_what_the_tests_say_they_are():
    """Compact stars are under the size line, blobs over it, and the geometry
    reads a tree: every claim the tests below lean on."""
    compact = tree_frame(INTERIOR)
    blobs = tree_frame(INTERIOR, sigma=5.0, amplitude=3000.0)
    assert all(s.hfr < SIZE_FINE_MAX_BOX_HFR for s in detect_stars(compact)
               if s.y < 300)
    assert all(s.hfr >= SIZE_FINE_MAX_BOX_HFR for s in detect_stars(blobs)
               if s.y < 300)
    assert stars_module.dark_blocks(stars_module.region_stats(compact)) is not None


def test_a_normal_obstructed_frame_is_untouched_by_the_sparse_path():
    """The control: with the block pass at full strength the result is the
    block pass's own list, as before."""
    frame = tree_frame(INTERIOR)
    found = find_obstruction(frame, detect_stars(frame))
    assert found is not None
    assert len(found.lit_stars) >= OBSTRUCTION_MIN_LIT_STARS


def test_a_thin_block_pass_keeps_the_verdict_on_compact_interior_stars(
        monkeypatch):
    frame = tree_frame(INTERIOR)
    first_pass = detect_stars(frame)
    _thin(monkeypatch)
    found = find_obstruction(frame, first_pass)
    assert found is not None, "the sparse lit side lost its verdict"
    assert len(found.lit_stars) >= OBSTRUCTION_MIN_LIT_STARS
    assert all(s.y < EDGE_ROW for s in found.lit_stars)
    assert all(s.hfr < SIZE_FINE_MAX_BOX_HFR for s in found.lit_stars)
    # no star twice: the made-up list holds each real star once
    places = {(round(s.x), round(s.y)) for s in found.lit_stars}
    assert len(places) == len(found.lit_stars)


def test_a_thin_block_pass_over_ring_like_stars_keeps_no_verdict(monkeypatch):
    """The ring guard. Wide blobs on the lit side are what the whole-frame
    detector counts as stars on a defocused frame: they do not make up the
    count."""
    frame = tree_frame(INTERIOR, sigma=5.0, amplitude=3000.0)
    first_pass = detect_stars(frame)
    assert len([s for s in first_pass if s.y < EDGE_ROW]) >= (
        OBSTRUCTION_MIN_LIT_STARS), "the fixture has no first-pass stars"
    _thin(monkeypatch, keep=0)
    assert find_obstruction(frame, first_pass) is None


def test_a_thin_block_pass_does_not_count_stars_at_the_edge(monkeypatch):
    """The edge guard. A star in a block the foreground touches is where a
    detector mistakes the edge itself for stars, so it does not make up the
    count."""
    frame = tree_frame(EDGE_TOUCHING)
    first_pass = detect_stars(frame)
    assert len([s for s in first_pass if s.y < EDGE_ROW]) >= (
        OBSTRUCTION_MIN_LIT_STARS), "the fixture has no first-pass stars"
    _thin(monkeypatch, keep=0)
    assert find_obstruction(frame, first_pass) is None


def test_a_thin_block_pass_needs_the_dark_side_empty(monkeypatch):
    """The dark side's evidence. With a star behind the foreground the dark
    side is not empty, and a sparse lit side cannot be told from a bright
    patch among the sky's own stars."""
    many = [(80 + 55 * i, 40 + 11 * (i % 15)) for i in range(15)]
    clean = tree_frame(many)
    planted = tree_frame(many + [(700, 900)])
    _thin(monkeypatch)
    assert find_obstruction(clean, detect_stars(clean)) is not None, (
        "the control, without the dark star, has no verdict")
    assert find_obstruction(planted, detect_stars(planted)) is None


@pytest.mark.parametrize("name", ["focus_8900", "focus_10200", "focus_10500",
                                  "focus_10900"])
def test_the_real_defocused_crops_still_read_no_obstruction(name):
    """The real rings the block pass was added for: geometry passes, the
    whole-frame pass counts nine to twenty-two stars, and none of them may
    make up the count."""
    frame = _sweep(name)
    assert stars_module.dark_blocks(stars_module.region_stats(frame)) is not None
    first_pass = detect_stars(frame)
    assert len(first_pass) >= OBSTRUCTION_MIN_LIT_STARS
    assert find_obstruction(frame, first_pass) is None
