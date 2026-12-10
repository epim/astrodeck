# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 20.10 (#1367): the ASIAIR backend only takes a file it can show is its own.

Before: the frame was "the one name in the save folder that was not in the
listing taken before the exposure". That window is the whole exposure, so a file
another client wrote into the folder during it was taken as ours, downloaded,
handed on as the exposure's pixels and, for a throwaway frame, deleted from the
box. The cleanup after an interrupted save used the same rule and could delete a
stranger's file the same way.

Now ONE rule (``asiair_backend.attribute_new_file``) serves both paths. A second
listing is taken after the capture and just before ``save_current``; a name is
ours when it appeared after that listing (while the save ran), or, for a box
that files the frame earlier, when exactly one new name carries our frame type.
Anything else is refused with a stated reason, and the cleanup deletes only on
the first proof.

What these tests CANNOT show is the real box's behaviour: the fake box writes a
file when ``save_current`` runs, which is the documented flow, and its names
come from ``CONFIRMED_FORMATS.md``'s guess. That is why the lone-file escape
hatch (``trust_lone_new_file``) exists and is tested.
"""
from __future__ import annotations

import asyncio

import pytest

import astrodeck.devices.backends.asiair_backend as ab
from astrodeck.devices.base import DeviceError

from test_asiair_backend import _conn, _open, fake  # noqa: F401 (fixture import)

BOUND_S = 3.0
STRANGER = "Stranger_0001.fit"


def attribute_new_file(*args, **kw):
    return ab.attribute_new_file(*args, **kw)


async def _camera(fake, monkeypatch, **extra):
    monkeypatch.setattr(ab, "POLL_S", 0.001)
    session = await _open()
    cam = await session.get_device("camera", _conn(**extra))
    return session, cam


async def _settle(cam) -> None:
    pending = list(cam._cleanups)
    if pending:
        await asyncio.wait_for(asyncio.wait(pending), BOUND_S)


def _file_appears_on(fake, method, *names):
    """Wrap ``fake.camera.start_exposure`` or ``fake.images.save_current`` so
    that ``names`` land in the folder when it runs."""
    owner = fake.camera if method == "start_exposure" else fake.images
    real = getattr(owner, method)

    def wrapped(*args, **kw):
        out = real(*args, **kw)
        fake.files |= set(names)
        return out

    setattr(owner, method, wrapped)


# ------------------------------------------------------ the issue's repro


async def test_a_strangers_file_written_during_the_exposure_is_not_taken(
        fake, monkeypatch):
    """Reproduced on the fake box: the stranger lands during start_exposure and
    our save writes nothing. It used to be downloaded as the frame and deleted."""
    fake.new_files_on_save = []
    _file_appears_on(fake, "start_exposure", STRANGER)
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError) as info:
            await asyncio.wait_for(cam.expose(0.01, 100, 10, save=False), BOUND_S)
        assert "nothing shows it is this exposure's" in str(info.value)
        assert "images.fetch_fits" not in fake.labels
        assert fake.deleted == []
        assert STRANGER in fake.files
    finally:
        await session.close()


async def test_a_strangers_file_is_not_deleted_after_an_interrupted_save(
        fake, monkeypatch):
    """The cleanup path of the same repro: the save reply is lost, nothing of
    ours was written, the stranger's file is the only new name."""
    _file_appears_on(fake, "start_exposure", STRANGER)

    def save():
        fake._rec("images.save_current")
        raise OSError("fake save reply lost")

    fake.images.save_current = save
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10, save=False), BOUND_S)
        await _settle(cam)
        assert fake.deleted == []
        assert "images.delete" not in fake.labels
        assert STRANGER in fake.files
    finally:
        await session.close()


async def test_a_stranger_during_the_exposure_does_not_stop_our_own_frame(
        fake, monkeypatch):
    """Two new names used to be 'Refusing to guess'. The one that appeared
    while our save ran is ours; the stranger's is left alone."""
    _file_appears_on(fake, "start_exposure", STRANGER)
    session, cam = await _camera(fake, monkeypatch)
    try:
        frame = await asyncio.wait_for(
            cam.expose(0.01, 100, 10, save=False), BOUND_S)
        assert frame.data.shape == (6, 8)
        assert fake.deleted == ["Preview/Light_0001.fit"]
        assert STRANGER in fake.files
    finally:
        await session.close()


async def test_our_frame_is_found_by_when_it_appeared_whatever_it_is_called(
        fake, monkeypatch):
    """The real box's file names are not known. Our save wrote 'IMG_0001.fit',
    a name no rule could guess, while a stranger's file was already there from
    the exposure: the timing of the save alone shows which is ours."""
    fake.new_files_on_save = ["IMG_0001.fit"]
    _file_appears_on(fake, "start_exposure", STRANGER)
    session, cam = await _camera(fake, monkeypatch)
    try:
        frame = await asyncio.wait_for(
            cam.expose(0.01, 100, 10, save=True), BOUND_S)
        assert frame.saved_path == "Preview/IMG_0001.fit"
        assert fake.deleted == []
    finally:
        await session.close()


