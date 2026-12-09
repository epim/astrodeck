# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""#21: the idle guide-cam preview served ONE frame and then froze.

``NativeGuider.guide_frame``'s on-demand branch was gated on ``_last_frame is
None`` — and nothing ever empties that cache. ``stop_guiding`` deliberately
keeps the last frame, and the only other writer is the guide loop, so the first
exposure the guider ever took became the permanent answer: the "Guide cam" panel
on Capture/Polar re-requests every 2.5 s (GuideFramePreview.tsx) and got that one
frame re-encoded all night, off a camera that was connected, idle and free.

An emptiness test cannot express "the picture is old". Age can, so the cache
carries a timestamp and the idle branch fires on it.

Nothing here needs the native wheel, the hub or the route: these drive
``guide_frame`` against a fake camera.
"""
from __future__ import annotations

import asyncio
import contextlib
import time

import numpy as np

import astrodeck.guide.native as nativemod
from astrodeck.devices.base import Camera, CameraFrame
from astrodeck.guide.native import NativeGuider

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _star_frame(x: int = 32) -> np.ndarray:
    a = np.full((64, 64), 300, dtype="uint16")
    a[32, x] = 40000
    return a


class _FakeGuideCam(Camera):
    """The smallest camera that can hand back a guide frame, plus the two knobs
    the overlap tests need: a count taken the moment ``expose`` is ENTERED (a
    second start is the event we must never produce, and counting on return
    would miss it) and a gate, because a 1 s exposure plus USB readout plus a
    PNG encode can outlast the panel's poll and instant fakes hide that."""

    def __init__(self, name: str = "ZWO ASI guide"):
        super().__init__(name)
        self.connected = True
        self.started = 0
        self.gate: asyncio.Event | None = None
        self.fail: str | None = None
        self.star_x = 32
        #: when set, expose() hands back a frame of this (rows, cols) instead of
        #: the 64 x 64 default, with one bright pixel at ``star_yx``.
        self.shape: tuple[int, int] | None = None
        self.star_yx: tuple[int, int] | None = None

    async def connect(self) -> None: self.connected = True
    async def disconnect(self) -> None: self.connected = False
    async def abort_exposure(self) -> None: pass

    async def expose(self, seconds, gain, offset, binning=1, light=True,
                     save=False, target="") -> CameraFrame:
        self.started += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError(self.fail)
        if self.shape is not None:
            data = np.full(self.shape, 300, dtype="uint16")
            data[self.star_yx or (0, 0)] = 40000
        else:
            data = _star_frame(self.star_x)
        return CameraFrame(data=data, exposure_s=seconds,
                           gain=gain, offset=offset, binning=binning,
                           bayer_pattern=None, temperature_c=None, timestamp=0.0)


def _guider(cam: _FakeGuideCam) -> NativeGuider:
    g = NativeGuider(cam, object(), config={"exposure_s": 0.01}, profile_id=None)
    g.connected = True
    return g


# --------------------------------------------------------------- the freeze

