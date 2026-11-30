# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 13.4 (#1287): the preview reads the lit part of an obstructed frame, and
a defocused frame is not called obstructed.

TWO LEFTOVERS OF #1145 (PR #1286).

1. ``Hub._publish_preview`` measured the published star count, the HFR readout,
   the star overlay and the Bahtinov centre on the WHOLE-frame detector, which
   over-counts along an obstruction's edge and misses the lit side's faint
   stars (a half-tree frame with 60 planted stars: 19 found). It now asks
   ``find_obstruction`` and, when there is one, publishes what the block-by-
   block detector found on the lit side. A frame of one population publishes
   exactly what the analyses say of the whole-frame star list (a reference
   computed in the same process; a recording would be a fact about one
   machine's numerics).
2. The block geometry cannot tell a tree from the empty sky round one
   defocused star. On the repo's real focus-sweep crops (each one defocused
   source: a ring with a dark hole) eight read OBSTRUCTED; so did one real
   in-focus NGC 604 sub (``jump_R60``: a 5 ADU rise toward a bright star
   against a pixel sigma of 27 ADU). ``find_obstruction`` now also asks that
   the drop from the sky to the foreground exceed the pixel noise
   (``OBSTRUCTION_MIN_DROP_SIGMA``) and that the lit side's stars survive the
   block-by-block detector (``Obstruction.lit_stars``).

NO REAL OBSTRUCTED FRAME is committed anywhere in the repository. "A real
obstructed frame" below is a real in-focus star field with a smooth dark
foreground composited under a straight edge (``behind_tree``), plus WP 8.5's
synthetic tree frames. The weakest of these sits at 1.26 pixel sigmas of drop,
the floor is 1.0 and the strongest refused geometry is 0.74.

MUTANT RUN, 2026-11-30, each from a byte backup restored and sha256-verified:
see the report of WP 13.4 for the failing assertions.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import numpy as np
import pytest

from astrodeck.hub import Hub
from astrodeck.imaging.clouds import cloud_score
from astrodeck.imaging import stars as stars_module
from astrodeck.imaging.frame_class import FrameClass, classify
from astrodeck.imaging.stars import (OBSTRUCTION_MIN_LIT_STARS, detect_stars,
                                     find_obstruction, grade_frame,
                                     region_stats)

_HERE = Path(__file__).resolve().parent
FIXTURES = _HERE / "fixtures"
for _extra in (_HERE, FIXTURES / "frame_class"):
    if str(_extra) not in sys.path:
        sys.path.append(str(_extra))
import synth_frames as synth  # noqa: E402
from test_w8_5_regional_measurement import faint_sky_and_tree  # noqa: E402


# ---------------------------------------------------------------- the frames

def _fits(name: str) -> np.ndarray:
    from astropy.io import fits
    return fits.getdata(FIXTURES / "ngc604_20260906" / f"{name}.fits.gz")


def _sweep(name: str) -> np.ndarray:
    return np.load(FIXTURES / "focus_sweep" / f"{name}.npz")["data"]


def _star_noise(name: str) -> np.ndarray:
    return np.load(FIXTURES / "star_noise" / f"{name}.npz")["data"]


def behind_tree(data: np.ndarray, edge_fraction: float, drop: float,
                seed: int = 1) -> np.ndarray:
    """A real frame with a smooth foreground over everything below
    ``edge_fraction`` of its height: the rows below are replaced by the
    frame's own sky level minus ``drop`` ADU, with the frame's own pixel noise,
    across a soft edge six rows wide. The sky and its stars above are the real
    frame's, untouched."""
    rng = np.random.default_rng(seed)
    height, width = data.shape
    sky = data.astype(np.float64)
    median = float(np.median(sky))
    sigma = 1.4826 * float(np.median(np.abs(sky - median)))
    below = (0.5 * (1.0 + np.tanh((np.arange(height)[:, None]
                                   - int(height * edge_fraction)) / 6.0))
             * np.ones((1, width)))
    foreground = rng.normal(median - drop, sigma, sky.shape)
    framed = (1.0 - below) * sky + below * foreground
    return np.clip(np.rint(framed), 0, 65535).astype(np.uint16)


