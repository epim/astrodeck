# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 12.2 (#1228): the assembled mosaic preview reads the solve's parity.

The preview used to ASSUME the standard parity (east to the left in a plate
solve, columns running west, rows north). A rig whose optical train mirrors the
image, or a driver that writes the other row order, has solutions of the other
parity, and each panel was drawn flipped. The parity is in the stamped WCS of
the panel's saved lights; the preview now lays each panel's stack grid on the
corners of one saved light's solution (``coverage.frame_footprint``, pixel
order), so no parity is assumed where a solution exists.

THE FIXTURES are two renderings of one made-up sky. The sky is a function of
the tangent-plane offset (a gradient and an off-centre bright feature, so it
has no symmetry a flip could hide behind). Each panel's array is that sky
sampled through the panel's own WCS: the standard one (CD1_1 < 0, CD2_2 > 0)
and the mirrored one (the columns reversed in the array, CD1_1 > 0): the two
describe the same sky, so the assembled pictures must agree.

Mutant ``M1-parity-assumed`` (``mosaic_preview._laid_out``'s test of
``placement.corners`` made ``False and ...``, so the saved light's corners are
ignored): the mirrored picture is drawn flipped, ``test_a_mirrored_train_draws_the_same_sky_as_a_standard_one`` fails
with ``the mirrored picture differs from the standard one``.
"""
import math

import numpy as np
import pytest
from astropy.io import fits

from astrodeck.catalog import framing
from astrodeck.imaging import mosaic_preview
from astrodeck.imaging.sessionstack import PanelPlanes
from astrodeck.sequence import coverage
from astrodeck.sequence.models import ExposureStep, SequencePlan, Target, TargetGroup
from astrodeck.sequence.session import SessionFrame

RA0, DEC0 = 7.1234, 21.4321
NX, NY = 120, 80
SCALE = 0.02                    # degrees a pixel
FOV = (NX * SCALE, NY * SCALE)
#: Panel centres as tangent-plane offsets from the mosaic centre, degrees: a
#: 20 percent overlap along x.
OFFSETS = {"A": (-1.0, 0.0), "B": (1.0, 0.0)}


@pytest.fixture(autouse=True)
def _fresh_memo():
    coverage.clear_memo()
    yield
    coverage.clear_memo()


def sky(xi: np.ndarray, eta: np.ndarray) -> np.ndarray:
    """The made-up sky: a gradient and one off-centre blob, in ADU."""
    blob = 3000.0 * np.exp(-((xi - 1.4) ** 2 + (eta - 0.3) ** 2) / 0.05)
    return (1000.0 + 400.0 * xi + 900.0 * eta + blob).astype(np.float32)


def _panel_centre(key: str) -> tuple[float, float]:
    return framing.deproject(*OFFSETS[key], RA0, DEC0)


def _write_light(path, key: str, mirrored: bool, *, stamp: bool = True):
    """A saved light of panel ``key``: the sky through the panel's WCS, with the
    columns reversed and CD1_1 flipped for a mirrored train."""
    xi0, eta0 = OFFSETS[key]
    cols = np.arange(NX)[None, :] + 1 - (NX + 1) / 2.0
    rows = np.arange(NY)[:, None] + 1 - (NY + 1) / 2.0
    cd11 = SCALE if mirrored else -SCALE
    data = sky(xi0 + cd11 * cols + 0.0 * rows, eta0 + SCALE * rows + 0.0 * cols)
    ra, dec = _panel_centre(key)
    hdu = fits.PrimaryHDU(np.clip(data, 0, 65535).astype(np.uint16))
    if stamp:
        hdu.header.update({
            "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN",
            "CRVAL1": ra * 15.0, "CRVAL2": dec,
            "CRPIX1": (NX + 1) / 2.0, "CRPIX2": (NY + 1) / 2.0,
            "CD1_1": cd11, "CD1_2": 0.0, "CD2_1": 0.0, "CD2_2": SCALE})
    hdu.writeto(path, overwrite=True)
    return np.asarray(hdu.data)


def _plan() -> SequencePlan:
    targets = []
    for key in OFFSETS:
        ra, dec = _panel_centre(key)
        targets.append(Target(
            id=f"t-{key}", name=key, ra_hours=ra, dec_deg=dec,
            mosaic_group="g1",
            steps=[ExposureStep(id=f"s-{key}", filter="L", exposure_s=60,
                                count=3)]))
    group = TargetGroup(id="g1", name="M", pa_deg=0.0,
                        geometry={"rows": 1, "cols": 2, "fov_x": FOV[0],
                                  "fov_y": FOV[1], "overlap": 0.2})
    return SequencePlan(name="mosaic", targets=targets, groups=[group])


def _frames(tmp_path, mirrored: bool, *, stamp: bool = True):
    """One banked light per panel, and the panel planes the stacker would hold:
    the array written to the FITS, as the stack grid is."""
    frames, panels = [], {}
    for key in OFFSETS:
        path = tmp_path / f"{key}-{'m' if mirrored else 's'}.fits"
        data = _write_light(path, key, mirrored, stamp=stamp)
        frames.append(SessionFrame(path=str(path), target_id=f"t-{key}",
                                   step_id=f"s-{key}"))
        panels[f"t-{key}"] = PanelPlanes(f"t-{key}", key, 1, {"L": data})
    return frames, panels


def _assemble(plan, frames, panels):
    table = mosaic_preview.placements_for(plan, set(panels), frames)
    return mosaic_preview.place_panels(table, panels, size=700)


def test_a_mirrored_train_draws_the_same_sky_as_a_standard_one(tmp_path):
    plan = _plan()
    std = _assemble(plan, *_frames(tmp_path, mirrored=False))
    mir = _assemble(plan, *_frames(tmp_path, mirrored=True))
    a, b = std.planes["L"], mir.planes["L"]
    assert a.shape == b.shape
    both = std.cover["L"] & mir.cover["L"]
    assert both.mean() > 0.5
    # The blob sits east of the mosaic centre, so it must be on the picture's
    # left in both; a flipped panel moves it to the other side of its panel.
    assert np.abs(a - b)[both].max() < 0.02 * float(a[both].max()), \
        "the mirrored picture differs from the standard one"


def test_the_standard_picture_puts_the_east_blob_on_the_left(tmp_path):
    """Pins the fixture itself: the sky's feature is east, so on the left."""
    got = _assemble(_plan(), *_frames(tmp_path, mirrored=False))
    plane = got.planes["L"]
    row, col = np.unravel_index(int(np.argmax(plane)), plane.shape)
    assert col < plane.shape[1] / 2


