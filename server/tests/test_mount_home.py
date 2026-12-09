# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Mount Home — the reference position you START a session from.

Home is NOT Park, and the difference is the whole reason the control exists: a
mount that ends PARKED after Home looks like it worked and then refuses the next
slew. The ZWO AM5 has two wire commands: ``:hP#`` is PARK (to the model's home)
and ``:hC#`` is the mount's own go-home, which the driver sends since #1464.
"""
import asyncio

import pytest

from astrodeck.devices.base import DeviceError, Telescope
from astrodeck.devices.backends import zwo_am5


class _BareMount(Telescope):
    """A mount that implements nothing optional — the default contract."""

    async def connect(self): self.connected = True
    async def disconnect(self): self.connected = False
    async def get_position(self): return (0.0, 0.0)
    async def slew(self, ra_hours, dec_deg): pass
    async def sync(self, ra_hours, dec_deg): pass
    async def set_tracking(self, on): pass
    async def get_tracking(self): return False
    async def park(self): pass
    async def unpark(self): pass
    async def is_parked(self): return False
    async def move_axis(self, axis, rate_deg_s): pass
    async def is_slewing(self): return False


def test_a_mount_without_a_home_refuses_rather_than_no_ops():
    """Silence would be the worst answer: the user presses Home, nothing moves,
    and nothing says why."""
    m = _BareMount("Bare")
    assert m.can_find_home is False
    with pytest.raises(DeviceError, match="cannot find home"):
        asyncio.run(m.find_home())


# ------------------------------------------------------------------ ZWO AM5

class _FakeLink:
    """Records the LX200 commands in ORDER — the ordering is the contract."""

    def __init__(self, parked=False, tracking=False):
        self.sent: list[str] = []
        self._parked = parked
        self._tracking = tracking
        self._homed = False
        # SerialLink's health surface. This double answers everything, so it is
        # permanently open — but it must ANSWER the question, because the driver
        # asks it on every transport error to decide whether to reopen.
        self.is_open = True
        self.needs_reopen = False

    async def request(self, cmd: str, reply: str = "hash", timeout: float = 1.5):
        self.sent.append(cmd)
        if cmd == "Gps":
            return "2" if self._parked else "1"
        if cmd == "GU":
            # the words measured on the real mount, 2026-12-09: ``H`` is set
            # once the mount is on its home sensor
            return "nNHGM040400880" if self._homed else "nNGM000000800"
        if cmd == "GAT":
            return "1" if self._tracking else "0"
        if cmd == "GR":
            return "12:00:00"
        if cmd == "GD":
            return "+45*00:00"
        if cmd == "hC":
            self._homed = True           # the mount's own go-home, fire-and-forget
            return ""
        if cmd == "Spu":
            self._parked = False
            return "1"
        if cmd in ("Td", "Te"):
            self._tracking = (cmd == "Te")
            return "1"
        return "1"


@pytest.fixture(autouse=True)
def _fast_home(monkeypatch):
    """``find_home`` polls once a second and waits for rest; patching the
    constants keeps these cases at milliseconds."""
    monkeypatch.setattr(zwo_am5, "PARK_POLL_S", 0.001)
    monkeypatch.setattr(zwo_am5, "HOME_QUIET_S", 0.003)
    monkeypatch.setattr(zwo_am5, "HOME_NO_FLAG_QUIET_S", 0.005)


def _mount(**kw):
    t = zwo_am5.ZwoAm5Telescope(_FakeLink(**kw), name="AM5")
    t.connected = True
    return t


def test_am5_declares_it_can_home():
    assert zwo_am5.ZwoAm5Telescope.can_find_home is True


def test_am5_home_leaves_the_mount_UNPARKED():
    """THE regression. A mount that ends PARKED after Home looks like it worked
    and then refuses the next slew. Home sends the mount's own go-home
    (``:hC#``, #1464) and never the park command (``:hP#``)."""
    t = _mount(parked=False, tracking=False)
    asyncio.run(t.find_home())
    assert asyncio.run(t.is_parked()) is False, "Home must leave the mount usable"
    assert "hC" in t._link.sent
    assert "hP" not in t._link.sent, "``:hP#`` is PARK, not home"


def test_am5_home_unparks_BEFORE_homing_not_after():
    """Order matters: a PARKED AM5 refuses motion commands (``e14#``) and
    ``:hC#`` is fire-and-forget, so the unpark must come first."""
    t = _mount(parked=True, tracking=False)
    asyncio.run(t.find_home())
    sent = t._link.sent
    assert sent.index("Spu") < sent.index("hC"), f"wrong order: {sent}"


def test_am5_home_stops_tracking_before_the_home_command():
    """Inherited from the park fix, and it must not be lost by going through a
    different entry point: with tracking ON the AM5 accepts :hP# and silently
    does nothing (verified on hardware 2026-07-30). What ``:hC#`` does with
    tracking on is not measured, so it is never sent that way."""
    t = _mount(parked=False, tracking=True)
    asyncio.run(t.find_home())
    sent = t._link.sent
    assert "Td" in sent, "must stop tracking"
    assert sent.index("Td") < sent.index("hC"), (
        f"tracking must stop BEFORE the home command, got {sent}")


def test_am5_home_from_an_already_parked_mount_still_ends_usable():
    """park() short-circuits when already parked; find_home must not: it
    unparks, still sends the go-home, and ends usable, otherwise Home on a
    parked mount is a no-op that reports success."""
    t = _mount(parked=True)
    asyncio.run(t.find_home())
    assert "hC" in t._link.sent
    assert asyncio.run(t.is_parked()) is False


# --------------------------------------------------------------------- sim

def test_sim_home_parks_nothing():
    from astrodeck.devices.sim import SimRig, SimTelescope
    rig = SimRig()
    m = SimTelescope(rig)
    m.connected = True
    asyncio.run(m.find_home())
    assert rig.parked is False, "Home must not park the sim either"
    assert rig.tracking is False, "Home stops tracking"
    assert m.can_find_home is True