#: Where the half-tree frame's edge sits.
HALF_EDGE_ROW = 500


#: Every real fixture frame, by name, and where it is loaded from.
SWEEP_NAMES = ["focus_4900", "focus_5900", "focus_6900", "focus_7900",
               "focus_8900", "focus_9300", "focus_9600", "focus_9900",
               "focus_10200", "focus_10500", "focus_10900", "focus_11900",
               "focus_12900", "focus_13900", "focus_14900"]
NGC_NAMES = ["clean_R60", "donut_L60", "donutfield_L60", "doubleblob_L60",
             "jump_R60", "m33core_G60", "m33field_G60", "pedrift_L60",
             "staircase_G60", "tail_Ha300"]


def real_frame(name: str) -> np.ndarray:
    if name in SWEEP_NAMES:
        return _sweep(name)
    if name in NGC_NAMES:
        return _fits(name)
    return _star_noise(name)


#: The frames block geometry alone takes for an obstruction: eight defocused
#: sweep crops, each one star blown into a ring (the pictures, looked at, are
#: a ring with a dark hole on a flat sky; 4900 is a halo cut by the crop edge),
#: and one in-focus sub whose block levels rise 5 ADU toward a bright star.
FORMERLY_OBSTRUCTED_DEFOCUSED = ["focus_4900", "focus_7900", "focus_8900",
                                 "focus_9300", "focus_9600", "focus_10200",
                                 "focus_10500", "focus_10900"]
FORMERLY_OBSTRUCTED_IN_FOCUS = ["jump_R60"]

#: What every OTHER real fixture read before this change, and must still read:
#: nothing about them moved.
#:
#: THE CLASS IS A SET where the frame's bright-star count sits within a few of
#: ``STARS_MIN_BRIGHT`` (15): clean_R60 counts 16, doubleblob_L60 15, pedrift_L60
#: 12 on the Windows machine this was written on, and a detector that splits or
#: merges one blended star differently on another platform moves such a frame
#: between STARS and UNKNOWN. What this change must not do to them is call them
#: OBSTRUCTED, and that is what the set says. Every other entry is a single
#: class held with a wide margin (bright stars 31 or more against 15, cloud
#: scores 0.89 and up against 0.5, or 7 or fewer bright stars).
UNCHANGED_CLASS = {
    "focus_5900": {FrameClass.CLOUD}, "focus_6900": {FrameClass.CLOUD},
    "focus_9900": {FrameClass.UNKNOWN}, "focus_11900": {FrameClass.UNKNOWN},
    "focus_12900": {FrameClass.CLOUD}, "focus_13900": {FrameClass.CLOUD},
    "focus_14900": {FrameClass.CLOUD},
    "clean_R60": {FrameClass.STARS, FrameClass.UNKNOWN},
    "donut_L60": {FrameClass.UNKNOWN},
    "donutfield_L60": {FrameClass.STARS},
    "doubleblob_L60": {FrameClass.STARS, FrameClass.UNKNOWN},
    "m33core_G60": {FrameClass.UNKNOWN}, "m33field_G60": {FrameClass.STARS},
    "pedrift_L60": {FrameClass.STARS, FrameClass.UNKNOWN},
    "staircase_G60": {FrameClass.STARS},
    "tail_Ha300": {FrameClass.UNKNOWN},
    "blank_overcast": {FrameClass.CLOUD}, "star_field": {FrameClass.STARS},
}


# ------------------------------------------------- a defocused frame (item 2)

@pytest.mark.parametrize("name", FORMERLY_OBSTRUCTED_DEFOCUSED)
def test_a_defocused_sweep_frame_is_not_called_obstructed(name):
    got = classify(_sweep(name))
    assert got is not FrameClass.OBSTRUCTED, (
        f"{name}: a defocused star (a ring on a flat sky) read OBSTRUCTED")


