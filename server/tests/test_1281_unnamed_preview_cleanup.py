# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""WP 14.5 (#1281): a preview file written before its name was learned.

#1193 deletes a preview file on every ending once ``_find_new_file`` has named
it. The window left over: ``save_current`` is cancelled or fails AFTER the box
wrote the file and BEFORE the name is known. The backend then lists the save
directory once more and deletes the file this exposure wrote, recognised by
the rule ``_find_new_file`` uses (a name that was not in the listing taken
before the exposure, and exactly one such name). It deletes nothing it cannot
attribute: a file that was already there, a saved light (``save=True``), and
an ambiguous listing (two new names) are all left alone.

MUTANT "the late listing removed" (the ``_discard_unnamed_later`` call deleted
from ``AsiairCamera.expose``): RED, the file stays and the deleted list is
empty.
MUTANT "the attribution rule dropped" (every new name deleted): RED,
``test_two_new_files_are_ambiguous_and_nothing_is_deleted``.

The fake blocks on events, so "slow" is a state and not a duration.
"""
from __future__ import annotations

import asyncio
import threading

import pytest

import astrodeck.devices.backends.asiair_backend as ab
from astrodeck.devices.base import DeviceError

from test_asiair_backend import BusyError, _conn, _open, fake  # noqa: F401 (fixture import)

BOUND_S = 3.0
OURS = "Light_0001.fit"


def _save_writes_then_fails(fake, *extra_names: str):
    """The box writes the file, then the save RPC reports a failure."""
    def save():
        fake._rec("images.save_current")
        fake.saved += 1
        fake.files |= {OURS, *extra_names}
        raise OSError("fake save reply lost")

    fake.images.save_current = save


async def _camera(fake, monkeypatch, **extra):
    monkeypatch.setattr(ab, "POLL_S", 0.001)
    session = await _open()
    cam = await session.get_device("camera", _conn(**extra))
    return session, cam


async def _settle(cam) -> None:
    pending = list(cam._cleanups)
    if pending:
        await asyncio.wait_for(asyncio.wait(pending), BOUND_S)


async def test_a_save_that_fails_after_writing_deletes_our_preview(fake,
                                                                  monkeypatch):
    _save_writes_then_fails(fake)
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError) as info:
            await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
        assert "save frame failed" in str(info.value)
        await _settle(cam)
        assert fake.deleted == ["Preview/" + OURS]
        assert fake.files == set()
    finally:
        await session.close()


async def test_a_cancel_inside_the_save_deletes_our_preview_and_reraises(
        fake, monkeypatch):
    inside = threading.Event()
    release = threading.Event()

    def save():
        fake._rec("images.save_current")
        fake.files.add(OURS)
        inside.set()
        release.wait(10.0)

    fake.images.save_current = save
    session, cam = await _camera(fake, monkeypatch)
    task = asyncio.create_task(cam.expose(0.01, 100, 10))
    try:
        assert await asyncio.to_thread(inside.wait, BOUND_S)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, BOUND_S)
        assert task.cancelled()
        release.set()
        await _settle(cam)
        assert fake.deleted == ["Preview/" + OURS]
    finally:
        release.set()
        await session.close()


async def test_a_file_that_was_there_before_the_exposure_stays(fake, monkeypatch):
    fake.files = {"Old_0007.fit"}
    _save_writes_then_fails(fake)
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
        await _settle(cam)
        assert fake.deleted == ["Preview/" + OURS]
        assert "Old_0007.fit" in fake.files
    finally:
        await session.close()


async def test_nothing_new_on_the_box_deletes_nothing(fake, monkeypatch):
    fake.files = {"Old_0007.fit"}

    def save():
        fake._rec("images.save_current")
        raise OSError("fake save refused before writing")

    fake.images.save_current = save
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
        await _settle(cam)
        assert fake.deleted == []
        assert fake.files == {"Old_0007.fit"}
    finally:
        await session.close()


async def test_a_saved_light_stays_when_the_save_fails(fake, monkeypatch):
    _save_writes_then_fails(fake)
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(
                cam.expose(0.01, 100, 10, save=True), BOUND_S)
        await _settle(cam)
        assert fake.deleted == []
        assert OURS in fake.files
    finally:
        await session.close()


async def test_a_kept_preview_option_deletes_nothing(fake, monkeypatch):
    _save_writes_then_fails(fake)
    session, cam = await _camera(fake, monkeypatch, cleanup_previews=False)
    cam.configure({"cleanup_previews": False})
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
        await _settle(cam)
        assert fake.deleted == []
    finally:
        await session.close()


async def test_two_new_files_are_ambiguous_and_nothing_is_deleted(
        fake, monkeypatch, caplog):
    # DELIBERATE PIN CHANGE (#1367): a stranger whose name does not carry our
    # frame type is no longer ambiguous with ours (ours is then the one that
    # shows its frame type), so the stranger here is named like a light too.
    _save_writes_then_fails(fake, "Light_Other_client.fit")
    session, cam = await _camera(fake, monkeypatch)
    try:
        with caplog.at_level("WARNING", logger=ab._log.name):
            with pytest.raises(DeviceError):
                await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
            await _settle(cam)
        assert fake.deleted == []
        assert fake.files == {OURS, "Light_Other_client.fit"}
        said = [r for r in caplog.records
                if "cannot tell which" in r.getMessage()]
        assert len(said) == 1
        assert "Other_client" not in said[0].getMessage()
        assert OURS not in said[0].getMessage()
    finally:
        await session.close()


async def test_an_unreachable_box_gets_no_delete_and_one_warning(
        fake, monkeypatch, caplog):
    _save_writes_then_fails(fake)
    real_list = fake.images.list_filenames
    listings = {"n": 0}

    def list_then_fail(path):
        listings["n"] += 1
        # DELIBERATE PIN CHANGE (#1367): listing 2 is the new one taken just
        # before the save command; the box goes away after it.
        if listings["n"] > 2:
            raise OSError("fake box unreachable")
        return real_list(path)

    fake.images.list_filenames = list_then_fail
    session, cam = await _camera(fake, monkeypatch)
    try:
        with caplog.at_level("WARNING", logger=ab._log.name):
            with pytest.raises(DeviceError) as info:
                await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
            await _settle(cam)
        # The error that ended the exposure is the save's, not the cleanup's.
        assert "save frame failed" in str(info.value)
        assert fake.deleted == []
        assert "images.delete" not in fake.labels
        warned = [r for r in caplog.records if r.levelname == "WARNING"
                  and "nothing was removed" in r.getMessage()]
        assert len(warned) == 1
    finally:
        await session.close()


async def test_a_failed_delete_in_the_late_cleanup_is_logged_and_not_raised(
        fake, monkeypatch, caplog):
    _save_writes_then_fails(fake)

    def refuse(path):
        raise OSError("fake delete refused")

    fake.images.delete = refuse
    session, cam = await _camera(fake, monkeypatch)
    try:
        with caplog.at_level("WARNING", logger=ab._log.name):
            with pytest.raises(DeviceError) as info:
                await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
            await _settle(cam)
        assert "save frame failed" in str(info.value)
        warned = [r for r in caplog.records if r.levelname == "WARNING"
                  and "preview" in r.getMessage()]
        assert len(warned) == 1
    finally:
        await session.close()


# ------------------------------------------------ round 2: which ending is it
# Case 1: the save returned, the name was not learned.
# Case 2: no reply (a cancel in flight, a timeout, a dropped link).
# Case 3: the box replied with an error: it says it did not save, so a lone new
# file in the folder is somebody else's and must stay.

class _BoxSaid(Exception):
    """A reply from the box that is neither busy nor a socket failure."""


@pytest.mark.parametrize("refusal", ["busy", "error_reply"])
async def test_case3_a_refused_save_leaves_another_clients_lone_file(
        fake, monkeypatch, refusal):
    def save():
        fake._rec("images.save_current")
        fake.files.add("Other_client.fit")
        if refusal == "busy":
            raise BusyError("capture/autorun in progress", "images.save_current")
        raise _BoxSaid("fake box refused the save")

    fake.images.save_current = save
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
        await _settle(cam)
        assert fake.deleted == []
        assert "images.delete" not in fake.labels
        assert fake.files == {"Other_client.fit"}
    finally:
        await session.close()


async def test_case1_a_save_that_returned_and_a_failed_listing_is_cleaned_late(
        fake, monkeypatch):
    real_list = fake.images.list_filenames
    listings = {"n": 0}

    def list_failing_once(path):
        listings["n"] += 1
        # DELIBERATE PIN CHANGE (#1367): listing 2 is now the one before the
        # save command, so the one inside _find_new_file is the third.
        if listings["n"] == 3:
            raise OSError("fake listing lost")
        return real_list(path)

    fake.images.list_filenames = list_failing_once
    session, cam = await _camera(fake, monkeypatch)
    try:
        with pytest.raises(DeviceError):
            await asyncio.wait_for(cam.expose(0.01, 100, 10), BOUND_S)
        await _settle(cam)
        assert listings["n"] == 4
        assert fake.deleted == ["Preview/" + OURS]
    finally:
        await session.close()


async def test_case2_a_cancel_in_the_save_with_nothing_written_deletes_nothing(
        fake, monkeypatch):
    fake.files = {"Old_0007.fit"}
    inside = threading.Event()
    release = threading.Event()

    def save():
        fake._rec("images.save_current")
        inside.set()
        release.wait(10.0)

    fake.images.save_current = save
    session, cam = await _camera(fake, monkeypatch)
    task = asyncio.create_task(cam.expose(0.01, 100, 10))
    try:
        assert await asyncio.to_thread(inside.wait, BOUND_S)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, BOUND_S)
        release.set()
        await _settle(cam)
        assert fake.deleted == []
        assert fake.files == {"Old_0007.fit"}
    finally:
        release.set()
        await session.close()
