# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Device abstraction layer.

Every backend (Alpaca, simulator, future INDI) implements these interfaces.
The rest of AstroDeck only ever talks to these classes — vendor neutrality
lives here.

All methods are async; long hardware operations must be awaitable and
cancellation-safe.
"""
from __future__ import annotations

import enum
import functools
import math
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import numpy as np


class DeviceError(RuntimeError):
    """Raised when a device call fails. Message is user-presentable."""


class GuideStarNotFound(DeviceError):
    """A guider could not find or hold a guide star: its frames showed none.

    Its own type so the layers above (the sequence engine's "guide scope
    obstructed" detector, #1488) can tell "the guide camera sees no star" from
    every other way a guider fails to start (a bad calibration geometry, the
    mount refusing pulses, a timeout) WITHOUT matching on message text. The
    message stays user-presentable and unchanged from the plain ``DeviceError``
    it replaces, so every existing handler still applies."""


class GotoRefused(DeviceError):
    """A mount answered a goto with a refusal code instead of moving.

    Lives here rather than in a vendor backend so the layers above (the
    sequence engine, the recovery ladder) can tell "the mount said no" from
    "the link died" or "the coordinate was bad" WITHOUT importing a driver or
    matching on message text. On 2026-09-06 the auto-resume ladder reported a
    ZWO ``e6`` verbatim to the operator, because a bare ``DeviceError`` was all
    it had to go on and one refusal looked exactly like another.

    ``code`` is the mount's own reply, kept because it is the only thing that
    can be looked up against a firmware. Only when it has the short shape of a
    code (``quotable_sync_reply``), though: any other reply is
    ``"unrecognised"`` (#863), because a caller may print this attribute.
    ``reason`` is what the driver believes it means in words - which is what a
    caller should put in front of a person.
    """

    def __init__(self, message: str, *, code: str, reason: str):
        super().__init__(message)
        self.code = code
        self.reason = reason


class SetParkRefused(DeviceError):
    """A mount's "set park here" was refused, by the driver before a byte was
    sent or by the mount's own answer (#1495). Its own type so the route can
    tell "no, and here is why" (the operator can fix it) from a dead link, and
    so the reason is fixed words. ``code`` is the mount's reply when it was the
    mount that refused, else ``""``; ``reason`` is what to tell a person."""

    def __init__(self, message: str, *, code: str = "", reason: str = ""):
        super().__init__(message)
        self.code = code
        self.reason = reason or message


class GotoNotArrived(DeviceError):
    """A mount ACCEPTED a goto and did not get there by its own report (#860),
    or the goto command itself was lost on the link, so nobody knows whether
    the mount took it. Either way the driver halted it, and where the tube is
    must be measured, not assumed.

    A SIBLING of ``GotoRefused``, not a subclass: the resume ladder reads a
    ``GotoRefused`` as a limit to wait out or clear, and a goto that stalled or
    was stopped part way is neither. A ``DeviceError`` subclass, so every
    existing ``except DeviceError`` still catches it.

    ``reason`` is fixed words for a person (no figure, no code, no
    coordinate): it may become a log clause or a result key. ``residual_deg``
    is the angular separation between the commanded target and the position
    the mount reported last, or ``None`` when that could not be computed. A
    separation is not a site oracle; the coordinates are, so neither the
    message nor the reason carries them (#140, #166)."""

    def __init__(self, message: str, *, reason: str,
                 residual_deg: float | None = None):
        super().__init__(message)
        self.reason = reason
        self.residual_deg = residual_deg


class SyncRefused(DeviceError):
    """A mount did not take a sync: it answered with a refusal code, or it
    answered as if it had and its reported position did not move (#850).

    A SIBLING of ``GotoRefused``, not a subclass. The resume ladder reads a
    ``GotoRefused`` as a limit to wait out or clear, and a refused sync is not
    that: the mount's pointing model stays wrong by whatever the plate solve
    measured, and waiting changes nothing.

    On 2026-10-07 three centring syncs of 2.2 to 2.8 degrees "changed
    nothing" and the run imaged the wrong field for hours, because the driver
    threw the mount's reply away and never read its position back. On the
    bench the next day the AM5 answered ``e11`` at its home position and took
    nothing, and once answered ``N/A`` (its usual acceptance) without moving.

    ``code`` is the mount's own reply, verbatim, without the ``#`` (``"e11"``,
    or ``"N/A"`` when the read-back disproved it). ``reason`` is the driver's
    words for a person. ``residual_deg`` is the angular separation between the
    coordinates the sync asked for and the position the mount reported after
    it, or ``None`` when no read-back could be taken. ``solved`` is set by the
    hub, not the driver: the plate solve's own J2000 ``(ra_hours, dec_deg)``,
    so a caller can still say how far the field is from its target.

    NO COORDINATES IN THE MESSAGE OR THE REASON. The read-back at the home
    position is the pole, and its RA follows local sidereal time: either one
    in a log line is a site oracle (#140, #166). A separation is not.
    """

    def __init__(self, message: str, *, code: str, reason: str,
                 residual_deg: float | None = None):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.residual_deg = residual_deg
        self.solved: tuple[float, float] | None = None


# A mount's sync reply is quoted in surfaced text only in this shape (#850):
# one to eight ASCII letters, digits or "/" ("e11", "N/A"). A desynchronised
# link can hand back a position reply instead (":GR#" is "07:23:41"), and at
# the home position that is a site oracle (#140, #166), so anything else is
# described, never quoted. ONE copy of the rule: the driver, the hub, the
# engine and the resume ladder all ask this function.
_QUOTABLE_SYNC_REPLY = re.compile(r"[A-Za-z0-9/]{1,8}")
_DIGIT_RUN = re.compile(r"[0-9]{3}")


def quotable_sync_reply(reply: str | None) -> str | None:
    """``reply`` if it is safe to quote in a log line or a message, else
    ``None``. Safe means it fully matches ``[A-Za-z0-9/]{1,8}`` and holds no
    run of three or more digits (every code seen is ``eNN``; a bare digit run
    could be a coordinate with its separators lost). ``None``, an empty string
    and everything else return ``None``."""
    if (reply and _QUOTABLE_SYNC_REPLY.fullmatch(reply)
            and not _DIGIT_RUN.search(reply)):
        return reply
    return None


class SyncUnverified(DeviceError):
    """A sync the mount did NOT refuse, but that nobody could confirm (#850):
    the link failed before, during or just after ``:CM#``, or the position
    read-back never answered, so whether the mount took it is unknown.

    A SIBLING of ``SyncRefused``, not a subclass, because it is not a refusal:
    the mount may well have taken it. It exists so the hub does not hand such
    a sync to the generic "plate solve failed" arm, whose result sends the
    engine to its no-light hold (``_hold_for_light``) for a solve that worked.
    Every caller that stops on ``SyncRefused`` stops on this too, in its own
    words.

    Same fields as ``SyncRefused``: ``code`` is the mount's reply when one
    came back (``"N/A"``), else ``""``; ``reason`` is fixed words for a
    person; ``residual_deg`` is ``None`` (nothing was read back); ``solved``
    is set by the hub. NO COORDINATES and NO RAW LINK BYTES in the message or
    the reason: a timed-out position read can hold half a coordinate (#140,
    #166).
    """

    def __init__(self, message: str, *, code: str, reason: str,
                 residual_deg: float | None = None):
        super().__init__(message)
        self.code = code
        self.reason = reason
        self.residual_deg = residual_deg
        self.solved: tuple[float, float] | None = None


#: Within this many degrees of either pole, a sync the read-back passed does
#: NOT clear ``position_known`` (#867, ruling R3). Near the pole the
#: read-back is an angular separation and cannot see the RA axis: a sync the
#: mount ignored passes when the reported pole is within the read-back's
#: tolerance of the solved field, and 0.05 deg at polar distance p hides an
#: RA-axis error of 2 asin(sin(0.025 deg) / sin p): 0.57 deg at 5, 2.87 at
#: 1, 29 at 0.1. Beyond 5 the hidden error is under 0.6 deg, which a
#: re-centre corrects. ONE copy, for every driver: the AM5's own latch
#: (``zwo_am5.py`` imports it) and the rig-level latch
#: (``Telescope.note_verified_sync``) follow the same rule.
SYNC_POLE_BLIND_DEG = 5.0

#: The hub attribute that keeps the rig-level position doubt beyond ONE
#: telescope object (#851 integration re-review, the reconnect hole). See
#: `rig_position_known`.
RIG_DOUBT_ATTR = "_rig_position_doubt"


def _set_rig_doubt(hub, value) -> None:
    try:
        setattr(hub, RIG_DOUBT_ATTR, value)
    except Exception:  # noqa: BLE001 - a hub that takes no attribute keeps none
        pass


def rig_position_known(hub) -> bool:
    """``position_known`` of the hub's telescope, with the doubt CARRIED
    ACROSS A REPLACED TELESCOPE OBJECT.

    WHY. The doubt lives on the driver object (``Telescope._position_doubt``,
    and the AM5's own ``_position_untrusted``). An operator's profile activate
    (the W17 #759 reconnect, on the LAN and through the relay) tears the rig
    down and builds NEW device objects, so without this the doubt was gone
    after one Reconnect click and an armed session's ladder could take a
    refused sync close enough and re-centre from the position the run had
    just declared unknown. So every read through here records an unknown
    position on the hub as ``(telescope object, reason)``, and a read that
    finds a DIFFERENT telescope object marks the new one
    (``mark_position_unknown``) before answering.

    CLEARED BY THE SAME EVIDENCE, seen on the object that held it: when that
    object reads known again (Trust position, a sync proved away from the
    pole), the hub's record goes. The Trust position route also forgets it
    outright (`forget_rig_position_doubt`), because its word is about the
    tube, whichever object answers. A proved sync on a NEW object before any
    read here is re-doubted: the conservative side, one Trust position tap.

    A telescope that cannot be marked (a double without the method) answers
    False while the record stands. No telescope: True, as every consumer's
    own ``getattr(tel, "position_known", True)`` default. PROCESS MEMORY
    ONLY, kept on the hub, so a server restart drops it (the
    learned-facts-in-memory ruling) and a test's fresh hub starts clean.
    Synchronous, touches no device, never raises."""
    try:
        devices = getattr(hub, "devices", None) or {}
        tel = devices.get("telescope")
        if tel is None:
            return True
        known = bool(getattr(tel, "position_known", True))
        try:
            held = vars(hub).get(RIG_DOUBT_ATTR)
        except TypeError:       # no instance dict: nowhere to keep it
            return known
        if held is not None and held[0] is not tel:
            if known:
                mark = getattr(tel, "mark_position_unknown", None)
                if callable(mark):
                    mark(held[1])
                    known = bool(getattr(tel, "position_known", True))
                if known:
                    return False        # could not carry it: still in doubt
        if known:
            if held is not None:
                _set_rig_doubt(hub, None)
            return True
        reason = (getattr(tel, "_position_doubt", None)
                  or (held[1] if held is not None else None)
                  or "position unknown")
        _set_rig_doubt(hub, (tel, reason))
        return False
    except Exception:  # noqa: BLE001 - a guard read must never raise
        return False


def position_known_for_motion(hub, tel=None) -> bool:
    """THE ONE GATE every motion-committing path asks before it aims a goto
    or a park (#886). The home route does not ask before it sends (#1464: the
    AM5's Home is the recovery) and reads this only afterwards, to decide
    whether to write "mount homed"; the engine's ladder still asks before its
    own home. False while the driver about to be commanded
    (``tel``, when the caller already holds one; a route's ``hub.require``
    answer) says its position is unknown, or while the rig-level latch does
    (`rig_position_known`, which also carries a doubt across a replaced
    telescope object).

    WHY ONE GATE. Each guard used to be added on the path that produced the
    evidence (the resume ladder, setup, dawn park), so Home, the meridian
    flip, the hold re-point, the tracking recovery, the run-end park and the
    plain goto and park routes still aimed from the position nobody knew.
    Every one of them asks this now; the engine through
    ``SequenceEngine._position_unknown``, the routes through
    ``api.app._refuse_if_position_unknown``.

    A pad jog does NOT ask: it computes no destination, so a wrong position
    cannot aim it, and it is the only way to bring the tube home by eye.
    Synchronous, touches no device, never raises."""
    try:
        if tel is not None and not bool(getattr(tel, "position_known", True)):
            return False
    except Exception:  # noqa: BLE001 - a guard read must never raise
        return False
    return rig_position_known(hub)


def forget_rig_position_doubt(hub) -> None:
    """The operator's Trust position: drop the hub's record whichever
    telescope object it was taken on (see `rig_position_known`)."""
    _set_rig_doubt(hub, None)


def link_in_doubt(dev) -> bool:
    """True for a device that WAS connected and has since lost its link
    (``dev.link_lost``, set by the Alpaca client on a transport failure, #989).

    Such a device reads ``connected == False`` so the reconnect gate sees it,
    but it is not ABSENT: the next reply (or the hub's link probe,
    `Hub._kick_link_probes`) puts it back. A stateless HTTP device has no link
    to reopen, so one blip must not look to a consumer like a device that was
    never there. Strict ``is True``: a test double's auto-attribute is not a
    measurement. Synchronous, touches no device, never raises."""
    return getattr(dev, "link_lost", False) is True


#: How long a camera may go without ANY answer before it counts as dropped
#: (#1385, owner ruling for wave 20): ``max(60 s, 2 x the exposure in flight +
#: 30 s)``. A failed call is not an answer, so a failure inside this bound
#: only raises; the camera's ``connected`` goes false when the failures have
#: run on past it. The bound grows with the exposure because a long sub is the
#: one time a healthy box may say nothing for minutes.
LINK_SILENCE_FLOOR_S = 60.0
LINK_SILENCE_EXPOSURE_FACTOR = 2.0
LINK_SILENCE_MARGIN_S = 30.0


def link_clock() -> float:
    """The clock the silence bound is read on. One seam, so a test drives
    time without sleeping."""
    return time.monotonic()


def camera_silence_bound_s(exposure_s: float = 0.0) -> float:
    """The silence bound for a camera with ``exposure_s`` seconds in flight
    (0 when idle). See ``LINK_SILENCE_FLOOR_S``."""
    try:
        exp = max(0.0, float(exposure_s or 0.0))
    except (TypeError, ValueError):
        exp = 0.0
    return max(LINK_SILENCE_FLOOR_S,
               LINK_SILENCE_EXPOSURE_FACTOR * exp + LINK_SILENCE_MARGIN_S)


class LinkSilence:
    """Mixin: how long a device's link has gone without an answer (#1385).

    ``_heard()`` is called on every answer, a refusal included (an answered
    refusal is the device's word and proof it is there). A transport failure
    asks ``_silence_bound_passed()`` whether the silence has now lasted the
    bound for the exposure in flight (``exposure_in_flight_s``, set by the
    camera's ``expose``). A device that was never heard from starts its
    silence at its first failure, so a bound is always measured, never
    assumed. Class-level defaults, so an object built without ``__init__``
    still works."""

    _last_answer_at: float | None = None
    exposure_in_flight_s: float = 0.0

    def _heard(self) -> None:
        self._last_answer_at = link_clock()

    def _silence_bound_passed(self) -> bool:
        now = link_clock()
        if self._last_answer_at is None:
            self._last_answer_at = now
            return False
        return (now - self._last_answer_at
                >= camera_silence_bound_s(self.exposure_in_flight_s))


def is_present(dev) -> bool:
    """Connected, or in doubt (`link_in_doubt`): the device a caller should
    still TRY, and treat a failure of as a failure.

    THE QUESTION a consumer asks with this is "is something there to ask?",
    not "is it healthy?". It is the right question for the paths that must
    not mistake a blip for an absence: the mount STOP and park routes, the
    never-crush roof guard (`sequence/roof.close_observatory`), the roof close
    paths, the safety poller, and the engine's mount actions and the reads
    they ride on (the slew gate's limits, the flip, the hold re-point, the
    tracking checks and the recovery, #1018). A device that was never
    connected, was disconnected on purpose, or was told NotConnected by its
    server is NOT present, and the plain ``connected`` flag is still what
    says so."""
    return bool(getattr(dev, "connected", False)) or link_in_doubt(dev)


class PierSide(enum.Enum):
    EAST = "east"
    WEST = "west"
    UNKNOWN = "unknown"


@dataclass
class CameraFrame:
    """A downloaded exposure.

    Backends that return raw sensor data (sim, Alpaca) populate ``data`` and
    leave the ``rendered_*`` fields empty — the hub stretches/encodes for
    display. Backends that can only return a pre-rendered image (NINA, which
    serves auto-stretched PNG/JPEG plus computed statistics) populate
    ``rendered_bytes`` + ``rendered_mime`` (used verbatim for the preview) and
    carry NINA's measured ``hfr``/``stars``; ``data`` then holds a decoded
    grayscale copy used only for the histogram and stat readout.
    """

    data: np.ndarray          # 2D uint16 (mono or bayered)
    exposure_s: float
    gain: int
    offset: int
    binning: int
    bayer_pattern: str | None  # e.g. "RGGB", None for mono
    temperature_c: float | None
    timestamp: float
    rendered_bytes: bytes | None = None   # pre-encoded preview (NINA)
    rendered_mime: str = "image/png"
    hfr: float | None = None              # backend-measured HFR, if any
    stars: int | None = None              # backend-measured star count, if any
    saved_path: str | None = None         # path if the backend saved the file
    #: driver-derived saturation ADU so the clip/saturation overlay is honest.
    #: Linear backends (sim, Alpaca) populate this from MaxADU / render
    #: saturation; None leaves the clip mask disabled (never a wrong overlay).
    full_well: int | None = None
    #: whether ``data`` is raw linear sensor data (sim/Alpaca → True) vs a
    #: decoded-from-render 8-bit promotion (NINA → False). The preview gates the
    #: linear histogram + clip mask on this (live-preview spec finding #1).
    data_is_linear: bool = True
    #: e-/ADU at the capture gain, when the backend reports it (Player One
    #: get_egain / ZWO ElecPerADU / sim constant). None -> EGAIN card omitted.
    egain_e_per_adu: float | None = None
    #: Where the focuser was when this frame was exposed, when the backend can
    #: say. Only the SIMULATOR can: it renders star sharpness from the focuser
    #: position, so it knows; a real camera has never heard of the focuser.
    #:
    #: A FRAME'S MEASUREMENT BELONGS TO THE FRAME, not to wherever the focuser
    #: has since moved on to. That distinction did not exist while the sweep
    #: measured each frame before moving again, and six focus tests quietly
    #: relied on it by reading the live rig position inside a metric substitute.
    #: The sweep now exposes the next point WHILE measuring this one
    #: (`focus.pipeline`), so the live position is the NEXT point's, and a
    #: substitute that wants to know which point it is looking at has to read it
    #: off the frame. Production never touches this — the real metric reads
    #: pixels — but a test double that reads live device state is a test double
    #: that can pass while the code under test is wrong.
    focuser_position: int | None = None


class Device(ABC):
    """Common lifecycle for all devices."""

    kind: str = "device"

    #: connection identity — populated by backends that know where the device
    #: lives (Alpaca sets host/port/dev_type/dev_num/backend; the hub sets
    #: ``role`` after construction). These let Profiles replay a connection
    #: intent (host:port + which device) without live handles. Defaults keep
    #: backends that don't carry an address (sim, NINA) describe()-able.
    host: str = ""
    port: int = 0
    dev_type: str = ""
    dev_num: int = 0
    role: str = ""
    backend: str = ""
    #: real hardware? Read by providers to gate fake/sim plate-solves. Default
    #: False (safe); real device classes set True and the orchestrator stamps the
    #: authoritative value from the backend manifest at connect time.
    hardware: bool = False

    def __init__(self, name: str):
        self.name = name
        self.connected = False

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def disconnect(self) -> None: ...

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "connected": self.connected,
            "host": self.host,
            "port": self.port,
            "dev_type": self.dev_type,
            "dev_num": self.dev_num,
            "role": self.role,
            "backend": self.backend,
        }


class Camera(Device):
    kind = "camera"

    #: capability metadata populated on connect
    sensor_width: int = 0
    sensor_height: int = 0
    pixel_size_um: float = 0.0
    max_gain: int = 600
    #: Largest supported symmetric bin factor (ASCOM MaxBinX). The UI offers
    #: bins 1..max_bin instead of a hardcoded list (UX-27). Default 4 matches the
    #: prior hardcoded ceiling, so a backend that doesn't probe it is unchanged.
    max_bin: int = 4
    can_cool: bool = False
    has_dew_heater: bool = False
    #: A readable, settable hot-side fan (issue #22). Inert everywhere but the
    #: native adapters that declare it.
    has_fan_control: bool = False
    bayer_pattern: str | None = None
    #: Sensor gain in e-/ADU at the camera's current gain setting (0.0 = unknown
    #: / not reported). Populated only by native adapters that expose it via
    #: ``caps.extra["egain"]`` (photometry/SNR design §1.2); Alpaca/NINA/sim
    #: backends leave this at the inert default. Lets the client photometry
    #: profile (ui/src/store.ts PhotometryProfile) auto-prefill gain without a
    #: manual read-noise-harness entry.
    egain: float = 0.0

    @abstractmethod
    async def expose(self, seconds: float, gain: int, offset: int, binning: int = 1,
                     light: bool = True, save: bool = False,
                     target: str = "") -> CameraFrame:
        """Take one exposure and return the frame. Must be cancellable: on
        asyncio.CancelledError implementations abort the exposure in-camera.

        ``save``/``target`` are honored only by backends that save the file
        themselves (NINA writes to the imaging machine). Backends that return
        raw data ignore them; the hub saves their FITS."""

    @abstractmethod
    async def abort_exposure(self) -> None: ...

    #: capability flag (warm-ramp fix, 2026-08-04) — True only for backends that
    #: run their OWN warm-down ramp when told to switch the cooler off (today:
    #: the NINA bridge, whose ``/equipment/camera/warm`` takes a duration and
    #: ramps internally). The hub's ramp then does NOT step the setpoint itself —
    #: two ramps fighting over one setpoint is worse than either — it hands the
    #: duration down and tracks the ETA so the UI can still show progress.
    self_warms: bool = False

    async def set_cooler(self, on: bool, target_c: float | None = None) -> None:
        raise DeviceError(f"{self.name} has no cooler")

    async def get_temperature(self) -> float | None:
        return None

    async def get_ambient_temperature(self) -> float | None:
        """Ambient (heat-sink / air) temperature in °C, or None when this backend
        cannot measure it — which is the common case, hence the inert default.

        The warm-down ramp climbs the setpoint TOWARD ambient; a backend that
        actually knows the number turns "warming to 20 °C (assumed)" into
        "warming to 11 °C (measured)". Nothing depends on it: with None the ramp
        assumes a warm room and ends itself as soon as the sensor stops following
        the setpoint, which IS the real ambient (see astrodeck/cooling.py)."""
        return None

    async def set_fan_power(self, power: int) -> None:
        """Set the camera's hot-side fan (0-100%)."""
        raise DeviceError(f"{self.name} has no controllable fan")

    async def get_fan_power(self) -> int | None:
        """The fan's CURRENT level (0-100%), or None when this backend cannot
        be asked. None is unknown, never off, as for get_dew_heater."""
        return None

    async def set_dew_heater(self, power: int) -> None:
        """Set the camera's built-in dew heater (0-100%)."""
        raise DeviceError(f"{self.name} has no dew heater")

    async def get_dew_heater(self) -> int | None:
        """The heater's CURRENT level (0-100%), or None when this backend cannot
        be asked — which is most of them, hence the inert default.

        None means UNKNOWN, and the distinction is the whole reason this exists.
        The heater was write-only, so the Capture slider had nothing to draw
        itself from but its own last write, and a fresh tab's last write is 0.
        With the heater running at 60% the slider sat at 0%, and dragging it up
        to "turn it on" turned it DOWN. A backend that cannot read the register
        must return None so the client can say so; returning 0 would put the
        same lie one layer deeper, where the client can no longer see it.

        Must not raise: this is read on the 2 s status poll. Backends whose
        transport can fail (Alpaca, ASIAIR, an SDK register) swallow the failure
        and return None — a momentarily unreadable heater is unknown, not off."""
        return None


#: The one source of truth for the tracking-rate vocabulary (multi-rate mount
#: tracking, 2026-07-21). The wire/API/UI all use these lowercase names --
#: import this tuple everywhere rather than re-hardcoding the list. ASCOM's
#: "King" rate is out of scope (YAGNI).
TRACKING_RATES: tuple[str, ...] = ("sidereal", "lunar", "solar")


class Telescope(Device):
    kind = "telescope"

    #: capability flag (Batch 4b) — set True only by backends that implement
    #: ``destination_pier_side``. Drives whether the UI even offers pier-limit
    #: enforcement (C1-11); default False keeps non-GEM / unsupported mounts
    #: unaffected and the destination helper inert (returns UNKNOWN).
    reports_destination_pier_side: bool = False

    #: capability flag — set True only by backends that have confirmed the
    #: mount accepts ``PulseGuide`` (ASCOM ``CanPulseGuide``, or the sim's
    #: always-on nudge). Gates whether the native guider will even start:
    #: spec §4 says a pulse-guide-incapable mount must refuse to start with
    #: an actionable error rather than silently issuing pulses that go nowhere.
    can_pulse_guide: bool = False

    #: Longest single pulse (ms) this mount will actually perform, or None when
    #: it has no cap — a guider reads it so it never asks for a move the driver
    #: silently truncates (see the AM5's ``_PULSE_MAX_MS``).
    max_pulse_ms: int | None = None

    #: capability flag (multi-rate mount tracking, 2026-07-21) -- set True only
    #: by backends that have confirmed the mount accepts a lunar/solar drive
    #: rate (AM5N, Alpaca, sim). Gates whether the UI even offers the rate
    #: selector; default False keeps unsupported mounts (incl. NINA) unaffected
    #: and the rate control hidden.
    can_set_tracking_rate: bool = False

    #: capability flag (Home control, 2026-07-30) — set True only by backends
    #: that implement ``find_home``. Gates whether the UI offers the control at
    #: all, so a mount without a home sensor never shows a button that cannot
    #: work (house rule: no dead controls).
    can_find_home: bool = False

    #: capability flag (#1495) -- set True only by backends whose mount can
    #: store its CURRENT pose as the park position (``set_park_here``): the ZWO
    #: AM5 on firmware 1.8.8+ (the mount keeps it in its own flash) and an
    #: Alpaca mount that says ``CanSetPark``. Gates whether either UI offers
    #: "Set park here" at all, so a mount that cannot never shows a dead button.
    can_set_park: bool = False

    #: capability flag (GN-09, 2026-09-06) -- set True only by backends whose
    #: unguided tracking cannot hold a sub of ordinary length: a mount with a
    #: harmonic drive and large periodic error. Read by the flow doctor, which
    #: has no other way to know that a 60 s unguided sub on THIS mount is not
    #: the safe default a shorter focal length would suggest. Default False
    #: keeps every other mount's doctor output unchanged.
    needs_guiding: bool = False

    #: Fastest MANUAL (move_axis) rate this mount will actually deliver, deg/s,
    #: or None when the backend cannot say. Read by the server clamp on
    #: /api/mount/move and published on the status bus, so the touch pad's
    #: ceiling is the DRIVER's number rather than a constant the client and the
    #: server each keep their own copy of.
    #:
    #: None means UNKNOWN, and the server falls back to TOUCH_MAX_RATE_DEG_S -
    #: the conservative 0.6 deg/s that was the universal ceiling before this
    #: field existed. It does NOT mean "no limit": a backend that cannot report
    #: its rates must not be handed a faster pad than one that can. Same rule
    #: Focuser.is_moving keeps - a backend that cannot answer does not get to
    #: claim the more permissive answer.
    max_rate_deg_s: float | None = None

    #: capability flag (#851 integration review, finding 9) -- set True only
    #: by backends whose mount can LOSE ITS COORDINATE FRAME with nothing on
    #: the wire to say so: the ZWO AM5, which after a power cycle reports its
    #: home position wherever the tube is, and whose park is a goto to its
    #: MODEL's home. On such a mount a sync it will not take in place means
    #: the frame itself is in doubt, so the engine ends the run without
    #: moving it (``PositionUnknownStop``). On every other mount the same
    #: refusal stops the TARGET and the run goes on, with the normal park.
    frame_can_reset: bool = False

    #: Does this driver have a reason to TRUST the coordinates it reports (#144)?
    #: False means it has a reason to think its coordinate frame is wrong - the
    #: AM5 after a power cycle reports its home position, pointing at the pole,
    #: wherever the tube physically is, and every number computed from "where
    #: the mount points" (a nudge destination, the solar-cone check on a manual
    #: jog) is then a precise answer about nothing.
    #:
    #: A property in the driver, not a constant, because it is cleared by
    #: evidence: a plate-solved ``sync`` re-establishes the frame where the
    #: driver can verify it took (the AM5 keeps the latch through a sync
    #: within its ``SYNC_POLE_BLIND_DEG`` of a pole, #867), and
    #: :meth:`trust_position` is the operator's word that the tube is where the
    #: mount says. A goto does NOT clear it - it lands wherever the wrong model
    #: sends it and the mount then reads back its own opinion of the arrival.
    #:
    #: Default True keeps every backend and every test double identical to what
    #: they were before the flag existed: consumers read it with
    #: ``getattr(tel, "position_known", True)``, so absent means known. A driver
    #: that cannot tell a reset from a mount that simply is where it says does
    #: not get to claim the less permissive answer, which is the same rule
    #: ``max_rate_deg_s`` keeps in the other direction.
    #:
    #: THE RIG-LEVEL LATCH (#851 integration review, findings 0 and 5, #874).
    #: The sequence engine ends a run with ``PositionUnknownStop`` on evidence
    #: the driver itself may not have seen (a sync the mount would not take in
    #: place, a reset-sized jump whose field will not solve), and marks it
    #: here (:meth:`mark_position_unknown`). Every consumer that already reads
    #: ``position_known`` then sees it: the resume ladder (so ANOTHER armed
    #: session cannot slew from it either), the nudge gate, the home route,
    #: dawn park, and both UIs' Trust position button. Cleared by the same
    #: evidence as a driver's own latch: :meth:`trust_position`, or a sync
    #: whose read-back passed more than ``SYNC_POLE_BLIND_DEG`` from either
    #: pole (:meth:`note_verified_sync`). PROCESS MEMORY ONLY, never on disk:
    #: a persisted doubt would hold a later night on a stale verdict.
    _position_doubt: str | None = None

    @property
    def position_known(self) -> bool:
        """False while the rig-level latch is set (see above). A driver with
        evidence of its own (the AM5) overrides this and honours the latch
        too."""
        return self._position_doubt is None

    @position_known.setter
    def position_known(self, value: bool) -> None:
        # Test doubles and older code assign the attribute. False is a doubt
        # with no named cause, True clears it, as Trust position does.
        self._position_doubt = None if value else (
            self._position_doubt or "position_known set False")

    def mark_position_unknown(self, reason: str) -> None:
        """Latch :attr:`position_known` False with ``reason`` (fixed words,
        never a coordinate). Synchronous and touches no device: the caller
        is ending a run and must not wait on a link that may be the cause.
        Idempotent; the first reason is kept."""
        if self._position_doubt is None:
            self._position_doubt = reason or "position unknown"

    def note_verified_sync(self, dec_deg: float) -> None:
        """A sync to ``dec_deg`` whose read-back PROVED it was taken: the
        rig-level latch clears, unless the sync was within
        ``SYNC_POLE_BLIND_DEG`` of either pole, where a read-back cannot see
        the RA axis (#867, ruling R3). Called by the AM5's ``sync`` and by
        ``sync_verify.verify_sync`` for the Alpaca, NINA and ASIAIR drivers.
        Never sets the latch."""
        try:
            far = abs(float(dec_deg)) <= 90.0 - SYNC_POLE_BLIND_DEG
        except (TypeError, ValueError):
            return
        if far:
            self._position_doubt = None

    async def trust_position(self) -> None:
        """The operator says the tube is physically where this mount reports
        it, which clears :attr:`position_known` without a sync. The one honest
        use is "I drove it to its home position by eye, and the mount's home
        read is therefore true".

        Default: clear the rig-level latch (see ``_position_doubt``); a
        driver with no other reason to doubt its frame has nothing more to
        clear, so this does not raise - the route that reaches it is offered
        to every mount. A driver that overrides it clears the latch too."""
        self._position_doubt = None

    async def find_home(self) -> None:
        """Send the mount to its mechanical home and leave it USABLE there.

        Home is not Park. Home is the known reference position you start a
        session from — counterweight down, pointing at the pole — and the mount
        must come back ready to slew. Park is "stop and stay stopped". Some
        mounts reach both with the same wire command (the ZWO AM5's ``:hP#``
        homes AND parks), so a backend whose home implies a park is expected to
        unpark afterwards; ending parked would make the button a trap that looks
        like it worked.

        A MOUNT THAT HOMES TO ITS OWN MODEL (#857) neither resets nor corrects
        it: a model that is off homes off by about the same amount, and only a
        sync from a solved frame away from the pole corrects it. The ZWO AM5's
        park (``:hP#``) is such a goto; its go-home (``:hC#``) uses a home
        sensor (#1464), and a driver whose home is sensed says so by clearing
        the unknown-position latch itself.

        Default: refuse. A mount that cannot home says so rather than silently
        doing nothing."""
        raise DeviceError(f"{self.name} cannot find home")

    async def set_park_here(self) -> dict:
        """Store the mount's CURRENT pose as its park position (#1495), so
        every later park (manual, dawn, safety) goes there. NEVER commands
        motion. Returns a dict with at least ``status`` and ``message``;
        raises ``SetParkRefused`` with the reason when it will not.

        Default: refuse. A mount that cannot store a park pose says so
        rather than silently doing nothing."""
        raise SetParkRefused(
            f"{self.name} cannot store a park position",
            reason="this mount cannot store a park position")

    async def park_info(self) -> dict:
        """What the mount says about its stored park, READ ONLY and moving
        nothing (#1495). Default: refuse, as ``set_park_here`` does."""
        raise DeviceError(f"{self.name} has no stored park position to read")

    @abstractmethod
    async def get_position(self) -> tuple[float, float]:
        """Return (ra_hours, dec_degrees), JNow."""

    @abstractmethod
    async def slew(self, ra_hours: float, dec_deg: float) -> None:
        """Slew and wait until the mount settles."""

    @abstractmethod
    async def sync(self, ra_hours: float, dec_deg: float) -> None: ...

    @abstractmethod
    async def set_tracking(self, on: bool) -> None: ...

    @abstractmethod
    async def get_tracking(self) -> bool: ...

    @abstractmethod
    async def park(self) -> None: ...

    @abstractmethod
    async def unpark(self) -> None: ...

    @abstractmethod
    async def is_parked(self) -> bool: ...

    @abstractmethod
    async def move_axis(self, axis: str, rate_deg_s: float) -> None:
        """Manual motion. axis: 'ra'|'dec'; rate 0 stops."""

    @abstractmethod
    async def is_slewing(self) -> bool: ...

    #: capability flag (TPPA clean arc, 2026-09-09) — set True only by backends
    #: that can turn ONE mechanical axis, by a stated angle, WITHOUT touching
    #: the other axis and WITHOUT consulting a pointing model. Gates
    #: ``rotate_axis`` below; default False leaves every mount on the goto path
    #: it has always used.
    #:
    #: The distinction is not academic, it is the difference between a
    #: three-point polar alignment that measures something and one that does
    #: not. See ``rotate_axis``.
    can_rotate_axis: bool = False

    async def rotate_axis(self, axis: str, degrees: float) -> float:
        """Turn ``axis`` by ``degrees`` about the mount's OWN mechanics, leaving
        the other axis exactly where it is. Returns the rotation actually
        commanded, in degrees.

        WHY THIS IS NOT ``slew`` (2026-09-09, three ruined runs on the sky). A
        goto is a request in SKY coordinates: the mount inverts its own model of
        itself to decide where to put both axes, and it lands with whatever that
        model gets wrong — measured on the rig's AM5N that night at 10.2' and
        4.9' on two consecutive centring attempts. Three-point polar alignment
        needs the three measured points to be related by a PURE ROTATION OF THE
        RA AXIS, and they are: a rigid body turned about a fixed axis traces an
        exact cone whatever else is wrong with it — cone error, a non-orthogonal
        declination axis, a mount that thinks it is somewhere else entirely.
        None of that bends the arc. Only moving the OTHER axis does, and a goto
        moves both. Two independent ~10' declination landings are exactly the
        15.8-16.5' bend those three runs showed, and the exact-through-three-
        points fit turned it into 359', 493' and 504' of "polar error" on a
        mount about 33' out.

        So this is the primitive that keeps the declination axis still.

        CONTRACT:

        * ``axis`` is ``"ra"`` or ``"dec"``, as in :meth:`move_axis`.
        * The rotation is IN ADDITION to whatever the mount is already doing —
          on a tracking mount, in addition to tracking (this is ASCOM
          ``MoveAxis`` semantics, and every implementation here follows it).
          That is deliberate and it is what makes the returned number usable:
          see the sidereal reasoning in ``polar/native.py``'s
          :func:`_turn_the_guard_should_expect`.
        * The RETURN VALUE is what was actually commanded, which may not be
          ``degrees``. A timed implementation multiplies rate by the elapsed
          time it measured, and a blocked event loop makes that longer than
          intended; reporting the honest number lets the caller grade the arc
          against what really happened instead of against an intention. It is
          never the mount's own opinion of how far it moved — that is the
          weakest witness on the rig (docs/hardware/zwo-am5-lx200-protocol.md
          records this mount's reported coordinates walking 12.9 arcmin per
          minute while the tube held its field).
        * Positive ``degrees`` on ``"ra"`` means the same direction
          ``move_axis("ra", +rate)`` moves: increasing right ascension.

        Default: refuse. A mount that cannot promise the other axis stays put
        says so, and the caller falls back to a goto and says why."""
        raise DeviceError(
            f"{self.name} cannot rotate one axis on its own")

    async def pulse_guide(self, direction: str, ms: int) -> None:
        raise DeviceError(f"{self.name} cannot pulse guide")

    #: True only on a driver that implements ``probe_ra_drift`` (#1071).
    can_probe_ra_drift: bool = False

    async def probe_ra_drift(self, seconds: float) -> dict | None:
        """Measure whether the RA drive is really tracking, from the mount's
        own reported RA over ``seconds`` with NO motion command in the window
        (#1071). Default None: this mount cannot say.

        A DIFFERENCE, NEVER A POSITION. The answer is a rate (the RA change
        over an interval) plus flags; the absolute RA the mount reports stays
        inside the driver, because at home or park it is the local sidereal
        time, a longitude oracle (#140). A tracking mount reads about 0. A
        stopped drive reads about 1 sidereal only on a mount whose model
        follows its drive (#851: the AM5's may not).

        IT READS THE MOUNT'S MODEL, NOT THE SKY. A mount's reported
        coordinates are its own bookkeeping of where it points. A rate near 1
        sidereal is strong evidence the firmware has stopped driving RA; a rate
        near 0 does not prove the axis is turning, so compare it with the camera
        drift in the guide flight recorder (disagreement points to the
        mechanics, agreement to the firmware).

        Keys: ``ra_drift_arcsec_s`` (fitted slope of sampled reads),
        ``ra_drift_endpoint_arcsec_s`` (two-read value, for comparison),
        ``sidereal_fraction``, ``samples``, ``tracking_flag_before``,
        ``tracking_flag_after``, ``seconds`` (measured), ``pier_side``,
        ``resolution_arcsec_s``, ``dec_drift_arcsec_s``,
        ``dec_resolution_arcsec_s``, ``disturbed``, ``disturbed_by`` (names of
        the commands or the slew that moved the model in the window),
        ``cut_short``."""
        return None

    #: True only on a driver that implements ``measure_model_step`` (#1071).
    #: The base method does NOT run ``action``, so a caller checks this first
    #: and runs the action itself on a driver that cannot measure.
    can_measure_model_step: bool = False

    async def measure_model_step(self, action) -> dict | None:
        """Run ``action`` (a zero-argument coroutine function) and report how
        far the mount's reported position moved across it, or None when the
        driver cannot say (#1071). The pulse probe wraps each stage in this to
        learn whether the model moved by what was commanded.

        Differences only: ``ra_step_arcsec`` and ``dec_step_arcsec`` (signed as
        the mount reports, RA the short way round 24 h), ``seconds``,
        ``ra_quantum_arcsec``, ``dec_quantum_arcsec``, ``disturbed`` and
        ``disturbed_by``. The absolute readings never leave the driver (#140).
        An exception from ``action`` propagates. The default returns None
        WITHOUT running ``action``; see ``can_measure_model_step``."""
        return None

    async def model_mark(self) -> int | None:
        """Read the mount's reported position and keep it INSIDE the driver
        under a new integer id, returned (#1071). ``model_step_since`` later
        reports how far the model moved since. The split form of
        ``measure_model_step`` for a caller whose window is a loop it cannot
        wrap in one coroutine (the guider's calibration walk, one leg of many
        pulses). A driver keeps at most 16 marks, dropping the oldest. The
        stored readings never leave the driver (#140). The default returns
        None: this driver cannot say (see ``can_measure_model_step``)."""
        return None

    async def model_step_since(self, mark: int) -> dict | None:
        """The same differences ``measure_model_step`` returns, from the
        reading kept under ``mark`` to a fresh one, or None for a mark the
        driver does not hold (never given, or dropped) or a driver that
        cannot say (#1071). Does not consume the mark. The default returns
        None."""
        return None

    async def set_tracking_rate(self, rate: str) -> None:
        """Set the drive rate (sidereal/lunar/solar) -- NOT an ephemeris
        follow; the mount just spins its motors at a different constant rate.
        Default raises (mirrors ``pulse_guide``); backends that opt in via
        ``can_set_tracking_rate`` override this and validate ``rate`` against
        ``TRACKING_RATES``."""
        raise DeviceError(f"{self.name} cannot set tracking rate")

    async def get_tracking_rate(self) -> str:
        """The currently-set drive rate name. Default ``"sidereal"`` -- every
        mount starts there and backends that don't support switching never
        leave it."""
        return "sidereal"

    async def guide_rates(self) -> tuple[float, float] | None:
        """(ra_deg_per_s, dec_deg_per_s) at 1x guide speed, or None when the
        mount doesn't report them. Calibration uses actual rates when present,
        else falls back to advisories (dossier §17)."""
        return None

    async def pier_side(self) -> PierSide:
        return PierSide.UNKNOWN

    async def destination_pier_side(self, ra_hours: float, dec_deg: float) -> PierSide:
        """Which side of the pier the mount *would* land on after slewing to
        (ra_hours, dec_deg) — the pre-slew pier-collision guard (Batch 4b).

        Default returns UNKNOWN so mounts that don't report ``DestinationSideOfPier``
        (and the capability flag stays False) are never gated. Backends override
        this and set ``reports_destination_pier_side = True`` after a successful probe."""
        return PierSide.UNKNOWN

    async def time_to_meridian_flip(self) -> float | None:
        """Hours until a meridian flip is due (<=0 means flip now), or None if
        the mount doesn't report it / isn't a German equatorial."""
        return None

    async def stop(self) -> None:
        """Emergency stop of any motion."""
        await self.move_axis("ra", 0)
        await self.move_axis("dec", 0)


class Focuser(Device):
    kind = "focuser"

    max_position: int = 100_000
    step_size_um: float | None = None
    #: backends that expose a native autofocus routine set this True and
    #: implement ``async def native_autofocus(self) -> dict``; run_autofocus
    #: then delegates instead of running its own V-curve sweep.
    supports_native_autofocus: bool = False

    @abstractmethod
    async def get_position(self) -> int: ...

    @abstractmethod
    async def move_to(self, position: int) -> None:
        """Absolute move; waits for completion."""

    @abstractmethod
    async def halt(self) -> None: ...

    async def get_temperature(self) -> float | None:
        return None

    #: Can this focuser be told "you are at position N" without moving?
    #: The re-anchoring primitive for open-loop steppers whose count has been
    #: lost; see set_position_reference.
    can_set_position_reference: bool = False

    async def set_position_reference(self, position: int) -> None:
        """DECLARE the current position to be ``position``. Moves nothing.

        A stepper focuser's position is a count with no physical meaning until
        something anchors it. When that count is lost (the EAF resets to 0 when
        it loses power), the only safe repair is for a human to put the drawtube
        somewhere known and say so — driving into a mechanical stop to find one
        is not safe on hardware with no limit switches.
        """
        raise DeviceError(
            f"{self.name}: this focuser cannot have its position reference set")

    async def is_moving(self) -> bool:
        """Is the drawtube actually in motion right now?

        Default False. A backend that cannot answer must not claim motion: the
        UI uses this to tell "your move is under way" apart from "your move was
        silently refused", and a hopeful True turns the second into the first —
        which is the exact failure that cost 2026-07-30/31 (the EAF ignored
        every move above its enforced limit and nothing anywhere said so).
        """
        return False


class Rotator(Device):
    """Camera rotator / angle adjuster (e.g. ZWO CAA).

    Driver I/O is MECHANICAL-space only; the sky↔mechanical sync offset lives
    HERE, client-side (offset = mechanical − sky), exactly like NINA's VM
    layer (parity §11.2). Never call a driver's own Sync — this behaves
    identically across Alpaca IRotatorV2/V3, the NINA bridge, and sim.
    An unsynced rotator is not an error: offset 0 means sky == mechanical.
    """

    kind = "rotator"
    can_reverse: bool = False
    sync_offset_deg: float = 0.0     # mechanical − sky; set by sync()
    synced: bool = False
    MOVE_TIMEOUT_S: float = 180.0    # a full CAA revolution is minutes-slow

    @abstractmethod
    async def get_mechanical_position(self) -> float: ...  # deg [0, 360)

    @abstractmethod
    async def move_mechanical(self, mech_deg: float) -> None: ...
    # absolute mechanical move; waits for completion; halts on CancelledError

    @abstractmethod
    async def halt(self) -> None: ...

    async def is_moving(self) -> bool:
        return False

    async def get_reverse(self) -> bool:
        return False

    async def set_reverse(self, value: bool) -> None:
        raise DeviceError("this rotator does not support reverse")

    # ---- sky-space layer (shared by every backend) ----
    async def get_position(self) -> float:
        """Sync-adjusted sky position angle, deg [0, 360)."""
        from ..rotation import mod360
        return mod360(await self.get_mechanical_position() - self.sync_offset_deg)

    async def sync(self, sky_deg: float) -> None:
        """Declare that the CURRENT mechanical position is this sky PA."""
        from ..rotation import mod360
        self.sync_offset_deg = mod360(
            await self.get_mechanical_position() - sky_deg)
        self.synced = True

    async def move_to(self, sky_deg: float) -> None:
        """Absolute sky-PA move through the current offset."""
        from ..rotation import mod360
        await self.move_mechanical(mod360(sky_deg + self.sync_offset_deg))


#: How long after a commanded filter move ends that the wheel still counts as
#: just moved (``FilterWheel.move_in_progress``), for the status poll's benefit:
#: a driver may refuse a position read for a moment after it reports done.
WHEEL_MOVE_GRACE_S = 5.0


def _tracking_set_position(inner):
    """``set_position`` that notes when a commanded move is under way (#1469).

    Every backend's own ``set_position`` is wrapped as the class is defined
    (``FilterWheel.__init_subclass__``), so a move commanded from ANY caller (a
    route, the hub, the engine, the polar aligner) is seen by the one reader
    that needs to know, the status poll, without each call site reporting it."""
    @functools.wraps(inner)
    async def set_position(self, slot: int) -> None:
        self._moves_in_flight = self._moves_in_flight + 1
        try:
            return await inner(self, slot)
        finally:
            self._moves_in_flight = max(0, self._moves_in_flight - 1)
            self._last_move_end = time.monotonic()
    set_position._tracks_wheel_move = True  # type: ignore[attr-defined]
    return set_position


class FilterWheel(Device):
    kind = "filterwheel"

    #: Commanded moves that have not returned, and when the last one did
    #: (``time.monotonic``). Kept by ``_tracking_set_position``.
    _moves_in_flight: int = 0
    _last_move_end: float | None = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        own = cls.__dict__.get("set_position")
        if (own is not None and not getattr(own, "__isabstractmethod__", False)
                and not getattr(own, "_tracks_wheel_move", False)):
            cls.set_position = _tracking_set_position(own)

    def move_in_progress(self) -> bool:
        """Was a move commanded through ``set_position`` that is still running,
        or that ended less than ``WHEEL_MOVE_GRACE_S`` ago? False for a wheel
        nobody has told to move: a read that fails then is a fault, not a
        wheel that is turning."""
        if self._moves_in_flight > 0:
            return True
        ended = self._last_move_end
        return (ended is not None
                and time.monotonic() - ended < WHEEL_MOVE_GRACE_S)

    filter_names: list[str] = []
    #: per-filter focuser offsets (steps), parallel to filter_names; empty = none
    filter_offsets: list[int] = []
    #: per-slot "this slot is opaque" flags, parallel to filter_names; empty = none.
    #: A blackout/dark slot carries no glass at all — it blocks the light path so
    #: darks and bias can be shot without capping the scope. Marked by the user
    #: (no wheel reports it) and persisted per profile alongside names/offsets.
    #: A list rather than a single index: nothing about a carousel says there is
    #: at most one, and this reuses every loop that already walks the parallel
    #: name/offset arrays.
    filter_opaque: list[bool] = []
    #: per-slot "this slot is narrowband" flags, parallel to filter_names.
    #: Like the blackout flags: nothing on the wire reports it, the user marks
    #: it, and it is persisted per profile — a wheel's filters do not change
    #: often, and re-ticking three boxes every time you learn offsets is a
    #: setting pretending to be a question. What it changes is the EXPOSURE and
    #: GAIN a focus sweep uses on that slot: a 3-7 nm passband delivers a star
    #: 40-100x fainter than luminance does, and the 2026-08-08 offsets run
    #: measured L/R/G/B and could not focus S, Ha or Oiii at the one setting it
    #: had. See focus/filter_offsets.narrowband_sweep_settings.
    filter_narrowband: list[bool] = []
    #: Per-slot capture settings, parallel to filter_names. ``None`` in a slot
    #: means "not pinned" — NOT zero, which is a real gain and would be a real
    #: (if useless) exposure. See ``config._opt_num``.
    #:
    #: WHAT THESE ARE AND ARE NOT. They are DEFAULTS, consumed where a value is
    #: being CHOSEN: the camera dial seeds from them when the filter changes,
    #: and a new plan step created with this filter is filled in from them. They
    #: are NOT applied at capture time, and the sequence engine never reads
    #: them. A plan is a reviewable artifact; rewriting its exposures underneath
    #: the operator would make the plan on screen stop describing the night,
    #: which is the same invisible-wrong-config shape as the profile provider
    #: override that ran a simulated polar aligner for twelve days.
    #:
    #: The ONE authoritative consumer is a focus sweep (``focus/filter_offsets``)
    #: — there is no plan there to look at, and a sweep at the wrong exposure is
    #: how the 2026-08-08 offsets run measured L/R/G/B and failed on S/Ha/Oiii.
    filter_exposures: list[float | None] = []
    filter_gains: list[int | None] = []

    def slot_capture_settings(self, slot: int) -> tuple[float | None, int | None]:
        """``(exposure_s, gain)`` pinned for ``slot``, either half possibly None.

        Out-of-range is ``(None, None)`` rather than an error, matching
        ``is_opaque``: a wheel that reports fewer slots than the store holds is
        a reconnect artifact, not a caller mistake."""
        def pick(seq, i):
            return seq[i] if 0 <= i < len(seq or []) else None
        return pick(self.filter_exposures, slot), pick(self.filter_gains, slot)

    def dark_slot(self) -> int | None:
        """The slot to shoot darks/bias through — the first opaque one, or None
        when the wheel has no blackout slot (then darks shoot through whatever
        filter is loaded, which is what every wheel did before this existed)."""
        for i, op in enumerate(self.filter_opaque or []):
            if op:
                return i
        return None

    def is_opaque(self, slot: int) -> bool:
        """True iff ``slot`` blocks the light path. Out-of-range is False, not an
        error: callers ask about slots that may predate an opaque list."""
        flags = self.filter_opaque or []
        return 0 <= slot < len(flags) and bool(flags[slot])

    def is_narrowband(self, slot: int) -> bool:
        """True iff ``slot`` is marked narrowband. Out-of-range is False for the
        same reason ``is_opaque`` says so: every wheel predates the flag."""
        flags = self.filter_narrowband or []
        return 0 <= slot < len(flags) and bool(flags[slot])

    @abstractmethod
    async def get_position(self) -> int: ...

    @abstractmethod
    async def set_position(self, slot: int) -> None:
        """Move to slot (0-based); waits for completion."""

    async def is_moving(self) -> bool:
        """Is the carousel actually turning right now?

        Default False, and for exactly the reason ``Focuser.is_moving`` defaults
        False: the Capture screen pulses the slot you asked for until this goes
        quiet, so a backend that returns a hopeful True it cannot substantiate
        would make a wheel that ignored the command look identical to one that
        obeyed it. That is the same confusion that cost 2026-07-30/31 on the
        focuser, transplanted onto the filter wheel.

        Saying False when you cannot tell is safe here because the position
        readout is the second witness: the UI only trusts the flag while the
        wheel has not yet reached the requested slot, and a wheel that never
        arrives and never claims motion is reported as stuck rather than as
        still turning.
        """
        return False


@dataclass
class SwitchPort:
    id: int
    name: str
    can_write: bool
    is_boolean: bool
    value: float
    min: float = 0.0
    max: float = 1.0
    unit: str = ""
    #: May this port be switched while a run is live? None = decide by the
    #: port's NAME (the /mount|camera|usb/i heuristic the UI has used since it
    #: shipped); True = protected; False = explicitly not. Three states because
    #: "nobody has said" and "the operator said no" must not look the same:
    #: unset follows the heuristic and adapts when a port is renamed, while
    #: False is a decision that survives a rename.
    protect_during_run: bool | None = None
    #: Derived, not stored: is this port protected RIGHT NOW? The server's
    #: answer to the question the UI used to answer for itself, so a client and
    #: the engine can never disagree about whether a tap will be refused.
    protected_now: bool = False
    #: Does this port's power follow the dew margin? Read by dew.DewController
    #: (D-RIG-3); stored beside protect_during_run in power_guard, because two
    #: stores for one port's settings is two stores that drift.
    follow_dew: bool = False


class Switch(Device):
    """Power boxes (Pegasus UPB, ...), dew heaters, anything switchable."""

    kind = "switch"

    @abstractmethod
    async def get_ports(self) -> list[SwitchPort]: ...

    @abstractmethod
    async def set_port(self, port_id: int, value: float) -> None: ...


@dataclass
class SafetyReading:
    """A single observation-safety verdict (Batch 4b).

    ``stale`` is set when the read timed out or the device disconnected: the
    engine treats a stale reading as UNSAFE (fail-closed), never as safe (C1-12,
    C1-15). ``detail`` carries optional backend specifics (cloud %, wind, etc.)."""

    is_safe: bool
    reason: str = ""              # human string when unsafe, e.g. "cloud sensor"
    source: str = ""             # device name
    detail: dict[str, Any] = field(default_factory=dict)
    stale: bool = False          # set when the read timed out / device disconnected
    # Looked up at each call, as ``events.Event.ts`` is, rather than
    # ``default_factory=time.time``, which binds the function once at class
    # creation: a test that pins this module's clock could not move the stamp
    # while ``Hub.safety_reading()`` aged it against another clock (#946).
    ts: float = field(default_factory=lambda: time.time())


class SafetyMonitor(Device):
    """Observing-condition monitor (cloud/rain/wind sensor, roof switch, ...).

    A backend implements ``is_safe()``; the default ``reading()`` wraps it into a
    ``SafetyReading``. The engine polls ``reading()`` on its own cadence/task so a
    slow sensor never blocks the status loop (C1-12)."""

    kind = "safety"

    @abstractmethod
    async def is_safe(self) -> bool:
        """True when conditions are safe to keep imaging."""

    async def reading(self) -> SafetyReading:
        safe = await self.is_safe()
        return SafetyReading(
            is_safe=safe,
            source=self.name,
            reason="" if safe else "unsafe condition reported",
        )


class CoverState(enum.Enum):
    """Motorized-cover state (PRO-5 / F-F). AstroDeck-style string states, like
    ``PierSide`` — a flat panel without a cover reports ``NOT_PRESENT``."""

    NOT_PRESENT = "not_present"
    CLOSED = "closed"
    MOVING = "moving"
    OPEN = "open"
    UNKNOWN = "unknown"
    ERROR = "error"


class CoverCalibrator(Device):
    """Flat-field light panel (+ optional motorized cover) — the F-F role.

    Vendor-neutral, modeled on ASCOM ICoverCalibratorV1 but with AstroDeck-style
    string states. ``get_brightness``/``calibrator_on``/``calibrator_off`` are the
    required core (a panel is at minimum an on/off light); ``get_calibrator_state``
    defaults to a level-derived string, and every cover method degrades gracefully
    for a panel with no cover (``has_cover=False`` → default raise / NOT_PRESENT),
    exactly the ``Focuser.get_temperature`` / ``Rotator.set_reverse`` idiom."""

    kind = "covercalibrator"

    #: the panel reports its own peak level; an on/off-only panel = 1.
    max_brightness: int = 1
    #: not every flat panel has a motorized cover.
    has_cover: bool = False

    @abstractmethod
    async def get_brightness(self) -> int: ...

    @abstractmethod
    async def calibrator_on(self, brightness: int) -> None:
        """Turn the panel on at ``brightness`` (0..max_brightness)."""

    @abstractmethod
    async def calibrator_off(self) -> None:
        """Turn the panel off."""

    async def get_calibrator_state(self) -> str:
        """One of "off" | "ready" | "not_present" | "unknown" | "error"."""
        return "off"

    async def get_cover_state(self) -> CoverState:
        return CoverState.NOT_PRESENT

    async def open_cover(self) -> None:
        raise DeviceError(f"{self.name} has no cover")

    async def close_cover(self) -> None:
        raise DeviceError(f"{self.name} has no cover")

    def describe(self) -> dict[str, Any]:
        # static capabilities only (sync — no await); live state comes from the
        # hub's ``calibrator_status`` accessor.
        return {
            **super().describe(),
            "max_brightness": self.max_brightness,
            "has_cover": self.has_cover,
        }


class DomeShutterState(enum.Enum):
    """Roll-off-roof / dome shutter state (PRO-4). AstroDeck-style string states,
    like ``PierSide``/``CoverState`` — an unknown/unreachable shutter reports
    ``UNKNOWN``; a shutter that has faulted (e.g. the sim's collision guard)
    reports ``ERROR``."""

    OPEN = "open"
    CLOSED = "closed"
    OPENING = "opening"
    CLOSING = "closing"
    UNKNOWN = "unknown"
    ERROR = "error"


class Dome(Device):
    """A roll-off roof / dome — the observatory-close role (PRO-4).

    Vendor-neutral, modeled on ASCOM IDomeV2's shutter/slaved surface (their
    word, kept only where it names their wire) but with
    AstroDeck-style string states. ``shutter_state``/``open_shutter``/
    ``close_shutter`` are the required core; ``abort`` (halt motion),
    ``set_bound``/``get_bound`` (dome-follows-mount) degrade gracefully for a
    roll-off roof that cannot bind (``can_bind=False`` → default raise /
    False), exactly the ``Focuser.get_temperature`` / ``Rotator.set_reverse``
    idiom. ``is_open``/``is_closed`` derive off ``shutter_state``.

    ``requires_park_before_close`` is the safety-critical capability flag: a
    roll-off roof whose travel passes THROUGH the mount's volume MUST have the
    mount parked clear before the roof may close. True is the FAIL-SAFE default
    (assume a collision is possible); a classic rotating dome whose shutter
    clears the OTA at any orientation may set it False. The close-ordering guard
    (``sequence/roof.close_observatory``) reads this to decide whether to require
    a confirmed-parked mount before moving the shutter."""

    kind = "dome"

    #: A roll-off roof whose travel passes THROUGH the mount's volume: the mount
    #: MUST be parked clear before the roof may close. True is the FAIL-SAFE
    #: default (assume a collision is possible). A classic rotating dome whose
    #: shutter clears the OTA at any orientation may set this False.
    requires_park_before_close: bool = True
    #: whether the dome can BIND its azimuth to the mount (rotating domes only).
    #: Named `bind`, not `slave`: the 2026-08-14 do-not list covers code
    #: identifiers and API fields, not only labels. The ASCOM/Alpaca WIRE
    #: words stay as the vendor spells them - see alpaca.py.
    can_bind: bool = False

    @abstractmethod
    async def shutter_state(self) -> DomeShutterState: ...

    @abstractmethod
    async def open_shutter(self) -> None:
        """Open the shutter/roof. Waits until motion is commanded (not necessarily
        complete); ``shutter_state`` reports progress."""

    @abstractmethod
    async def close_shutter(self) -> None:
        """Close the shutter/roof. SAFETY: the caller
        (``sequence/roof.close_observatory``) must have confirmed the mount parked
        first when ``requires_park_before_close`` — this method does NOT itself
        park."""

    async def abort(self) -> None:
        """Halt any in-progress shutter motion. Default no-op."""
        return None

    async def set_bound(self, on: bool) -> None:
        raise DeviceError(f"{self.name} cannot bind to the mount")

    async def get_bound(self) -> bool:
        return False

    async def is_closed(self) -> bool:
        return (await self.shutter_state()) is DomeShutterState.CLOSED

    async def is_open(self) -> bool:
        return (await self.shutter_state()) is DomeShutterState.OPEN

    def describe(self) -> dict[str, Any]:
        # static capabilities only (sync — no await); live shutter state comes
        # from the ``/api/dome/state`` accessor.
        return {
            **super().describe(),
            "can_bind": self.can_bind,
            "requires_park_before_close": self.requires_park_before_close,
        }


# ---------------------------------------------------------------------------
# Flows equipment: DOME CONTROL and FLAT PANEL
# (design_handoff_astrodeck_flows, README §"Node vocabulary", backend item 6)
#
# RECONCILED, NOT DUPLICATED. Item 6 asks for "new device roles Dome, FlatPanel";
# both are already above — ``Dome`` (PRO-4) and ``CoverCalibrator`` (PRO-5), each
# with an Alpaca client and a sim. Minting a second pair would give the hub two
# keys for one piece of hardware, and the night where the calibration queue holds
# one panel handle while the dusk-flats stage holds the other is not a night
# anyone would enjoy debugging. So ``FlatPanel`` is an alias, and what is
# genuinely new lives here: the two nodes' PARAMETERS, as values the server can
# act on. The roles could always open a shutter and light a panel; nothing could
# say "confirm it opened within 120 s" or "this panel is not in the light path".
#
# These are policy VALUES over the vendor-neutral roles, so they work unchanged
# over Alpaca (``AlpacaDome`` / ``AlpacaCoverCalibrator``) and the simulator —
# there is no transport-specific work left to do for either node.
# ---------------------------------------------------------------------------

#: The FLAT PANEL node's role. Not a subclass and not a second ABC: a flat panel
#: with an optional motorized cover IS ``CoverCalibrator``. The alias exists so
#: the Flows vocabulary can name the thing it wires without a parallel class to
#: keep in step. Backends: ``sim.SimCoverCalibrator``,
#: ``alpaca.AlpacaCoverCalibrator``, and the hub key stays ``"covercalibrator"``.
FlatPanel = CoverCalibrator

#: DOME CONTROL's "Shutter timeout" default, seconds (prototype ``DEFS.dome``).
DEFAULT_SHUTTER_TIMEOUT_S: float = 120.0
#: How often ``DomePolicy.open_and_confirm`` re-reads a travelling shutter. Read
#: through the module global on every wait so a test can shorten it.
SHUTTER_POLL_S: float = 0.5


def _shutter_timeout(value) -> float:
    """A shutter timeout as ``DomePolicy`` reads it, from a node or from a
    compiled plan: a finite number of seconds above 0, else the default.

    ONE READING FOR BOTH, and two ways it failed (#362). A timeout that is
    not a finite number passed: "inf" is above 0 and a NaN fails every
    comparison, so both were kept, the compiled plan then held a number the
    compile route's JSON cannot carry, and ``open_and_confirm`` would wait on
    a roof for ever. And ``float()`` of an integer past a float's range
    raises OverflowError, not ValueError, so a 400-digit timeout (a raw POST
    can hold one) raised out of ``compile_plan`` and ``doctor.check``, which
    the compile routes run on every draft."""
    try:
        timeout = float(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_SHUTTER_TIMEOUT_S
    if not math.isfinite(timeout) or timeout <= 0:
        return DEFAULT_SHUTTER_TIMEOUT_S
    return timeout


class FlatPanelPlacement(enum.Enum):
    """Where the panel sits relative to the light path — the FLAT PANEL node's
    ``position`` field ("Dust-cover panel" / "Dome-mounted" / "Handheld").

    Not cosmetic: it is the whole of what "panel ready" MEANS. A dust-cover panel
    illuminates the aperture only with the cover SHUT; a dome-mounted one only
    with the cover OPEN and the mount aimed at it; a handheld one only while a
    person is holding it there. Three different questions over one identical
    ICoverCalibratorV1 surface, and the device cannot tell them apart on its own.
    """

    DUST_COVER = "dust_cover"
    DOME_MOUNTED = "dome_mounted"
    HANDHELD = "handheld"

    @classmethod
    def parse(cls, text: Any) -> "FlatPanelPlacement":
        """Read the node's ``position`` string.

        Anything unrecognised — a graph saved by another build, a hand-edited
        flow — becomes ``DUST_COVER``, which is the STRICTEST of the three: it is
        the only placement that refuses to call the panel ready while the cover
        is open. An unknown placement must not resolve to the reading that lets
        the queue photograph the open sky and file the result as a flat.
        """
        t = str(text or "").strip().lower()
        if "dome" in t:
            return cls.DOME_MOUNTED
        if "hand" in t:
            return cls.HANDHELD
        return cls.DUST_COVER


@dataclass(frozen=True)
class FlatPanelReadiness:
    """Whether flats can be shot through the panel right now.

    ``reason`` carries the sentence an operator reads when ``ready`` is False.
    ``unverifiable`` is the other half of honesty: it names the part of "ready"
    that no sensor on this device reports (a person holding a panel, a mount
    aimed at a dome wall), so a ready-but-blind verdict is never mistaken for a
    measured one. Both empty on a fully-confirmed panel."""

    ready: bool
    reason: str = ""
    unverifiable: str = ""


@dataclass(frozen=True)
class FlatPanelPolicy:
    """The FLAT PANEL node's three parameters, as something the server can act on.

    ``solve_per_filter`` is the node's "Brightness" select: solve the panel level
    against ``adu_target`` for EVERY filter, versus hold one fixed level. Ha and
    L are two orders of magnitude apart in throughput, so a fixed level that
    lands mid-well on L clips on nothing and barely registers on Ha; the default
    is to solve, and the flag exists for panels too coarse to be solved.
    """

    placement: FlatPanelPlacement = FlatPanelPlacement.DUST_COVER
    adu_target: int = 28500
    solve_per_filter: bool = True

    @classmethod
    def from_node_params(cls, params: dict) -> "FlatPanelPolicy":
        """Build from a FLAT PANEL node's ``params`` dict.

        A garbled or missing ADU target falls back to the default rather than to
        zero. Zero is a number the solver would happily chase: it would drive the
        panel to black, converge, and hand back a stack of flats that divide real
        frames by noise."""
        try:
            adu = int(float(params.get("adu")))
        except (TypeError, ValueError):
            adu = 28500
        if adu <= 0:
            adu = 28500
        # The select's two options are "Solve per filter" and "Fixed"; only the
        # explicit "fixed" turns solving off, so an unrecognised value keeps the
        # measuring behaviour rather than silently freezing the brightness.
        solve = "fixed" not in str(params.get("solve") or "").strip().lower()
        return cls(
            placement=FlatPanelPlacement.parse(params.get("position")),
            adu_target=adu,
            solve_per_filter=solve,
        )

    async def readiness(self, panel: CoverCalibrator | None) -> FlatPanelReadiness:
        """Can the calibration queue shoot flats through ``panel`` right now?

        This is the node's "panel ready" event, COMPUTED rather than assumed. No
        panel at all is a legitimate answer — the queue's ``panel`` input is
        optional and a queue without one simply skips flats (doctor rule 7) — so
        every failure here is a skip rather than an error. It has to be a loud
        skip, though: a flat taken with the light off or the path blocked is not
        a poor flat, it is a WRONG one, and it will keep dividing real data by
        garbage for as long as the library holds it.
        """
        if panel is None or not getattr(panel, "connected", False):
            return FlatPanelReadiness(
                False, "no flat panel connected — flats will be skipped")
        state = await panel.get_calibrator_state()
        if state != "ready":
            return FlatPanelReadiness(
                False, f"flat panel reports '{state}', not lit")
        cover = await panel.get_cover_state()
        if cover in (CoverState.MOVING, CoverState.UNKNOWN, CoverState.ERROR):
            # Mid-travel or unreadable is NOT ready. The queue can ask again in a
            # second; a frame taken through a half-open cover cannot be un-taken.
            return FlatPanelReadiness(
                False, f"flat panel cover is {cover.value} — not settled")

        if self.placement is FlatPanelPlacement.DUST_COVER:
            if cover is CoverState.CLOSED:
                return FlatPanelReadiness(True)
            if cover is CoverState.NOT_PRESENT:
                # A translucent flat CAP is a dust-cover panel with no motor —
                # the DUSK FLATS node's default method. It is genuinely ready,
                # and genuinely unwitnessed.
                return FlatPanelReadiness(
                    True, unverifiable="nothing motorised holds this panel over "
                    "the aperture — someone has to have capped the scope")
            return FlatPanelReadiness(
                False, "dust-cover panel is lit but the cover is open — a flat "
                       "taken now is a picture of the sky")

        # Dome-mounted and handheld panels both sit OUTSIDE the tube, so a shut
        # cover is a lid between them and the sensor.
        if cover is CoverState.CLOSED:
            return FlatPanelReadiness(
                False, "the cover is shut between the scope and the panel")
        if self.placement is FlatPanelPlacement.DOME_MOUNTED:
            return FlatPanelReadiness(
                True, unverifiable="the mount has to be aimed at the dome panel "
                "— nothing here can see where it is pointed")
        return FlatPanelReadiness(
            True, unverifiable="someone has to be holding the panel over the "
            "aperture — no sensor reports that")


@dataclass(frozen=True)
class DomePolicy:
    """The DOME CONTROL node's parameters, as something the server can act on.

    THERE IS NO on-unsafe FIELD, and that is the design. The README calls the
    behaviour non-negotiable ("dome closes on unsafe regardless of flow state"),
    and the prototype's "On unsafe" select accordingly offers exactly one option.
    A field would be a place for a "don't close" to arrive from — an older
    client, a hand-edited plan JSON, a config merge — and the roof would still be
    open in the rain, having been talked out of shutting by a value it should
    never have accepted. ``ON_UNSAFE`` is a constant; ``from_plan`` reads plans
    that carry the key and ignores what it says.

    Closing itself is NOT done here: ``sequence/roof.close_observatory`` owns it,
    because a roll-off roof must never travel through an unparked mount and that
    ordering has one implementation. This type owns the OPEN half (which had
    none) and the binding decision.
    """

    bind_to_mount: bool = True
    shutter_timeout_s: float = DEFAULT_SHUTTER_TIMEOUT_S

    #: Not a field (deliberately un-annotated): what an unsafe — or STALE —
    #: safety reading does to the shutter, whatever the flow is doing.
    ON_UNSAFE = "close"

    # WHAT THE ENGINE ACTUALLY DOES NOW (#657, closed 2026-10-01). The unsafe
    # path in ``sequence/engine.py`` DOES route every connected dome through
    # ``sequence/roof.close_observatory`` on a SafetyAbort, over the fenced
    # park, and it never reads this node or the compiled flow's
    # ``automation.dome`` block to decide whether to — a dome absent from the
    # graph closes exactly like one wired through a DOME CONTROL node, because
    # the engine has no notion of "the graph" at that point at all, only the
    # rig. Proven at flow level in
    # ``server/tests/test_w9_dome_close_flow_independence.py``, alongside the
    # existing bare-plan proofs in ``test_engine_dome_close.py``.
    #
    # What the close DOES follow is ``config.SafetyConfig.close_dome_on_unsafe``
    # — a single flag, defaulting to OFF. With the default, no unsafe ending
    # closes a connected dome, node or no node; only the "remote" safety
    # preset turns it on today. Whether a connected dome should flip that
    # default to True, the way D-16 did for ``close_dome_when_done``, is an
    # open owner question (#657 part b) and is NOT decided here — this
    # comment describes the code as it stands, not as it might be ruled.
    #
    # THE OPEN AND THE BINDING (#601, #602). Once before a run's first slew,
    # ``SequenceEngine._open_the_observatory`` calls ``sequence/roof.bind_dome``
    # (``apply_binding``) and ``sequence/roof.open_for_the_night``
    # (``open_and_confirm``), and ``ResumeArm._recover`` calls the second in its
    # recovery. Both use ``DomePolicy()``'s own defaults, the policy of a rig
    # with no DOME CONTROL node: the compiled plan has nowhere to carry the
    # node's block (``SequencePlan``), so ``from_plan`` and the node's own
    # shutter timeout and Manual choice reach no run yet.

    @classmethod
    def from_node_params(cls, params: dict) -> "DomePolicy":
        """Build from a DOME CONTROL node's ``params`` dict.

        A missing, zero, negative or garbled timeout becomes the 120 s default
        rather than being honoured. Zero would make ``open_and_confirm`` give up
        before the roof could possibly have moved — turning the one promise this
        stage makes ("the sky is above you") into a coin toss on every run.
        So does one that is no finite number (``_shutter_timeout``).
        """
        timeout = _shutter_timeout(params.get("timeout"))
        # "Azimuth" has two options, "Bind to mount" and "Manual". Only an
        # explicit Manual gives up binding: an unrecognised value keeps the
        # node's own default, and an unbound dome vignettes the night rather
        # than endangering anything.
        #
        # BOTH KEYS ARE READ. The param was called `slave` until 2026-08-14 and
        # every flow saved before then still carries that name on disk. Reading
        # only the new one would silently re-bind a dome the operator had set to
        # Manual - a saved graph must not change meaning because a word did.
        azimuth = params.get("bind", params.get("slave"))
        manual = str(azimuth or "").strip().lower().startswith("manual")
        return cls(bind_to_mount=not manual, shutter_timeout_s=timeout)

    @classmethod
    def from_plan(cls, block: dict) -> "DomePolicy":
        """Build from a compiled plan's ``automation["dome"]`` block.

        Any ``on_unsafe`` the block carries is READ AND DISCARDED — see the class
        docstring. The plan is data that arrives from disk and from clients; it
        does not get a vote on whether the roof shuts in the rain."""
        timeout = _shutter_timeout(block.get("shutter_timeout_s"))
        # Same back-compat as `from_node_params`: a plan compiled before
        # 2026-08-14 spells the key `slave`.
        bind = block.get("bind", block.get("slave", True))
        return cls(bind_to_mount=bool(bind),
                   shutter_timeout_s=timeout)

    def to_plan(self) -> dict:
        """The ``automation["dome"]`` block for a compiled plan."""
        return {"bind": self.bind_to_mount,
                "on_unsafe": self.ON_UNSAFE,
                "shutter_timeout_s": self.shutter_timeout_s}

    async def open_and_confirm(self, dome: Dome) -> None:
        """Open the shutter and do not return until it is CONFIRMED open.

        ``Dome.open_shutter`` is fire-and-forget by contract — it waits until the
        motion is commanded, not until it finishes — and the DOME CONTROL node's
        only flow output is "shutter open", which the run cursor leaves through
        on its way to SLEW + CENTER. Without a confirmation the cursor departs
        the moment the driver ACCEPTS the command, and a stalled motor produces a
        night of black frames with nothing anywhere saying the roof never moved.

        Already-open is a no-op: the stage may be re-entered, and re-commanding a
        shutter sends some drivers through another full travel cycle.

        Raises ``DeviceError`` on timeout or a faulted shutter. Raising is the
        fail-closed answer — every stage after this one assumes sky, so an
        unconfirmed roof has to stop the flow rather than be assumed open.
        """
        import asyncio

        if (await dome.shutter_state()) is DomeShutterState.OPEN:
            return
        await dome.open_shutter()
        deadline = time.monotonic() + self.shutter_timeout_s
        while True:
            state = await dome.shutter_state()
            if state is DomeShutterState.OPEN:
                return
            if state is DomeShutterState.ERROR:
                # Fail fast rather than spend the whole timeout on a shutter that
                # has already reported it cannot do this. A driver that reports a
                # stale fault for a moment after the command costs one refused
                # stage; assuming the fault is stale costs the night.
                raise DeviceError(
                    f"{dome.name}: shutter faulted while opening — the roof did "
                    f"not open")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DeviceError(
                    f"{dome.name}: shutter did not confirm open within "
                    f"{self.shutter_timeout_s:g}s (last state: {state.value}) — "
                    f"refusing to image under a roof that may be shut")
            await asyncio.sleep(min(SHUTTER_POLL_S, remaining))

    async def apply_binding(self, dome: Dome) -> str:
        """Put the dome's azimuth under the mount, and return the log line.

        A dome that CANNOT bind is not an error. A roll-off roof has no azimuth
        to bind and reports ``can_bind = False`` truthfully — including the
        simulator's, which is the rig the whole Flows surface has to demo on. If
        the node's DEFAULT parameter refused to run against the default sim dome,
        every example flow with a dome in it would fail on a machine with no
        hardware. So: honest-disabled, and the returned line says the setting had
        no effect rather than pretending it took.

        A dome that CLAIMS ``can_bind`` and then refuses the write is a
        different animal, and its ``DeviceError`` propagates — the alternative is
        an OTA that spends the night photographing the inside of the dome wall
        while every status readout says bound.
        """
        if not self.bind_to_mount:
            return "dome azimuth left in manual"
        if not getattr(dome, "can_bind", False):
            return (f"{dome.name} has no bindable azimuth (roll-off roof) - "
                    f"'Slave to mount' has no effect")
        await dome.set_bound(True)
        return "dome azimuth bound to the mount"