@pytest.mark.parametrize("name", FORMERLY_OBSTRUCTED_IN_FOCUS)
def test_an_in_focus_ngc604_sub_is_not_called_obstructed(name):
    got = classify(_fits(name))
    assert got is not FrameClass.OBSTRUCTED, (
        f"{name}: a real in-focus sub read OBSTRUCTED")


@pytest.mark.parametrize("name", sorted(UNCHANGED_CLASS))
def test_every_other_real_fixture_reads_what_it_always_read(name):
    got = classify(real_frame(name))
    assert got in UNCHANGED_CLASS[name], (
        f"{name}: read {got.value}, expected one of "
        f"{sorted(c.value for c in UNCHANGED_CLASS[name])}")


#: A real in-focus field with a foreground over part of it: where the edge is
#: (fraction of the height that stays sky) and how far the foreground sits
#: under the sky, in ADU. The weakest pair, m33field with a 60 ADU drop, is
#: 1.26 pixel sigmas.
TREE_CASES = [
    ("m33field_G60", 0.2, 60), ("m33field_G60", 0.5, 150),
    ("m33field_G60", 0.35, 300), ("clean_R60", 0.75, 150),
    ("donutfield_L60", 0.35, 150),
    ("staircase_G60", 0.5, 150), ("doubleblob_L60", 0.65, 150),
]


@pytest.mark.parametrize("name,edge,drop", TREE_CASES)
def test_a_real_field_behind_a_foreground_still_has_an_obstruction(
        name, edge, drop):
    """``find_obstruction`` is the verdict the cloud score and the classifier
    both read. (``classify`` itself answers STARS for a lit side holding fifteen
    bright stars, whatever else is in the frame, so a rich field is checked at
    the test it rests on.)"""
    framed = behind_tree(_fits(name), edge, drop)
    found = find_obstruction(framed, detect_stars(framed))
    assert found is not None, (
        f"{name} with a foreground below {edge:.0%} of its height, {drop} ADU "
        f"under the sky, no longer has an obstruction")
    assert cloud_score(framed).obstructed, f"{name} {edge} {drop}: cloud"


@pytest.mark.parametrize("edge", [0.75, 0.8])
def test_a_sparse_real_field_behind_a_foreground_reads_obstructed(edge):
    framed = behind_tree(_fits("clean_R60"), edge, 150)
    assert classify(framed) is FrameClass.OBSTRUCTED


@pytest.mark.parametrize("edge_row", [130, 360, 500, 700])
def test_the_synthetic_tree_frames_still_read_obstructed(edge_row):
    frame = synth.obstructed_frame(seed=5, stars=8, edge_row=edge_row,
                                   wobble=0)
    assert classify(frame) is FrameClass.OBSTRUCTED, f"edge row {edge_row}"


def test_a_defocused_crop_is_still_a_two_population_frame_to_the_geometry():
    """Why the geometry alone cannot be trusted with these frames, kept as a
    fact the fix leans on: focus_8900's block levels DO form a dark region with
    a sharp edge, and the whole-frame detector DOES find twenty-odd 'stars' on
    its lit side. What it lacks is stars that survive their own sky."""
    frame = _sweep("focus_8900")
    assert stars_module.dark_blocks(region_stats(frame)) is not None
    first_pass = detect_stars(frame)
    assert len(first_pass) >= 3 * OBSTRUCTION_MIN_LIT_STARS
    assert find_obstruction(frame, first_pass) is None


