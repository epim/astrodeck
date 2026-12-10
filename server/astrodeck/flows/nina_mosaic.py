# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Panels of a NINA sequence as one TARGET with a grid (#766, design section 5).

NINA's framing assistant adds one DeepSkyObjectContainer per panel. Six
unrelated targets are the wrong import of a mosaic, so ``nina_import`` asks
this module whether sibling containers are one rigid grid, and imports them
as separate targets (with a named reason) when they are not.

PURE: numbers in, numbers out. The grid is found from the panel CENTRES and
the position angle, never from NINA's panel numbers. NINA numbers panels
row-major from the top left of a frame drawn with east on the LEFT, so at
position angle 0 its panel 2 lies WEST of panel 1; AstroDeck's columns step
east. Reading NINA's number as a column would mirror the grid, so the row and
column come from the geometry and the number is only reported back
(``Grid.cells``) for the ``panels_renumbered`` note.

The fit, the layout and the rigid-grid tolerance are ``catalog.panel_csv``'s
(``fit_centre``, ``layout_cells``, ``RIGID_TOLERANCE``), so this path and the
Telescopius CSV path agree to the arcsecond.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from statistics import median

from ..catalog import panel_csv
from ..catalog.framing import project
from .to_plan import GRID_MAX, OVERLAP_MAX_PCT

#: Panel angles that differ by no more than this are one angle (design 5.4).
ANGLE_SAME_DEG = 0.5
#: NINA's "preserve alignment" drifts the angle by the meridian convergence:
#: panels within this of the most common angle are still one grid.
ANGLE_ACCEPT_DEG = 5.0
#: Two positions on an axis are one when they differ by less than this share
#: of the grid step (design 5.5).
SAME_POSITION_SHARE = 0.05
#: Below this spread (0.36 arcsec) a whole axis is one position: no real grid
#: has panels that close, so the spread is rounding in the file.
_AXIS_FLAT_DEG = 1e-4
#: Overlap measured along the columns and along the rows may differ by this
#: many percentage points before the camera is "not the one NINA framed for".
OVERLAP_AGREE_PCT = 2.0
#: A negative overlap smaller than this is rounding in the file, not a gap.
_GAP_ROUNDING_PCT = 0.5

_NUMBERED = re.compile(r"^(.*?)(\d+)\s*$", re.S)


class NotAGrid(ValueError):
    """The panels are not one rigid grid; ``str(e)`` says which test failed."""


@dataclass(frozen=True)
class Panel:
    """One panel container, centre in J2000 and AstroDeck's rotation."""
    ra_h: float
    dec: float
    rotation: float


@dataclass
class Grid:
    rows: int
    cols: int
    ra_h: float
    dec: float
    rotation: float
    #: 1-based ``(row, col)`` of each panel, in the order they were given.
    cells: list[tuple[int, int]]
    #: 1-based cells no panel occupies, row-major.
    skip: list[tuple[int, int]]
    angles_differ: bool = False
    #: Percent, None when no camera field was supplied.
    overlap_pct: float | None = None
    overlap_mismatch: str = ""
    #: Spacing of neighbouring panels along each axis, degrees (None for a
    #: single column or row).
    step_x: float | None = None
    step_y: float | None = None


def numbered_run(names: list[str], start: int) -> int:
    """How many names from ``start`` form a numbered run 1, 2, 3 ... with one
    common text before the integer (design 5.2). 0 when ``names[start]`` does
    not begin one (a run starts at 1) and 1 never counts: a run is two or more.
    """
    first = _NUMBERED.match(names[start] or "")
    if first is None or int(first.group(2)) != 1 or not first.group(1).strip():
        return 0
    prefix = first.group(1)
    n = 1
    for name in names[start + 1:]:
        m = _NUMBERED.match(name or "")
        if m is None or m.group(1) != prefix or int(m.group(2)) != n + 1:
            break
        n += 1
    return n if n >= 2 else 0


def broken_after(names: list[str], start: int, run: int) -> bool:
    """Does a name AFTER the run carry the run's text and another integer
    ("M31 Panel 1", "M31 Panel 2", "Core", "M31 Panel 4")? Then the numbering
    was broken by a rename, and the first panels are not a block of their own
    (design 5.2: the conservative direction)."""
    prefix = _NUMBERED.match(names[start]).group(1)
    for name in names[start + run:]:
        m = _NUMBERED.match(name or "")
        if m is not None and m.group(1) == prefix:
            return True
    return False


def common_name(names: list[str]) -> str:
    """The text the panel names share, with the word NINA puts before the
    integer dropped when another word remains: "M31 Panel 1" gives "M31"."""
    m = _NUMBERED.match(names[0])
    text = (m.group(1) if m else names[0]).strip()
    words = text.split()
    if len(words) > 1:
        words = words[:-1]
    return " ".join(words)


def _circular(a: float, b: float) -> float:
    d = abs(a - b) % 360.0
    return min(d, 360.0 - d)


