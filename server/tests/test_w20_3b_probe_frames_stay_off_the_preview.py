# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Wave 20 (#1392): a probe frame is measured and never shown.

The cloud hold's probes, the sky pre-check and flat metering are exposures
taken to read ONE number or verdict. They used to run the whole preview
pipeline: a ``preview`` event (so the LIVE badge and the picture changed under
the operator), a slot in the preview ring, a sub fed to the live stacker, the
JPEG/PNG/thumbnail encodes, and the unsaved-frame buffer that "save last
frame" writes from. ``Hub.capture(probe=True)`` keeps the measurement and
skips all of that.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from _simhub import sim_hub  # noqa: F401 (fixture import)

import astrodeck.hub as hub_module


class _Bus:
    """Records the events published on the hub's bus, passes logs through."""

    def __init__(self, real):
        self._real = real
        self.events: list[str] = []

    def publish(self, event, **kw):
        self.events.append(event)
        return self._real.publish(event, **kw)

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture
def seen(monkeypatch):
    spy = _Bus(hub_module.bus)
    monkeypatch.setattr(hub_module, "bus", spy)
    return spy


async def test_a_normal_capture_publishes_and_is_promotable(sim_hub, seen):
    """The control: everything a probe must NOT do, an ordinary frame does."""
    hub = sim_hub
    before = hub.preview_seq
    info = await hub.capture(0.2, 100, 30, 1, save=False)
    assert hub.preview_seq == before + 1
    assert info["id"] == hub.preview_seq
    assert "preview" in seen.events
    assert info["id"] in hub.previews
    assert hub.promotable_summary()["available"] is True


async def test_a_probe_frame_never_reaches_the_preview(sim_hub, seen):
    hub = sim_hub
    before_seq = hub.preview_seq
    before_ring = dict(hub.previews)
    info = await hub.capture(0.2, 100, 30, 1, save=False, probe=True)
    assert "preview" not in seen.events, "a probe frame was published"
    assert hub.preview_seq == before_seq
    assert hub.previews == before_ring
    assert not hub.preview_thumbs
    assert info["probe"] is True
    assert info["id"] is None


async def test_a_probe_frame_still_returns_what_its_reader_wants(sim_hub):
    """The cloud hold reads ``cloud`` and the star count; flat metering reads
    ``stats.median``. The probe path must still produce them."""
    info = await sim_hub.capture(0.2, 100, 30, 1, save=False, probe=True)
    assert isinstance(info["stats"]["median"], (int, float))
    assert "cloud" in info
    assert "stars" in info
    assert info["data_width"] > 0 and info["data_height"] > 0
    # ... and carries none of the encodes
    assert "histogram" not in info
    assert "mime" not in info


async def test_a_probe_frame_does_not_replace_the_frame_save_last_writes(
        sim_hub):
    """The operator's test exposure stays the one "save last frame" writes
    even when a cloud hold probes the sky after it."""
    hub = sim_hub
    await hub.capture(0.2, 100, 30, 1, save=False)
    held = hub.promotable_summary()
    assert held["available"] is True
    await hub.capture(0.2, 100, 30, 1, save=False, probe=True)
    assert hub.promotable_summary() == held


async def test_a_probe_with_nothing_held_leaves_nothing_to_promote(sim_hub):
    await sim_hub.capture(0.2, 100, 30, 1, save=False, probe=True)
    assert sim_hub.promotable_summary()["available"] is False


async def test_a_probe_frame_is_not_stacked_into_live_view(sim_hub):
    hub = sim_hub
    hub.start_live_stack()
    await hub.capture(0.2, 100, 30, 1, save=False, probe=True)
    assert hub.live_stacker.mean() is None, "a probe sub entered the stack"
    await hub.capture(0.2, 100, 30, 1, save=False)
    assert hub.live_stacker.mean() is not None


async def test_a_probe_is_never_saved(sim_hub):
    with pytest.raises(ValueError):
        await sim_hub.capture(0.2, 100, 30, 1, save=True, probe=True)