def test_a_foreground_under_the_pixel_noise_is_not_a_foreground():
    """The floor (``OBSTRUCTION_MIN_DROP_SIGMA``) in isolation: the same tree
    frame, its foreground about half a pixel sigma under the sky of 600 ADU, is
    no obstruction; about three sigmas under, it is. Pixel sigma is what
    ``dark_blocks`` reads: the median of the blocks' own."""
    shallow = synth.obstructed_frame(seed=21, stars=30, edge_row=500,
                                     wobble=0, dark_level=594.0)
    deep = synth.obstructed_frame(seed=21, stars=30, edge_row=500, wobble=0,
                                  dark_level=565.0)
    for frame, drop, low, high in ((shallow, 6.0, 0.3, 0.9),
                                   (deep, 35.0, 2.5, 4.0)):
        sigma = float(np.median(region_stats(frame).noise))
        assert low < drop / sigma < high, (
            f"the fixture drifted: {drop / sigma:.2f} pixel sigmas")
    assert find_obstruction(shallow, detect_stars(shallow)) is None
    assert find_obstruction(deep, detect_stars(deep)) is not None


# ------------------------------------------------ the preview path (item 1)

class _Frame:
    rendered_bytes = None

    def __init__(self, data):
        self.data = data
        self.exposure_s = 2.0
        self.gain = 100
        self.binning = 1
        self.full_well = 65535
        self.bayer_pattern = None
        self.saved_path = None
        self.data_is_linear = True


def publish(data: np.ndarray, *, bahtinov: bool = False) -> dict:
    """The real ``Hub._publish_preview`` on ``data``; the only thing standing
    in is the frame object the camera would have handed over."""
    hub = Hub()
    if bahtinov:
        hub.arm_bahtinov(tol_px=1.5)
    return asyncio.run(hub._publish_preview(_Frame(data)))


def lit_figures(frame: np.ndarray) -> tuple[dict, int]:
    """What the lit side of an obstructed ``frame`` reads, by the grader on
    the block-by-block detector, and how many stars the whole-frame detector
    finds in the same frame: the two numbers the preview must not confuse."""
    whole = detect_stars(frame)
    found = find_obstruction(frame, whole)
    assert found is not None, "the fixture is not obstructed"
    lit = [s for s in detect_stars(frame, obstruction=found)
           if not found.covers(s)]
    return grade_frame(frame, full_well=65535, stars=lit), len(whole)


def _is_the_planted_count(found: int, planted: int) -> bool:
    """Within a few of the stars planted above the edge. The block-by-block
    detector finds all 80 on this seed here, and the whole-frame one 67; the
    window (planted - 4 to planted + 2) keeps a platform's one-star difference
    from failing the test and still excludes the whole-frame list by 9."""
    return planted - 4 <= found <= planted + 2


def test_a_half_tree_frame_publishes_the_stars_of_its_lit_half():
    """Eighty stars from 150 to 4000 ADU planted above the edge (WP 8.5's
    ``faint_sky_and_tree``). The whole-frame detector finds 67 of them on this
    seed (19 on a deeper tree); the preview must publish all that are there."""
    frame, _alone, where = faint_sky_and_tree(HALF_EDGE_ROW)
    info = publish(frame)
    assert _is_the_planted_count(info["stars"], len(where)), (
        f"published {info['stars']} stars of {len(where)} planted in the lit "
        f"half")
    assert _is_the_planted_count(len(info["star_list"]), len(where))
    assert max(m["y"] for m in info["star_list"]) < HALF_EDGE_ROW, (
        "a star mark was drawn on the foreground")


def test_a_real_field_behind_a_foreground_publishes_the_per_region_figures():
    frame = behind_tree(_fits("m33field_G60"), 0.5, 150)
    want, whole_count = lit_figures(frame)
    info = publish(frame)
    assert want["stars"] != whole_count, (
        "the fixture no longer tells the two detectors apart")
    assert info["stars"] == want["stars"], (
        f"published {info['stars']} stars, the lit side holds {want['stars']} "
        f"(the whole frame reads {whole_count})")
    assert info["hfr"] == want["hfr"]
    assert info["star_list"] == want["star_list"]
    assert info["cloud"]["obstructed"] is True