async def test_a_poll_past_the_ttl_reaches_the_sensor_again(monkeypatch):
    """THE bug. Poll, poll, poll: the second one inside the TTL is honestly the
    cache (the sensor has had no time to show anything new), the third one after
    it must be a real exposure.

    THE FIRST HALF RACED THE WALL CLOCK TOO (#271, the half #124 did not fix).
    ``_last_frame_at`` is stamped in `_expose_preview_frame`, before the first
    poll's own crop and PNG-encode work (and, in a fresh worker, the lazy
    first import of `imaging.processing`) runs — all of it inside the 50 ms
    TTL this test used to leave standing. On a loaded machine, or a `time.
    monotonic()` with Windows' 15.625 ms resolution, that work alone could
    eat the TTL before the second poll ever asked, so "inside the TTL the
    cache is the honest answer" could go RED for a reason that has nothing to
    do with the cache. The fix makes "inside the TTL" exact the way the aged
    half below already makes "past the TTL" exact: pin the stamp to
    ``time.monotonic()`` right before the second poll, under a TTL wide
    enough that nothing can elapse it before the comparison runs. The forced
    gap proves it: a real delay between the two polls (slow encode work, a
    scheduler that was busy) must not touch the verdict.

    Mutant "unpinned second poll" (the pin and the widened TTL below deleted,
    leaving the second poll to race the original 0.05 s TTL against the
    forced 0.06 s gap): RED (observed) -
        AssertionError: inside the TTL the cache is the honest answer
        assert 2 == 1
    """
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.05)
    cam = _FakeGuideCam()
    g = _guider(cam)

    first = await g.guide_frame()
    assert first and first[:8] == PNG_MAGIC
    assert cam.started == 1

    # A real gap, as slow encode work or a loaded scheduler would leave one
    # (see the docstring): the second poll must still read as inside the
    # TTL, not race it. Pin the stamp right before asking, under a TTL this
    # gap cannot approach, so the comparison is exact rather than lucky.
    await asyncio.sleep(0.06)
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 60.0)
    g._last_frame_at = time.monotonic()
    assert await g.guide_frame() == first
    assert cam.started == 1, "inside the TTL the cache is the honest answer"
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.05)

    # AGE THE CACHE, DO NOT SLEEP PAST THE TTL (issue #124).
    #
    # This was `await asyncio.sleep(0.06)` and failed roughly one run in three
    # under xdist, observed 2026-08-17, costing a full-suite red and a bisect.
    # The fix applied then widened the sleep to 0.15, three times the TTL, on
    # the theory that a loaded machine ran LATE. That theory is wrong, and the
    # wrong theory is why the sibling case below was left at 0.06 and failed
    # again on 2026-09-20.
    #
    # The mechanism, measured on this box: `time.monotonic()` has a resolution
    # of 15.625 ms on Windows, asyncio's `_clock_resolution` is the same, and
    # `BaseEventLoop._run_once` fires a timer once its deadline is within one
    # resolution of now - so `asyncio.sleep` returns up to 15.625 ms EARLY. The
    # shortest of 200 `asyncio.sleep(0.06)` calls returned in 0.046 s, inside a
    # TTL of 0.05, leaving the cache fresh and the exposure untaken. Load does
    # not make the sleep late; the clock makes it early, and any margin under
    # one resolution is a coin toss whatever the load.
    #
    # So the answer is no margin rather than a bigger one. Ageing the stamp
    # states "past the TTL" exactly, and there is no clock in it.
    g._last_frame_at -= nativemod._IDLE_PREVIEW_TTL_S + 0.01
    cam.star_x = 20                      # the field drifted, as a guide field does
    later = await g.guide_frame()
    assert cam.started == 2, "a stale cache must be re-exposed, not re-encoded"
    assert later != first, "the bytes have to follow the sensor"


async def test_a_shared_imaging_sensor_is_never_re_exposed_on_age(monkeypatch):
    """The OAG case, where the "guide camera" IS the imaging camera.

    The age gate above is right for a rig with a camera of its own to expose,
    and wrong here: this sensor belongs to the imaging train, so re-grabbing it
    every couple of seconds would interrupt a running sequence for a panel
    nobody is guiding with. Emptiness still grabs, so such a rig keeps exactly
    the one-frame-per-panel-open behaviour it had before the age gate existed.

    The hub refuses this case on its guide-CAMERA path but reaches that test
    only when no guider answered, so a native guider walks straight past it."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.05)
    cam = _FakeGuideCam()
    g = _guider(cam)
    g.shares_the_imaging_sensor = True

    first = await g.guide_frame()
    assert first and first[:8] == PNG_MAGIC
    assert cam.started == 1, "an empty cache still grabs once"

    await asyncio.sleep(0.06)
    cam.star_x = 20
    assert await g.guide_frame() == first
    assert cam.started == 1, "the imaging sensor must not be taken on age"


async def test_a_dedicated_guide_camera_is_still_re_exposed_on_age(monkeypatch):
    """The guard above must key on the SHARED sensor, not switch the fix off.
    A rig with its own guide camera keeps getting fresh pictures."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.05)
    cam = _FakeGuideCam()
    g = _guider(cam)
    assert g.shares_the_imaging_sensor is False, "dedicated is the default"

    await g.guide_frame()
    # Aged rather than slept past, for the reason written out at
    # `test_a_poll_past_the_ttl_reaches_the_sensor_again` above: this is the
    # case that failed on 2026-09-20, at the 0.06 sleep the sibling had already
    # been widened away from (issue #124).
    g._last_frame_at -= nativemod._IDLE_PREVIEW_TTL_S + 0.01
    await g.guide_frame()
    assert cam.started == 2


