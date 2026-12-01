# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""The sabotage test issue #16 asked for: pin a camera in video mode and prove
the real gate heals it.

2026-09-12: an ASI guide camera was stranded in `VIDEO_MODE_ACTIVE` (every
ASIStartExposure answered code 14) and went on reporting `connected: true`.
This builds that camera with nothing faked above the vendor SDK: a real
`NativeCamera` over the real `AsiCameraAdapter` over a fake SDK whose
start-exposure answers code 14 until the handle is closed and opened again,
installed in the `camera` and the `guide_camera` role of the real sim `Hub`.
One exposure hits the strand; the camera must then read NOT connected (the
measurement WP-47 added); the real `_reconnect_gate`, through the real
`Hub.reconnect_role`, must reopen it with `reconnect_resume` on, and the next
exposure must return a frame. With the setting off, the same camera stays
dropped: the default is unchanged.

UNVERIFIED ON HARDWARE, and said so: whether a close and open really clears
`VIDEO_MODE_ACTIVE` on a real ASI camera is a hardware fact; the fake assumes it
does, as the gate's own comments do.
"""
from __future__ import annotations

import numpy as np
import pytest

import astrodeck.config as config_mod
import astrodeck.hub as hub_module
import astrodeck.sequence.engine as engine_mod
from astrodeck.config import (AppConfig, ConfigStore, EscalationConfig, SafetyConfig,
                              Site)
from astrodeck.devices.cameras.engine import NativeCamera
from astrodeck.devices.cameras.zwo_asi import AsiCameraAdapter, AsiProperty
from astrodeck.devices.cameras.zwo_asi_sdk import (ASI_GAIN, ASI_OFFSET,
                                                   AsiSdkError)
from astrodeck.hub import Hub
from astrodeck.sequence import ExposureStep, SequenceEngine, SequencePlan, Target

pytestmark = pytest.mark.asyncio

VIDEO_MODE_ACTIVE = 14


class VideoModeSdk:
    """A fake ASI SDK that behaves as the stranded camera did. Everything but
    ASIStartExposure answers (a camera stuck in video mode is open, not
    removed); a close ends the strand, as the gate's reopen assumes."""

    def __init__(self, w=8, h=6):
        self._w, self._h = w, h
        self.stranded = False
        self._status = 0

    def count(self):
        return 1

    def get_property(self, cam_id):
        return AsiProperty(name="ZWO ASI220MM", width=self._w, height=self._h,
                           pixel_size_um=4.0, is_color=False, bayer=None,
                           bit_depth=16, bin_modes=(1, 2), max_gain=300,
                           max_offset=255, has_cooler=False, camera_id=0,
                           egain=1.0)

    def open(self, cam_id):
        pass

    def close(self, cam_id):
        self.stranded = False       # a close ends video capture (UNVERIFIED on hardware)

    def control_range(self, cam_id, ctrl):
        return {ASI_GAIN: (0, 300), ASI_OFFSET: (0, 255)}.get(ctrl, (0, 0))

    def set_control(self, cam_id, ctrl, value, auto=False):
        pass

    def get_control(self, cam_id, ctrl):
        return 200

    def set_roi(self, cam_id, w, h, bin, img_type):
        pass

    def start_exposure(self, cam_id, dark):
        if self.stranded:
            raise AsiSdkError(VIDEO_MODE_ACTIVE, "ASIStartExposure")
        self._status = 2

    def exp_status(self, cam_id):
        return self._status

    def get_data(self, cam_id, nbytes):
        return np.arange(self._w * self._h, dtype="<u2").tobytes()

    def stop_exposure(self, cam_id):
        pass


@pytest.fixture
def temp_store(tmp_path, monkeypatch):
    store = ConfigStore(path=tmp_path / "astrodeck.json")
    store.set_site(Site(name="Test", latitude=45.0, longitude=-116.0,
                        is_default=False))
    monkeypatch.setattr(config_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "config_store", store)
    monkeypatch.setattr(engine_mod, "config_store", store)
    monkeypatch.setattr(hub_module, "CAPTURE_DIR", tmp_path / "captures")
    monkeypatch.setattr(engine_mod, "RECONNECT_BACKOFF_S", 0.01)
    return store


@pytest.fixture
async def sim_hub(temp_store, monkeypatch):
    monkeypatch.setattr(Hub, "_check_solar",
                        lambda self, ra, dec, *, force=False: None)
    h = Hub()
    await h.connect_sim()
    yield h
    await h.disconnect_all()


def _engine(hub, *, resume: bool) -> SequenceEngine:
    """An engine whose plan needs every role the gate can reconnect for a
    guided light plan, with the setting as asked."""
    eng = SequenceEngine(hub)
    eng._cfg = AppConfig(
        escalation=EscalationConfig(reconnect_resume=resume, reconnect_retries=2),
        safety=SafetyConfig(enabled=False))
    eng.plan = SequencePlan(
        name="p", guide=True, dither_every=0, autofocus_every=0,
        meridian_flip=False,
        targets=[Target(name="Darks", ra_hours=0, dec_deg=0, calibration=True,
                        autofocus_first=False,
                        steps=[ExposureStep(exposure_s=0.05, count=2,
                                            frame_type="Dark")])])
    return eng


async def _native_in_role(hub, role: str) -> tuple[NativeCamera, VideoModeSdk]:
    """A real NativeCamera over the real ZWO adapter and a video-mode fake SDK,
    installed in ``role`` the way a native rig records it."""
    sdk = VideoModeSdk()
    cam = NativeCamera(AsiCameraAdapter(sdk=sdk), name="ZWO ASI220MM")
    await cam.connect()
    hub.devices[role] = cam
    hub._last_connect[role] = {"backend": "zwo_asi"}
    return cam, sdk


@pytest.mark.parametrize("role", ["guide_camera", "camera"])
async def test_a_camera_pinned_in_video_mode_is_measured_dropped_and_healed(
        sim_hub, role):
    """Strand it, let one exposure hit it, and follow it through the whole
    chain: it still CLAIMS connected before the exposure; the failed exposure
    measures the drop; the real gate with the setting on reopens it; the next
    exposure returns a frame."""
    cam, sdk = await _native_in_role(sim_hub, role)
    sdk.stranded = True
    assert cam.connected is True, "precondition: it still claims connected"

    with pytest.raises(Exception, match="VIDEO_MODE_ACTIVE"):
        await cam.expose(0.01, gain=0, offset=0)
    assert cam.connected is False, "the failed exposure must measure the drop"

    await _engine(sim_hub, resume=True)._reconnect_gate()

    assert cam.connected is True
    frame = await cam.expose(0.01, gain=0, offset=0)
    assert frame.data.shape == (6, 8)


@pytest.mark.parametrize("role", ["guide_camera", "camera"])
async def test_with_reconnect_resume_off_the_same_strand_is_not_healed(
        sim_hub, role):
    """The default (the setting is off): the gate does nothing and the camera
    that measured itself dropped stays dropped."""
    cam, sdk = await _native_in_role(sim_hub, role)
    sdk.stranded = True
    with pytest.raises(Exception, match="VIDEO_MODE_ACTIVE"):
        await cam.expose(0.01, gain=0, offset=0)
    assert cam.connected is False

    await _engine(sim_hub, resume=False)._reconnect_gate()

    assert cam.connected is False
    assert EscalationConfig().reconnect_resume is False, "the shipped default"