def _axis(values: list[float], what: str) -> tuple[list[int], float | None, int]:
    """``(index per value, step, count)``: the distinct positions along one
    axis, as consecutive cells. A missing cell in the middle keeps its index
    (the step is the smallest spacing and every other spacing is a whole
    number of it). Raises ``NotAGrid`` for uneven spacing."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    s = [values[i] for i in order]
    gaps = [b - a for a, b in zip(s, s[1:])]
    top = max(gaps) if gaps else 0.0
    if top < _AXIS_FLAT_DEG:
        return [0] * n, None, 1
    ref = median([g for g in gaps if g > 0.5 * top])
    clusters: list[list[float]] = [[s[0]]]
    for gap, v in zip(gaps, s[1:]):
        if gap < SAME_POSITION_SHARE * ref:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    centres = [sum(c) / len(c) for c in clusters]
    step = min(b - a for a, b in zip(centres, centres[1:]))
    index_of = []
    for c in centres:
        k = round((c - centres[0]) / step)
        if abs((c - centres[0]) - k * step) > SAME_POSITION_SHARE * step:
            raise NotAGrid(f"the {what} are not evenly spaced")
        index_of.append(k)
    out = [0] * n
    for v_i, v in enumerate(values):
        nearest = min(range(len(centres)), key=lambda j: abs(centres[j] - v))
        out[v_i] = index_of[nearest]
    return out, step, index_of[-1] + 1


def grid_from_centres(panels: list[Panel],
                      optics: tuple[float, float] | None = None) -> Grid:
    """The rigid grid the panels lie on, or ``NotAGrid`` (design 5, tests 4
    and 5). ``optics`` is the camera field ``(fov_x_deg, fov_y_deg)``; with it
    the overlap is measured, without it the grid carries none."""
    n = len(panels)
    if n < 2:
        raise NotAGrid("a mosaic needs at least two panels")
    if n > GRID_MAX * GRID_MAX:
        raise NotAGrid(f"{n} panels are more than a {GRID_MAX} by {GRID_MAX} grid")

    rounded = [round(p.rotation, panel_csv.ANGLE_PLACES) for p in panels]
    rotation, _ = panel_csv.most_common(rounded)
    spread = max(_circular(r, rotation) for r in rounded)
    if spread > ANGLE_ACCEPT_DEG:
        raise NotAGrid(f"the panel angles differ by {spread:.1f} degrees, more "
                       f"than the {ANGLE_ACCEPT_DEG:g} a preserved alignment drifts")

    try:
        ra0, dec0 = panel_csv.mean_direction([(p.ra_h, p.dec) for p in panels])
    except panel_csv.PanelCsvError as e:
        raise NotAGrid(str(e)) from None
    theta = math.radians(rotation)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    gx: list[float] = []
    gy: list[float] = []
    for p in panels:
        xi, eta = project(p.ra_h, p.dec, ra0, dec0)
        gx.append(xi * cos_t + eta * sin_t)
        gy.append(-xi * sin_t + eta * cos_t)

    col_of, step_x, cols = _axis(gx, "columns")
    y_up, step_y, rows = _axis(gy, "rows")
    row_of = [rows - 1 - k for k in y_up]
    if rows > GRID_MAX or cols > GRID_MAX:
        raise NotAGrid(f"the grid is {cols} columns by {rows} rows; AstroDeck "
                       f"holds at most {GRID_MAX} a side")
    cells0 = list(zip(row_of, col_of))
    if len(set(cells0)) != n:
        raise NotAGrid("two panels fall in one cell of the grid")

    sx = step_x or step_y
    sy = step_y or step_x
    if not sx or not sy:
        raise NotAGrid("the panels share one position")
    layout = dict(rows=rows, cols=cols, overlap=0.0, rotation_deg=rotation,
                  fov_x_deg=sx, fov_y_deg=sy)
    given = {cell: (p.ra_h, p.dec) for cell, p in zip(cells0, panels)}
    ra_c, dec_c = panel_csv.fit_centre(given, layout)
    laid = panel_csv.layout_cells(ra_c, dec_c, layout)
    worst = max(math.hypot(*project(p.ra_h, p.dec, *laid[cell]))
                for cell, p in zip(cells0, panels))
    limit = panel_csv.RIGID_TOLERANCE * min(sx, sy)
    if worst > limit:
        raise NotAGrid(f"the worst panel sits {worst * 60.0:.1f} arcmin from its "
                       f"cell, more than the {limit * 60.0:.1f} a rigid grid allows")

    overlap_pct: float | None = None
    mismatch = ""
    if optics is not None:
        fov_x, fov_y = optics
        along_cols = (1.0 - step_x / fov_x) * 100.0 if step_x else None
        along_rows = (1.0 - step_y / fov_y) * 100.0 if step_y else None
        if along_cols is not None and along_rows is not None \
                and abs(along_cols - along_rows) > OVERLAP_AGREE_PCT:
            mismatch = (f"the panels overlap {along_cols:.1f} percent along the "
                        f"columns and {along_rows:.1f} along the rows")
        measured = along_cols if along_cols is not None else along_rows
        if measured < -_GAP_ROUNDING_PCT or measured > OVERLAP_MAX_PCT:
            raise NotAGrid(f"the panels overlap {measured:.1f} percent of the "
                           f"supplied camera field, outside 0 to "
                           f"{OVERLAP_MAX_PCT:g}")
        overlap_pct = round(max(0.0, measured), 1)

    absent = [(r + 1, c + 1) for r in range(rows) for c in range(cols)
              if (r, c) not in given]
    return Grid(
        rows=rows, cols=cols, ra_h=ra_c, dec=dec_c, rotation=rotation,
        cells=[(r + 1, c + 1) for r, c in cells0], skip=absent,
        angles_differ=spread > ANGLE_SAME_DEG, overlap_pct=overlap_pct,
        overlap_mismatch=mismatch, step_x=step_x, step_y=step_y)