def test_the_ttl_sits_below_the_panel_poll():
    """GuideFramePreview.tsx re-requests every 2500 ms. A TTL at or above that
    hands every poll a "fresh" cache and freezes the panel again — with a number
    holding it shut this time instead of a boolean."""
    assert 0 < nativemod._IDLE_PREVIEW_TTL_S < 2.5


async def test_an_exposure_the_guider_took_itself_counts_as_a_fresh_cache(
        monkeypatch):
    """``_last_frame`` and ``_last_frame_at`` are ONE fact and have to be
    written together. ``_expose`` is the other writer (the calibration walk, the
    Guiding Assistant, every loop frame); leaving the clock behind there would
    make a frame taken half a second ago read as stale and put a second
    exposure on a sensor that had just delivered one."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 5.0)
    cam = _FakeGuideCam()
    g = _guider(cam)

    await g._expose()
    assert cam.started == 1
    assert await g.guide_frame()
    assert cam.started == 1, "the frame the guider just took is not stale"


async def test_the_running_guide_loop_still_owns_the_sensor(monkeypatch):
    """The age test must not reach past the ``not loop_running`` guard. While
    ``_loop_task`` is exposing, its last frame IS the truth and a second
    ``expose()`` on the same sensor would fight it."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.0)
    cam = _FakeGuideCam()
    g = _guider(cam)
    g._last_frame = _star_frame()
    g._last_frame_at = 0.0                       # as stale as a cache gets
    running = asyncio.Event()
    g._loop_task = asyncio.create_task(running.wait())
    try:
        png = await g.guide_frame()
        assert png and png[:8] == PNG_MAGIC
        assert cam.started == 0
    finally:
        running.set()
        await g._loop_task


# ------------------------------------------------- one sensor, many pollers

async def test_two_overlapping_polls_share_one_exposure(monkeypatch):
    """Now that the idle branch can fire on age it fires on nearly every poll,
    and the panel starts a new request every 2.5 s whether or not the last one
    landed. Two ``expose()`` calls racing one buffer is torn frames, which the
    panel renders as the same uninformative "unavailable". The hub's
    single-flight guards the guide-CAMERA branch and never reaches this one."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.0)
    cam = _FakeGuideCam()
    cam.gate = asyncio.Event()
    g = _guider(cam)

    first = asyncio.create_task(g.guide_frame())
    await asyncio.sleep(0.02)
    second = asyncio.create_task(g.guide_frame())
    await asyncio.sleep(0.02)
    assert cam.started == 1, "the second poll must JOIN the exposure in flight"

    cam.gate.set()
    a, b = await asyncio.gather(first, second)
    assert a and a == b
    assert cam.started == 1


async def test_a_poller_that_walks_away_does_not_abort_the_exposure(monkeypatch):
    """The request task dies when the browser drops the <img> load. That has to
    cancel the WAIT, not the exposure — killing a guide camera mid-readout to
    serve a panel nobody is watching is how it stays wedged for the run after."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.0)
    cam = _FakeGuideCam()
    cam.gate = asyncio.Event()
    g = _guider(cam)

    first = asyncio.create_task(g.guide_frame())
    await asyncio.sleep(0.02)
    first.cancel()
    second = asyncio.create_task(g.guide_frame())
    await asyncio.sleep(0.02)
    cam.gate.set()

    png = await second
    assert png and png[:8] == PNG_MAGIC
    assert cam.started == 1, "the surviving poll rode the exposure already running"
    with contextlib.suppress(asyncio.CancelledError):
        await first


# ----------------------------------------------------- the never-raises floor