def test_an_obstructed_frames_payload_has_the_keys_of_an_unobstructed_one():
    """The preview is a wire shape (COMMON rule 12): the same keys, whichever
    detector fed them. The cloud dict's two extra keys on an obstructed frame
    are WP 8.5's and are the only difference."""
    field = _fits("m33field_G60")
    plain = publish(field)
    framed = publish(behind_tree(field, 0.5, 150))
    assert sorted(framed) == sorted(plain)


def test_the_bahtinov_analysis_is_centred_on_a_star_of_the_lit_side(
        monkeypatch):
    """The Radon fit centres on the brightest star it is handed. Handed the
    whole-frame list of an obstructed frame it may centre on an edge artefact;
    it must get stars the foreground does not cover."""
    import astrodeck.imaging as imaging
    seen = {}
    real = imaging.analyze_bahtinov

    def spy(sub, centre, **kwargs):
        seen["stars"] = kwargs["stars"]
        return real(sub, centre, **kwargs)

    monkeypatch.setattr(imaging, "analyze_bahtinov", spy)
    frame, _alone, where = faint_sky_and_tree(HALF_EDGE_ROW)
    publish(frame, bahtinov=True)
    handed = seen["stars"]
    assert _is_the_planted_count(len(handed), len(where)), (
        f"the analysis was handed {len(handed)} of {len(where)} stars")
    assert max(s.y for s in handed) < HALF_EDGE_ROW, (
        "the analysis was handed a star on the foreground")


UNOBSTRUCTED = [("clean_R60", _fits, False), ("star_field", _star_noise, True),
                ("donutfield_L60", _fits, False)]

#: The payload keys of an unobstructed frame that never depend on what the
#: stars look like, pinned as a literal so a key added or dropped by accident
#: fails. The ``OPTIONAL_KEYS`` are present when their analysis answered (a
#: tilt needs enough populated zones, a defocus reading needs a dominant blob,
#: the Bahtinov verdict needs the aid armed); the test below ties each to the
#: direct call.
BASE_KEYS = [
    "auto_levels", "bayer_pattern", "binning", "cloud", "data_height",
    "data_is_linear", "data_width", "display_height", "display_width", "ecc",
    "exposure_s", "full_well", "gain", "has_lossless", "hfr", "histogram",
    "histogram_domain", "histogram_linear", "id", "is_stretched", "mime",
    "pixel_scale_arcsec", "saved_local", "saved_path", "source",
    "star_flux_median", "star_list", "stars", "stats", "ts"]
OPTIONAL_KEYS = {"tilt", "defocus_r80", "defocus_snr", "bahtinov"}


def _spy_on_the_analyses(monkeypatch) -> dict:
    """Wrap, call-through, each analysis ``_publish_preview`` hands the star
    list to, and record the list each was given."""
    import astrodeck.hub as hub_module
    import astrodeck.imaging as imaging
    import astrodeck.imaging.defocus as defocus
    handed: dict = {}

    def wrap(owner, attribute, label):
        real = getattr(owner, attribute)

        def spy(*args, **kwargs):
            handed[label] = kwargs["stars"]
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, attribute, spy)

    wrap(hub_module, "grade_frame", "grade")
    wrap(hub_module, "cloud_score", "cloud")
    wrap(defocus, "measure_defocus", "defocus")
    wrap(imaging, "analyze_bahtinov", "bahtinov")
    return handed


def _marks(stars) -> list:
    return [(s.x, s.y, s.flux, s.hfr) for s in stars]