def test_each_panel_says_whether_its_placement_was_measured(tmp_path):
    plan = _plan()
    frames, panels = _frames(tmp_path, mirrored=False)
    got = _assemble(plan, frames[:1], panels)       # only A has a light
    placed = {row["key"]: row["placement"] for row in got.panels}
    assert placed == {"t-A": "measured", "t-B": "assumed"}
    _jpeg, meta = mosaic_preview.render(got)
    assert {r["key"]: r["placement"] for r in meta["panels"]} == placed
    assert meta["measured"] == 1 and meta["assumed"] == 1


def test_unsolved_lights_keep_the_assumed_placement(tmp_path):
    plan = _plan()
    frames, panels = _frames(tmp_path, mirrored=False, stamp=False)
    got = _assemble(plan, frames, panels)
    assert {r["placement"] for r in got.panels} == {"assumed"}
    plain = mosaic_preview.place_panels(
        mosaic_preview.placements_for(plan, set(panels)), panels, size=700)
    assert np.array_equal(got.planes["L"], plain.planes["L"])


def test_a_panel_with_no_saved_light_is_assumed_and_shares_the_canvas(tmp_path):
    """Mixed panels: A measured (mirrored), B assumed (standard). One canvas,
    and B is where the plan puts it."""
    plan = _plan()
    frames, panels = _frames(tmp_path, mirrored=True)
    mixed = _assemble(plan, frames[:1], panels)
    full = _assemble(plan, [], panels)
    assert mixed.planes["L"].shape == full.planes["L"].shape
    h, w = mixed.planes["L"].shape
    # B is the east panel: its outer (left) half is the assumed placement.
    left = (slice(h // 4, 3 * h // 4), slice(0, w // 4))
    a, b = mixed.planes["L"][left], full.planes["L"][left]
    # The tangent point is the mean of the rings, so the canvas moves by a
    # fraction of a pixel when one ring is measured: close, not identical.
    assert np.abs(a - b).max() < 0.01 * float(b.max())


def test_the_first_effective_light_with_a_solution_is_the_one_read(tmp_path):
    plan = _plan()
    frames, panels = _frames(tmp_path, mirrored=True)
    unsolved = tmp_path / "A-unsolved.fits"
    _write_light(unsolved, "A", True, stamp=False)
    rejected = SessionFrame(path=frames[0].path, target_id="t-A",
                            step_id="s-A", auto_accepted=False)
    ledger = [SessionFrame(path=str(unsolved), target_id="t-A", step_id="s-A"),
              rejected, frames[0], frames[1]]
    got = _assemble(plan, ledger, panels)
    assert {r["key"]: r["placement"] for r in got.panels}["t-A"] == "measured"
    only_rejected = _assemble(plan, [rejected], panels)
    assert {r["key"]: r["placement"] for r in only_rejected.panels}["t-A"] == \
        "assumed"


def test_a_solution_off_its_own_tile_does_not_place_the_panel(tmp_path):
    """A false solve, or a light shot more than a field away: drawn where it
    claims to be it would stretch the canvas across the gap. The panel keeps
    the plan's placement and says so. Mutant ``M2-off-tile-trusted``
    (``_corners_on_panel`` returns the corners whatever the check says):
    fails with ``'measured' == 'assumed'``."""
    plan = _plan()
    frames, panels = _frames(tmp_path, mirrored=False)
    with fits.open(frames[0].path, mode="update") as hdul:
        hdul[0].header["CRVAL2"] = DEC0 + 5.0       # five degrees north of A
    got = _assemble(plan, frames, panels)
    placed = {row["key"]: row["placement"] for row in got.panels}
    assert placed == {"t-A": "assumed", "t-B": "measured"}
    plain = _assemble(plan, [], panels)
    assert got.planes["L"].shape == plain.planes["L"].shape


def test_a_dark_is_not_a_light_to_read(tmp_path):
    plan = _plan()
    plan.targets[0].steps[0].frame_type = "Dark"
    frames, panels = _frames(tmp_path, mirrored=True)
    got = _assemble(plan, frames, panels)
    assert {r["key"]: r["placement"] for r in got.panels}["t-A"] == "assumed"


def test_the_measured_ring_is_the_saved_corners_in_pixel_order(tmp_path):
    frames, _panels = _frames(tmp_path, mirrored=True)
    corners = coverage.frame_footprint(frames[0].path).corners
    ring = mosaic_preview._measured_ring(corners)
    # Grid corner (0, 0), (w, 0), (w, h), (0, h) sit on ring slots 2, 0, 1, 3.
    pixel = [ring[i] for i in mosaic_preview._PIXEL_CORNERS]
    assert pixel == [corners[0], corners[3], corners[2], corners[1]]
    assert not math.isnan(sum(c[0] for c in ring))