async def test_a_failed_re_exposure_keeps_serving_the_frame_it_already_has(
        monkeypatch):
    """A camera that refuses one poll must not blank a panel that had a picture
    a moment ago. Old-but-real beats nothing, and the route must not start
    404-ing because a single USB read failed."""
    monkeypatch.setattr(nativemod, "_IDLE_PREVIEW_TTL_S", 0.05)
    cam = _FakeGuideCam()
    g = _guider(cam)
    first = await g.guide_frame()
    assert first

    await asyncio.sleep(0.06)
    cam.fail = "USB read failed"
    assert await g.guide_frame() == first


async def test_a_camera_that_never_answers_returns_none_rather_than_raising():
    """With nothing cached there is nothing to fall back to, and the contract is
    None (the route answers 404) — never an exception out of a coroutine whose
    docstring promises it never raises, which the route would turn into a 500."""
    cam = _FakeGuideCam()
    cam.fail = "camera not responding"
    g = _guider(cam)
    assert await g.guide_frame() is None


# ------------------------------------------------ the field, not a tile (#1461)

def _png_size(png: bytes) -> tuple[int, int]:
    """(width, height) of the PNG the panel would receive."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(png)) as im:
        return im.size


async def test_an_idle_guider_serves_the_full_field_capped_at_512_wide():
    """#1461. Connected and idle, the guider answers the panel's request for the
    guide field. It used to answer with a 96 px tile around the brightest pixel
    (clipped short near an edge), about 9 arcmin of a ~2 x 1.5 deg field.

    The star sits at row 5, column 1270 so the old crop would have been 58 wide x 53 high
    (rows 0..53, columns 1222..1280, observed 58 x 53) and cannot be mistaken for the field.
    1280 x 960 scales by 512 / 1280 to 512 x 384, the same width the hub's own
    guide-camera branch encodes at."""
    cam = _FakeGuideCam()
    cam.shape = (960, 1280)
    cam.star_yx = (5, 1270)
    g = _guider(cam)

    png = await g.guide_frame()
    assert png and png[:8] == PNG_MAGIC
    assert cam.started == 1
    assert _png_size(png) == (512, 384)


async def test_an_idle_frame_narrower_than_the_cap_keeps_its_own_size():
    """The cap only ever shrinks; a small guide camera is not upscaled."""
    cam = _FakeGuideCam()
    cam.shape = (240, 320)
    cam.star_yx = (3, 4)
    g = _guider(cam)

    png = await g.guide_frame()
    assert png and png[:8] == PNG_MAGIC
    assert _png_size(png) == (320, 240)


async def test_a_running_guide_loop_still_serves_the_star_tile():
    """The tile is the right answer WHILE the loop runs: the panel is then
    watching the guide star, and the loop's last frame is what it asks about.
    An interior star in a 1280 x 960 frame is a full 96 x 96 tile (r = 48), at
    most max(tile width, 192) wide."""
    cam = _FakeGuideCam()
    g = _guider(cam)
    frame = np.full((960, 1280), 300, dtype="uint16")
    frame[480, 640] = 40000
    g._last_frame = frame
    g._last_frame_at = time.monotonic()
    running = asyncio.Event()
    g._loop_task = asyncio.create_task(running.wait())
    try:
        png = await g.guide_frame()
        assert png and png[:8] == PNG_MAGIC
        assert _png_size(png) == (96, 96)
        assert cam.started == 0
    finally:
        running.set()
        await g._loop_task


async def test_a_frame_cached_from_a_stopped_loop_is_served_full_field():
    """The decision is the loop state at encode time. A frame the loop left in
    the cache is a field frame once the loop has stopped: the panel is asking an
    idle guider, so it gets the whole field, not the last guide star's tile."""
    cam = _FakeGuideCam()
    g = _guider(cam)
    frame = np.full((960, 1280), 300, dtype="uint16")
    frame[480, 640] = 40000
    g._last_frame = frame
    g._last_frame_at = time.monotonic()        # fresh: no new exposure
    done = asyncio.create_task(asyncio.sleep(0))
    await done
    g._loop_task = done                        # a loop that has finished

    png = await g.guide_frame()
    assert png and png[:8] == PNG_MAGIC
    assert cam.started == 0
    assert _png_size(png) == (512, 384)
