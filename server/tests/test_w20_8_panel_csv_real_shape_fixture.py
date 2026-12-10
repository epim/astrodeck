# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The panel importer against a whole 2 x 2 file with EVERY column a Telescopius
export has, in the shape the one real export we know has (#178, wave 20 WP 20.8).

The two files already in the tree each miss part of that: the forum paste in
``test_w3_9_panel_csv_real_sample.py`` has the real header but is a 1 x 2 grid
of three rows, and ``fixtures/telescopius_2x2_pa30.csv`` is a 2 x 2 but is
written in the issue's documented column names (bare ``width`` and ``height``,
degrees, ``hh mm ss`` text). ``fixtures/telescopius_2x2_pa30_real_shape.csv``
is the 2 x 2 in the real shape: the exact nine-column header (Pane, RA, DEC,
Position Angle (East), Pane width (arcmins), Pane height (arcmins), Overlap,
Row, Column), a ``Center`` row with ``-`` for Row and Column, the typographic
marks, arcminutes and a percent. Its pane centres are those of the synthesised
file (laid out by an independent script), rounded to whole seconds as the real
sample is. It is STILL NOT A DOWNLOAD: the owner's real file replaces it
(issue 178).

NAMED MUTANT (from a byte backup of ``catalog/panel_csv.py``): ``_is_centre_row``
returning False. The Center row then reads as a pane with Row '-' and
``test_the_real_shape_file_imports_as_the_2x2_at_rotation_330`` is RED.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

from astrodeck.catalog import coords, panel_csv
from astrodeck.catalog.framing import MosaicSpecIn, compute_mosaic

FIXTURE = Path(__file__).parent / "fixtures" / "telescopius_2x2_pa30_real_shape.csv"

#: Every column a Telescopius export carries, in its order.
TELESCOPIUS_HEADER = [
    "Pane", "RA", "DEC", "Position Angle (East)", "Pane width (arcmins)",
    "Pane height (arcmins)", "Overlap", "Row", "Column"]

#: The place the file was laid out about (M31), to the file's whole seconds.
CENTRE_RA_HOURS = 0.7123055555555556
CENTRE_DEC_DEG = 41.26916666666667


def _warned(answer: dict, needle: str) -> bool:
    return any(needle in w for w in answer["warnings"])


def _text() -> str:
    return FIXTURE.read_bytes().decode("utf-8")


def test_the_fixture_carries_every_telescopius_column_and_a_center_row():
    lines = _text().splitlines()
    assert [c.strip() for c in lines[0].split(",")] == TELESCOPIUS_HEADER
    assert list(panel_csv.COLUMNS) == TELESCOPIUS_HEADER
    rows = [[c.strip() for c in ln.split(",")] for ln in lines[1:]]
    assert [r[0] for r in rows] == ["Center", "Pane 1", "Pane 2", "Pane 3", "Pane 4"]
    assert all(len(r) == len(TELESCOPIUS_HEADER) for r in rows)
    assert rows[0][-2:] == ["-", "-"]
    assert [(r[-2], r[-1]) for r in rows[1:]] == [("1", "1"), ("1", "2"), ("2", "1"), ("2", "2")]
    assert not lines[0].startswith("#") and not _text().startswith("\ufeff")


def test_the_real_shape_file_imports_as_the_2x2_at_rotation_330():
    answer = panel_csv.parse_csv(_text())
    draft = answer["draft"]
    assert (draft["rows"], draft["cols"]) == (2, 2)
    assert draft["skip"] == ""
    assert draft["overlap"] == pytest.approx(20.0)
    # Arcminutes in the file, degrees in the draft.
    assert draft["fovX"] == pytest.approx(2.0)
    assert draft["fovY"] == pytest.approx(1.33)
    # Position angle 30 east of north is rotation 360 - 30.
    assert draft["rotation"] == pytest.approx(330.0)
    ra, dec = coords.parse_ra(draft["ra"]), coords.parse_dec(draft["dec"])
    # Whole seconds of RA are up to 7.5 arcsec of true RA at this declination.
    assert abs(ra - CENTRE_RA_HOURS) * 15.0 * math.cos(math.radians(dec)) < 10 / 3600
    assert abs(dec - CENTRE_DEC_DEG) < 10 / 3600
    # The four panes fit a rigid grid at that angle, and the file stated every unit.
    assert not _warned(answer, "rigid"), answer["warnings"]
    assert not _warned(answer, "no unit"), answer["warnings"]
    assert not _warned(answer, "degrees"), answer["warnings"]


def test_the_imported_grid_lays_the_file_panes_back_where_the_file_has_them():
    draft = panel_csv.parse_csv(_text())["draft"]
    panels = compute_mosaic(MosaicSpecIn(
        ra_hours=coords.parse_ra(draft["ra"]), dec_deg=coords.parse_dec(draft["dec"]),
        rows=draft["rows"], cols=draft["cols"], overlap=draft["overlap"] / 100.0,
        rotation_deg=draft["rotation"], fov_x_deg=draft["fovX"],
        fov_y_deg=draft["fovY"]))["panels"]
    rows = [[c.strip() for c in ln.split(",")] for ln in _text().splitlines()[2:]]
    for row in rows:
        r, c = int(row[-2]) - 1, int(row[-1]) - 1
        panel = next(p for p in panels if (p["row"], p["col"]) == (r, c))
        sep_deg = math.hypot(
            (panel_csv._ra_cell(row[1], row[0])[1] - panel["ra_hours"]) * 15.0 * math.cos(math.radians(panel["dec_deg"])),
            panel_csv._dec_cell(row[2], row[0]) - panel["dec_deg"])
        assert sep_deg < 10 / 3600, (row[0], sep_deg)


@pytest.mark.parametrize("variant", ["bom", "crlf", "plain_marks", "bom_crlf"])
def test_a_download_with_a_byte_order_mark_or_windows_line_ends_reads_the_same(variant):
    """A download is bytes, not the text above: a Windows browser may add a
    byte-order mark and CRLF line ends, and a viewer may have turned the marks
    into ASCII. None of these changes what the file says."""
    text = _text()
    if "plain_marks" in variant:
        text = text.replace("\u2019", "'").replace("\u00ba", "\u00b0")
    if "crlf" in variant:
        text = text.replace("\n", "\r\n")
    if "bom" in variant:
        text = "\ufeff" + text
    assert panel_csv.parse_csv(text)["draft"] == panel_csv.parse_csv(_text())["draft"]