@pytest.mark.parametrize("name,loader,bahtinov", UNOBSTRUCTED)
def test_a_frame_of_one_population_publishes_what_the_analyses_say_of_the_whole_frame_list(
        monkeypatch, name, loader, bahtinov):
    """No obstruction, so the preview measures the whole-frame star list, as it
    always did. The reference is computed here, in this process, by handing
    that list to the same functions: nothing is recorded, so nothing depends on
    one machine's numerics (a recording of ``donutfield_L60``, whose blended
    blob the detector splits differently on Linux, failed CI that way). The
    seam is asserted as well as the figures, so the test does not lean on the
    figures happening to differ."""
    from astrodeck.imaging import analyze_bahtinov
    from astrodeck.imaging.defocus import measure_defocus
    frame = loader(name)
    whole = detect_stars(frame)
    assert find_obstruction(frame, whole) is None, "the premise: one population"
    handed = _spy_on_the_analyses(monkeypatch)

    info = publish(frame, bahtinov=bahtinov)

    # THE SEAM: every analysis was handed the whole-frame list.
    wanted = {"grade", "cloud", "defocus"} | ({"bahtinov"} if bahtinov else set())
    assert set(handed) == wanted, f"{name}: analyses called: {sorted(handed)}"
    for label, given in handed.items():
        assert _marks(given) == _marks(whole), (
            f"{name}: {label} was handed {len(given)} stars, the whole-frame "
            f"list holds {len(whole)}")

    # THE FIGURES: what the same functions return, applied the way the hub
    # applies them (it rounds nothing but `hfr`, which it rounds to two places).
    grade = grade_frame(frame, full_well=65535, stars=whole)
    assert info["hfr"] == round(float(grade["hfr"]), 2), name
    assert info["stars"] == int(grade["stars"]), name
    for key in ("star_list", "star_flux_median", "ecc", "tilt"):
        assert info.get(key) == grade.get(key), f"{name}: {key}"
    assert info["cloud"] == cloud_score(frame, stars=whole).to_dict(), name
    if bahtinov:
        assert info["bahtinov"] == analyze_bahtinov(
            frame, None, stars=whole, tol_px=1.5, invert=False).to_dict(), name

    # THE KEYS: the literal, and each optional key tied to its analysis.
    assert sorted(set(info) - OPTIONAL_KEYS) == BASE_KEYS, name
    blob = measure_defocus(frame, stars=whole)
    assert ("defocus_r80" in info) == (blob is not None), name
    assert ("defocus_snr" in info) == (blob is not None), name
    assert ("tilt" in info) == ("tilt" in grade), name
    assert ("bahtinov" in info) == bahtinov, name


# ----------------------------------- one obstruction search per frame (round 2)

def _score_fields(frame):
    stars = detect_stars(frame)
    searched = find_obstruction(frame, stars)
    return (cloud_score(frame, stars=stars),
            cloud_score(frame, stars=stars, obstruction=searched))


def _every_frame_cloud_score_can_see():
    for name in SWEEP_NAMES + NGC_NAMES + ["star_field", "blank_overcast"]:
        yield name, real_frame(name)
    for name, edge, drop in TREE_CASES:
        yield f"{name} behind a foreground {edge} {drop}", behind_tree(
            _fits(name), edge, drop)
    for edge_row in (130, 360, 500, 700):
        yield f"synthetic tree {edge_row}", synth.obstructed_frame(
            seed=5, stars=8, edge_row=edge_row, wobble=0)


def test_handing_the_obstruction_over_changes_no_field_of_the_cloud_score():
    """``cloud_score(data, stars=s)`` searches for the obstruction itself;
    handed what ``find_obstruction`` returned it must answer field for field
    the same, obstructed frames and frames of one population alike."""
    for name, frame in _every_frame_cloud_score_can_see():
        alone, handed = _score_fields(frame)
        assert alone == handed, f"{name}: {alone} != {handed}"