async def test_a_dark_does_not_take_a_stranger_named_for_a_light(
        fake, monkeypatch):
    fake.new_files_on_save = []
    _file_appears_on(fake, "start_exposure", "Light_0009.fit")
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError) as info:
            await asyncio.wait_for(
                cam.expose(0.01, 100, 10, light=False, save=False), BOUND_S)
        assert "frame type (dark)" in str(info.value)
        assert fake.deleted == []
    finally:
        await session.close()


# ------------------------------------------ a box that files the frame early


async def test_a_frame_filed_at_capture_end_is_taken_by_its_frame_type_name(
        fake, monkeypatch):
    """The unverified-fact world: the box writes the file before the save
    command. The name carries the frame type, so it is still ours."""
    fake.new_files_on_save = []
    _file_appears_on(fake, "start_exposure", "Light_0001.fit")
    session, cam = await _camera(fake, monkeypatch)
    try:
        frame = await asyncio.wait_for(
            cam.expose(0.01, 100, 10, save=True), BOUND_S)
        assert frame.saved_path == "Preview/Light_0001.fit"
    finally:
        await session.close()


async def test_a_frame_filed_early_is_not_deleted_on_its_name_alone(
        fake, monkeypatch):
    """Taking it by name is one thing, deleting by name is another: after a
    lost save reply a file that was already there before the save, even one
    named 'Light_...', may be a stranger's, so the cleanup leaves it."""
    _file_appears_on(fake, "start_exposure", "Light_0001.fit")

    def save():
        fake._rec("images.save_current")
        raise OSError("fake save reply lost")

    fake.images.save_current = save
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10, save=False), BOUND_S)
        await _settle(cam)
        assert fake.deleted == []
        assert "Light_0001.fit" in fake.files
    finally:
        await session.close()


async def test_trust_lone_new_file_takes_a_frame_with_an_unrecognised_name(
        fake, monkeypatch):
    fake.new_files_on_save = []
    _file_appears_on(fake, "start_exposure", "IMG_0001.fit")
    session, cam = await _camera(fake, monkeypatch, trust_lone_new_file=True)
    try:
        frame = await asyncio.wait_for(
            cam.expose(0.01, 100, 10, save=True), BOUND_S)
        assert frame.saved_path == "Preview/IMG_0001.fit"
    finally:
        await session.close()


async def test_a_box_whose_pre_save_listing_fails_falls_back_to_the_name(
        fake, monkeypatch):
    real_list = fake.images.list_filenames
    listings = {"n": 0}

    class _Refused(Exception):
        pass

    def second_listing_refused(path):
        listings["n"] += 1
        if listings["n"] == 2:               # the one before the save command
            raise _Refused("fake box refused the listing")
        return real_list(path)

    fake.images.list_filenames = second_listing_refused
    session, cam = await _camera(fake, monkeypatch)
    try:
        frame = await asyncio.wait_for(
            cam.expose(0.01, 100, 10, save=True), BOUND_S)
        assert frame.saved_path == "Preview/Light_0001.fit"
    finally:
        await session.close()


# ------------------------------------------------------------- the rule


def _verdict(before, after, pre_save, frame_type="light", **kw):
    v = attribute_new_file(set(before), set(after),
                           None if pre_save is None else set(pre_save),
                           frame_type, **kw)
    return v.kind, v.name


def test_the_name_that_appeared_while_we_saved_is_ours():
    assert _verdict({"a"}, {"a", "x", "y"}, {"a", "x"}) == ("ours", "y")


def test_nothing_new_is_none():
    assert _verdict({"a"}, {"a"}, {"a"})[0] == "none"


def test_several_that_appeared_while_we_saved_narrow_by_frame_type():
    assert _verdict(set(), {"Light_1.fit", "Other.fit"}, set()) == (
        "ours", "Light_1.fit")
    assert _verdict(set(), {"Light_1.fit", "Light_2.fit"}, set())[0] == "ambiguous"
    assert _verdict(set(), {"A.fit", "B.fit"}, set())[0] == "ambiguous"


def test_a_new_name_from_before_the_save_needs_the_frame_type():
    assert _verdict(set(), {"Stranger.fit"}, {"Stranger.fit"})[0] == "unproven"
    assert _verdict(set(), {"light_3.fit"}, {"light_3.fit"}) == (
        "ours", "light_3.fit")


def test_without_a_pre_save_listing_only_the_name_can_prove_it():
    assert _verdict(set(), {"Stranger.fit"}, None)[0] == "unproven"
    assert _verdict(set(), {"Light_1.fit"}, None) == ("ours", "Light_1.fit")


def test_trust_lone_takes_one_unnamed_file_but_not_two():
    assert _verdict(set(), {"X.fit"}, {"X.fit"}, trust_lone=True) == ("ours", "X.fit")
    assert _verdict(set(), {"X.fit", "Y.fit"}, {"X.fit", "Y.fit"},
                    trust_lone=True)[0] == "ambiguous"


def test_a_delete_needs_the_strong_proof():
    assert _verdict(set(), {"Light_1.fit"}, {"Light_1.fit"},
                    delete_grade=True)[0] == "unproven"
    assert _verdict(set(), {"Light_1.fit"}, set(),
                    delete_grade=True) == ("ours", "Light_1.fit")