def test_searched_and_found_nothing_is_not_searched_again(monkeypatch):
    frame = real_frame("clean_R60")
    stars = detect_stars(frame)
    calls = []
    real = stars_module.region_stats
    monkeypatch.setattr(stars_module, "region_stats",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    cloud_score(frame, stars=stars, obstruction=None)
    assert calls == [], "None means 'searched, none found'"
    cloud_score(frame, stars=stars)
    assert calls == [1], "the default must still search"


@pytest.mark.parametrize("frame_of", [
    pytest.param(lambda: faint_sky_and_tree(HALF_EDGE_ROW)[0], id="obstructed"),
    pytest.param(lambda: real_frame("clean_R60"), id="one-population"),
])
def test_the_preview_runs_the_block_statistics_once_per_frame(
        monkeypatch, frame_of):
    """The preview searches for the obstruction for its own readouts and hands
    the answer to the cloud score; every sub pays for the block pass once."""
    calls = []
    real = stars_module.region_stats
    monkeypatch.setattr(stars_module, "region_stats",
                        lambda *a, **k: calls.append(1) or real(*a, **k))
    publish(frame_of())
    assert len(calls) == 1, f"the block statistics ran {len(calls)} times"


def test_the_defocus_readout_judges_the_stars_the_count_does(monkeypatch):
    import astrodeck.imaging.defocus as defocus
    seen = []
    real = defocus.measure_defocus

    def spy(sub, *, stars=None):
        seen.append(stars)
        return real(sub, stars=stars)

    monkeypatch.setattr(defocus, "measure_defocus", spy)
    frame, _alone, where = faint_sky_and_tree(HALF_EDGE_ROW)
    publish(frame)
    assert _is_the_planted_count(len(seen[-1]), len(where)), (
        f"the defocus screen was handed {len(seen[-1])} of {len(where)} stars")
    assert max(s.y for s in seen[-1]) < HALF_EDGE_ROW
    clean = real_frame("clean_R60")
    publish(clean)
    assert len(seen[-1]) == len(detect_stars(clean)), (
        "a frame of one population must hand over the whole-frame list")


# ----------------------------------------------------------- known limits

def test_known_limit_a_tree_on_a_sky_within_a_pixel_sigma_of_the_dark_floor_is_not_found():
    """A KNOWN LIMIT, not a bug (#1287; the constant's comment says why). The
    real 300 s Ha sub (sky median 253, pixel sigma 8.9) with an opaque
    foreground that takes the sky to a dark floor 5 ADU under it: 0.56 pixel
    sigmas of drop. A narrowband sub on this rig can sit that close to its
    pedestal, and then a tree cannot be told from noise by level."""
    frame = behind_tree(_fits("tail_Ha300"), 0.65, 5)
    sigma = float(np.median(region_stats(frame).noise))
    assert 5 / sigma < stars_module.OBSTRUCTION_MIN_DROP_SIGMA
    assert find_obstruction(frame, detect_stars(frame)) is None


def test_known_limit_a_lit_side_with_under_three_stars_loses_its_verdict():
    """A KNOWN LIMIT: the same Ha sub with a foreground 13 ADU under the sky
    (1.46 pixel sigmas, over the floor) below 35 % of its height. The geometry
    reads an obstruction; the sparse lit side holds no star at all (the real
    field has eight in the whole frame), fewer than
    ``OBSTRUCTION_MIN_LIT_STARS``, so there is none."""
    frame = behind_tree(_fits("tail_Ha300"), 0.35, 13)
    assert stars_module.dark_blocks(region_stats(frame)) is not None
    assert find_obstruction(frame, detect_stars(frame)) is None


def test_an_obstructed_cloud_score_counts_the_lit_stars_the_obstruction_found():
    """The lit stars the obstruction carries are what the score counts (the
    whole-frame list finds 67 of the 80 stars planted above this edge)."""
    frame, _alone, where = faint_sky_and_tree(HALF_EDGE_ROW)
    stars = detect_stars(frame)
    found = find_obstruction(frame, stars)
    assert _is_the_planted_count(len(found.lit_stars), len(where))
    assert _is_the_planted_count(
        cloud_score(frame, stars=stars).bright_stars, len(where))
    assert _is_the_planted_count(
        cloud_score(frame, stars=stars, obstruction=found).bright_stars,
        len(where))
