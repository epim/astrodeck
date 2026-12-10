# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""NINA (Nighttime Imaging 'N' Astronomy) backend — the transition bridge.

Talks to a running NINA instance via the **Advanced API** plugin
(``http://<host>:1888/v2/api`` REST + ``ws://<host>:1888/v2/socket`` events).
This lets AstroDeck fly an existing, fully-configured NINA rig without
re-doing ASCOM/Alpaca driver setup — the natural on-ramp before migrating
to direct Alpaca device by device.

Design note: NINA does not expose raw 16-bit frames over HTTP. It returns
*rendered, auto-stretched* images plus computed statistics (HFR, star count),
and it owns mature autofocus / plate-solve / PHD2-guider routines. So this
backend deliberately delegates the smart operations to NINA and surfaces its
results, rather than pretending NINA is a dumb sensor:

  - capture  → NINA capture, fetch the prepared (stretched) image + statistics
  - focus    → NINA native autofocus, render NINA's own V-curve
  - solve    → NINA plate-solve of the prepared image (handled in the hub)
  - guide    → NINA's guider endpoints (NINA drives PHD2)

These devices are non-intrusive: disconnecting AstroDeck never disconnects
NINA's equipment, and a role is only registered if NINA already reports it
connected.
"""
from __future__ import annotations

import asyncio
import io
import json
import socket
import time
from typing import Any

import httpx
import numpy as np
from PIL import Image

from ..config import config_store
from ..cooling import (
    WARM_FALLBACK_AMBIENT_C,
    warm_ambient_c,
    warm_minutes,
    warm_rate_c_per_min,
)
from ..events import bus
from .alpaca import AlpacaScanError, validate_scan_host
from .base import (
    Camera,
    CameraFrame,
    DeviceError,
    FilterWheel,
    Focuser,
    LinkSilence,
    PierSide,
    Rotator,
    Switch,
    SwitchPort,
    SyncRefused,
    SyncUnverified,
    Telescope,
)
from .sync_verify import (
    SYNC_REPLY_ERROR,
    SYNC_UNVERIFIED_LINK_DURING,
    SYNC_UNVERIFIED_UNCLEAR,
    jnow_alternates,
    refused_message,
    refused_residual_deg,
    unverified_message,
    verify_sync,
)
from ..guide.base import Guider, GuideStats

DEFAULT_PORT = 1888

# --- focuser move completion ------------------------------------------------
# Same rule and the same numbers as alpaca.py / zwo_usb.py / asiair_backend.py:
# a move succeeds when the drawtube REACHES the target. The budget is the one
# the old poll loop already spent (800 polls x 0.3 s), so no move that used to
# finish starts timing out — what changes is that the end of the budget is now
# an ERROR instead of a silent success.
FOCUS_POLL_S = 0.3
FOCUS_MOVE_TIMEOUT_S = 240.0
FOCUS_ARRIVAL_TOLERANCE_STEPS = 2


# --------------------------------------------------------------------- helpers

#: Said, in these fixed words, after "NINA error on <path>" when NINA's own
#: ``Error`` mentions settling. NINA's words are never quoted (#906), but the
#: engine's walking-field gate counts a dither failure only when its text says
#: "settle" (``SequenceEngine._note_dither_failure``), so the one fact the gate
#: reads is carried as a fixed phrase instead of NINA's sentence.
NINA_SETTLE_NOTE = ": NINA reports the guider did not settle"


def _reports_settle(body: Any) -> bool:
    """True when a ``Success: false`` reply's ``Error`` mentions settling."""
    err = pick(body, "Error", default="")
    return isinstance(err, str) and "settl" in err.lower()


def pick(d: Any, *keys: str, default: Any = None) -> Any:
    """First present, non-null value among keys (defensive against NINA's
    PascalCase variations across versions)."""
    if not isinstance(d, dict):
        return default
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _maybe_int(v: Any) -> int | None:
    """``int(v)`` or None. A focuser position that is absent must stay ABSENT —
    defaulting it to 0 turns "this bridge did not say" into "the drawtube is at
    zero", which reads as a jam a thousand steps from where the tube really is.
    """
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _maybe_float(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _maybe_int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _sep_deg(ra1_h: float, dec1: float, ra2_h: float, dec2: float) -> float:
    """Angular separation (deg) between two equatorial coords; well-behaved
    near the pole where RA differences are mechanically ill-conditioned."""
    import math
    ra1, ra2 = math.radians(ra1_h * 15), math.radians(ra2_h * 15)
    d1, d2 = math.radians(dec1), math.radians(dec2)
    cos_sep = (math.sin(d1) * math.sin(d2)
               + math.cos(d1) * math.cos(d2) * math.cos(ra1 - ra2))
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))


def _decode_gray16(data: bytes) -> np.ndarray:
    """Decode a rendered PNG/JPEG to a 2D uint16 array (for histogram/stats).
    The visual preview uses the original bytes; this is only for the readout."""
    try:
        img = Image.open(io.BytesIO(data)).convert("L")
        arr = np.asarray(img, dtype=np.uint16) * 257  # 8-bit → full 16-bit range
        return arr
    except Exception:
        return np.zeros((1, 1), dtype=np.uint16)


# ---------------------------------------------------------------------- client

class NinaReplyError(DeviceError):
    """NINA ANSWERED, and the answer was an error (#862): ``http_status``
    != 200, or HTTP 200 with ``Success: false``. A DeviceError subclass, so
    every existing catch is unchanged; it exists so a sync can tell "NINA
    said no" from "no answer came" and from "an answer that is not a
    refusal"."""

    def __init__(self, message: str, *, http_status: int):
        super().__init__(message)
        self.http_status = http_status


#: A sync NINA reported as failed (HTTP 200 with ``Success: false``, or 4xx).
#: Never contains the word "nina": beside the code 'error' the UI humanizer's
#: "nina"+"error" pair would replace the whole line. NINA's own ``Error`` text
#: is never quoted (it may hold the target).
NINA_SYNC_FAILED_REASON = ("the mount's control software reported the sync "
                           "as failed; its log says why")


class NinaClient:
    """Thin async wrapper over NINA's Advanced API.

    ``http`` may be injected (tests pass an httpx client backed by a mock
    transport); otherwise we own one.
    """

    def __init__(self, host: str, port: int = DEFAULT_PORT,
                 http: httpx.AsyncClient | None = None):
        self.host = host
        self.port = port
        self.base = f"http://{host}:{port}/v2/api"
        self.ws_url = f"ws://{host}:{port}/v2/socket"
        self._own_http = http is None
        self.http = http or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
        )
        # link-health stamps — refreshed on every successful round-trip so the
        # nina_link health readout (and the 5s heartbeat) stay honest even when
        # a long capture means no incidental NINA traffic for minutes.
        self.last_ok: float | None = None        # time.monotonic() of last success
        self.last_ok_wall: float | None = None   # time.time() of last success
        self.last_error: str | None = None       # str(e)[:200] of last failure

    @staticmethod
    def _params(params: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in params.items() if v is not None}

    def _stamp_ok(self) -> None:
        self.last_ok = time.monotonic()
        self.last_ok_wall = time.time()
        self.last_error = None

    async def get(self, path: str, *, timeout: float | None = None, **params: Any) -> Any:
        """GET a JSON endpoint and return the unwrapped ``Response`` payload.

        A failing reply is named by its status, the path and its SIZE, never
        its words (#906): NINA's body and its ``Error`` are text it wrote, and
        ``/equipment/mount/info`` carries the position and the site itself. At
        the home position the mount points at the pole, so quoting them puts a
        site oracle (#140, #166) into the exception and into ``last_error``,
        which the status surfaces show."""
        try:
            r = await self.http.get(f"{self.base}{path}", params=self._params(params),
                                    timeout=timeout)
            if r.status_code != 200:
                raise NinaReplyError(
                    f"NINA HTTP {r.status_code} on {path}: reply of "
                    f"{len(r.content)} bytes not quoted",
                    http_status=r.status_code)
            try:
                body = r.json()
            except ValueError:
                raise DeviceError(f"NINA returned non-JSON on {path}")
            if not body.get("Success", True):
                raise NinaReplyError(
                    f"NINA error on {path}"
                    + (NINA_SETTLE_NOTE if _reports_settle(body) else ""),
                    http_status=200)
        except Exception as e:
            self.last_error = str(e)[:200]
            raise
        self._stamp_ok()
        return body.get("Response")

    async def get_bytes(self, path: str, *, timeout: float | None = None,
                        **params: Any) -> bytes:
        """GET a binary endpoint (image stream)."""
        try:
            r = await self.http.get(f"{self.base}{path}", params=self._params(params),
                                    timeout=timeout)
            if r.status_code != 200:
                raise DeviceError(f"NINA HTTP {r.status_code} on {path}: reply of "
                                  f"{len(r.content)} bytes not quoted")
        except Exception as e:
            self.last_error = str(e)[:200]
            raise
        self._stamp_ok()
        return r.content

    async def close(self) -> None:
        if self._own_http:
            await self.http.aclose()


class _NinaDevice:
    """Shared info() with a short TTL cache so a status poll doesn't fan out
    into a dozen HTTP round-trips per cycle."""

    info_path: str = ""
    backend = "nina"
    hardware = True

    def __init__(self, client: NinaClient, name: str):
        self.client = client
        self.name = name
        self.connected = False
        self.role = ""
        self.host = client.host
        self.port = client.port
        self._info: dict | None = None
        self._info_ts = 0.0

    async def info(self, force: bool = False) -> dict:
        now = time.monotonic()
        if not force and self._info is not None and now - self._info_ts < 0.4:
            return self._info
        self._info = await self.client.get(self.info_path) or {}
        self._info_ts = now
        return self._info

    async def disconnect(self) -> None:
        # Bridge semantics: never tear down NINA's own equipment connection.
        self.connected = False

    def describe(self) -> dict:
        return {"name": self.name, "kind": getattr(self, "kind", "device"),
                "connected": self.connected, "host": self.host, "port": self.port,
                "dev_type": "", "dev_num": 0, "role": self.role, "backend": self.backend}


# ---------------------------------------------------------------------- camera

class NinaCamera(LinkSilence, _NinaDevice, Camera):
    kind = "camera"
    info_path = "/equipment/camera/info"

    #: NINA serves a decoded-from-render 8-bit copy, so its frames are NOT linear
    #: sensor data (live-preview spec finding #1) and a real ``full_well`` is only
    #: known when NINA exposes the sensor bit depth. The clip mask stays disabled
    #: while full_well is None.
    full_well: int | None = None
    #: NINA's camera info rarely exposes cooler power across versions, so default
    #: the Monitor to the on/off degrade rather than a guessed bar.
    can_report_cooler_power: bool = False
    #: True from a transport failure on a connected camera until NINA answers
    #: again (``info``, ``probe_link``) or the camera is disconnected: it is IN
    #: DOUBT, not absent (``base.link_in_doubt``, #1385). A class attribute, so
    #: a camera built without ``__init__`` still has it.
    link_lost: bool = False

    async def info(self, force: bool = False) -> dict:
        """The camera's info, MEASURING ``connected`` off what comes back
        (#1385). Only a transport failure (no reply at all) or NINA's own
        ``Connected: false`` says the camera is not there; an answered error
        (``NinaReplyError``) is proof of presence. A good reply that says
        ``Connected: true`` restores a camera that LOST its link, and never one
        that was disconnected on purpose."""
        try:
            info = await super().info(force)
        except httpx.TransportError:
            self._note_link_lost()
            raise
        except DeviceError:
            self._heard()                    # NINA answered, with a refusal
            raise
        self._heard()
        said = pick(info, "Connected", default=None)
        if said is None:
            return info                      # a reply that does not say: unchanged
        if bool(said):
            if self.link_lost:               # the camera that lost its link is back
                self.connected = True
                self.link_lost = False
        else:                                # NINA says its camera is not connected
            self.connected = False
            self.link_lost = False
        return info

    def _note_link_lost(self) -> None:
        """A transport failure on a camera that was connected. Only once NINA
        has gone SILENT for the bound (``base.camera_silence_bound_s``: 60 s,
        or twice the exposure in flight plus 30 s, #1385) does the camera
        count as dropped: ``connected`` goes false so the reconnect gate sees
        it, and ``link_lost`` says the camera is in doubt. A failure inside
        the bound only raises. One log line per drop, in fixed words. A camera
        that was not connected records nothing: a failed read of it is no
        news."""
        if not self.connected:
            return
        if not self._silence_bound_passed():
            return
        self.connected = False
        self.link_lost = True
        self._info = None       # a reply cached before the failure is no answer after it
        bus.log("warning", f"{self.name} is no longer answering: NINA did not reply",
                "camera")

    async def probe_link(self) -> bool:
        """Ask NINA whether the camera is back, for a camera whose link was
        lost (the hub runs this on its status cadence, ``Hub._kick_link_probes``).
        True, and ``connected`` restored, only on ``Connected: true``. Never
        raises."""
        if not self.link_lost:
            return self.connected
        try:
            await self.info(force=True)
        except Exception:  # noqa: BLE001 - still unreachable; the next status tick asks again
            return False
        return self.connected

    async def disconnect(self) -> None:
        await super().disconnect()
        self.link_lost = False

    async def connect(self) -> None:
        info = await self.info(force=True)
        self.connected = bool(pick(info, "Connected", default=False))
        self.link_lost = False
        self.name = pick(info, "Name", "DisplayName", default=self.name)
        self.sensor_width = int(pick(info, "XSize", "CameraXSize", default=0) or 0)
        self.sensor_height = int(pick(info, "YSize", "CameraYSize", default=0) or 0)
        self.pixel_size_um = float(pick(info, "PixelSize", default=0) or 0)
        self.max_gain = int(pick(info, "GainMax", "MaxGain", default=0) or 0)
        # UX-27: NINA's bin CEILING. Only genuine max fields — BinX/BinningX are
        # the CURRENT bin (default 1) and would falsely floor the ceiling to 1,
        # hiding higher bins the camera supports. Keep the base default (4) when no
        # max is reported (mirrors alpaca's maxbinx-only probe).
        self.max_bin = int(pick(info, "MaxBinX", "MaxBin", default=0) or 0) or 4
        self.can_cool = bool(pick(info, "CanSetTemperature", "HasCooler",
                                  "CanCool", default=False))
        self.has_dew_heater = bool(pick(info, "HasDewHeater", default=False))
        sensor = pick(info, "SensorType", default=None)
        self.bayer_pattern = None if sensor in (None, "Monochrome", "Mono") else sensor
        # full_well from bit depth if NINA exposes it; otherwise unknown.
        bits = pick(info, "BitDepth", "SensorBitDepth", default=None)
        try:
            self.full_well = (2 ** int(bits) - 1) if bits else None
        except (TypeError, ValueError):
            self.full_well = None

    def _preview_size(self) -> str:
        w, h = self.sensor_width, self.sensor_height
        if w and h:
            tw = 1400
            return f"{tw}x{max(1, round(tw * h / w))}"
        return "1400x1050"

    async def expose(self, seconds: float, gain: int, offset: int, binning: int = 1,
                     light: bool = True, save: bool = False,
                     target: str = "") -> CameraFrame:
        """One exposure. A transport failure is raised as a ``DeviceError``
        in the camera's own words, as ``AlpacaCamera.expose`` does (#1476):
        the engine's in-exposure heal (``_heal_failed_exposure``) and every
        caller that catches ``DeviceError`` then meet one error type from
        every backend. The words are the camera's name and the exception's
        type, never the transport's text; the cause rides ``__cause__``."""
        self.exposure_in_flight_s = max(0.0, float(seconds or 0.0))
        try:
            return await self._expose(seconds, gain, offset, binning, light,
                                      save, target)
        except httpx.TransportError as e:
            self._note_link_lost()
            raise DeviceError(
                f"{self.name}: NINA stopped answering during the exposure "
                f"({type(e).__name__})") from e
        except DeviceError:
            self._heard()               # NINA answered, with a refusal
            raise
        finally:
            self.exposure_in_flight_s = 0.0

    async def _expose(self, seconds: float, gain: int, offset: int, binning: int,
                      light: bool, save: bool, target: str) -> CameraFrame:
        # Send the bin UNCONDITIONALLY (as alpaca/asiair do). Skipping it for
        # bin 1 left NINA sitting at whatever a previous bin-2 exposure set,
        # while this frame went out stamped bin 1 — a lie every downstream pixel
        # scale, FITS header and dither step then inherits.
        b = max(1, int(binning or 1))
        try:
            await self.client.get("/equipment/camera/set-binning",
                                  binning=f"{b}x{b}")
        except DeviceError:
            pass
        self._heard()       # a reply or a refusal: either way NINA answered
        image_type = "LIGHT" if light else "DARK"
        try:
            await self.client.get(
                "/equipment/camera/capture",
                duration=seconds,
                gain=(gain if self.max_gain else None),
                waitForResult="true", omitImage="true", imageType=image_type,
                save=("true" if save else None),
                targetName=(target or None),
                timeout=seconds + 120.0,
            )
        except asyncio.CancelledError:
            await self.abort_exposure()
            raise
        self._heard()

        png = await self.client.get_bytes(
            "/prepared-image", stream="true", quality="90", resize="true",
            size=self._preview_size(), autoPrepare="true", timeout=60.0)
        self._heard()

        stats: dict = {}
        try:
            stats = await self.client.get("/equipment/camera/capture/statistics") or {}
        except DeviceError:
            pass

        # The set-binning call above is deliberately best-effort (a NINA without
        # the endpoint must not fail the exposure), so stamping the bin we ASKED
        # for would still be a guess. NINA reports the CURRENT bin as BinX/
        # BinningX (see connect()), so read it back and stamp what actually ran;
        # fall back to the requested bin only when NINA says nothing.
        actual = b
        try:
            actual = int(pick(await self.info(force=True),
                              "BinX", "BinningX", default=b) or b)
        except (DeviceError, TypeError, ValueError):
            pass

        frame = CameraFrame(
            data=_decode_gray16(png),
            exposure_s=seconds, gain=gain, offset=offset, binning=actual,
            bayer_pattern=None,
            temperature_c=_maybe_float(pick(stats, "Temperature")),
            timestamp=time.time(),
            rendered_bytes=png, rendered_mime="image/jpeg",
            hfr=_maybe_float(pick(stats, "HFR")),
            stars=_maybe_int(pick(stats, "Stars", "DetectedStars")),
            saved_path=(pick(stats, "Filename", "FilePath") if save else None),
        )
        # NINA's data is a decoded-from-render 8-bit promotion, NOT linear sensor
        # data — so the preview never claims a linear histogram/clip mask for it
        # (live-preview spec finding #1). full_well is only known when NINA
        # exposed the sensor bit depth at connect; otherwise None (clip disabled).
        frame.data_is_linear = False
        frame.full_well = self.full_well
        return frame

    async def abort_exposure(self) -> None:
        """Tell NINA to stop the exposure. Never raises, so a cancelled
        exposure's cancel and a wind-down both proceed (#1436): an answered
        refusal and a transport failure are each logged in fixed words, with
        no device text and no address."""
        try:
            await self.client.get("/equipment/camera/abort-exposure")
        except DeviceError:
            self._heard()
            bus.log("warning", "the camera abort was not delivered (refused)",
                    "camera")
        except httpx.TransportError:
            self._note_link_lost()
            bus.log("warning", "the camera abort was not delivered (link error)",
                    "camera")

    #: NINA owns a warm-down ramp of its own (``/equipment/camera/warm`` takes a
    #: DURATION and walks the setpoint itself), so the hub must not also step the
    #: setpoint — two rampers fighting over one control is worse than either.
    #: See Hub.warm_camera's delegated branch.
    self_warms = True

    async def warm(self, minutes: int | None = None) -> None:
        """Warm the camera through NINA's own ramp.

        ``minutes=0`` is NINA's warm-IMMEDIATELY sentinel — it cuts the TEC dead,
        which is precisely the 2026-08-04 bug (measured ~5 °C/min of uncontrolled
        equalisation on the rig). It is still reachable, but ONLY when a caller
        explicitly asks for it; ``None`` means "work out a sane duration from the
        configured ramp rate and the current sensor temperature", which is what
        every implicit caller now gets.

        If the sensor temperature cannot be read we cannot compute a duration, so
        we send the ramp rate's own default 10-minute-ish figure rather than 0 —
        an over-long warm costs nothing but time; a zero-length one costs
        hardware."""
        if minutes is None:
            temp = await self.get_temperature()
            if temp is None:
                minutes = warm_minutes(0.0, WARM_FALLBACK_AMBIENT_C)
            else:
                cfg = config_store.cfg()
                ambient, _from = warm_ambient_c(cfg, float(temp))
                minutes = warm_minutes(float(temp), ambient, warm_rate_c_per_min(cfg))
        await self.client.get("/equipment/camera/warm", minutes=max(0, int(minutes)))

    async def set_cooler(self, on: bool, target_c: float | None = None) -> None:
        if on:
            await self.client.get("/equipment/camera/cool",
                                  temperature=(target_c if target_c is not None else -10),
                                  minutes=0)
        else:
            # Was ``minutes=0`` — NINA's warm-IMMEDIATELY. Any legacy caller that
            # still reaches set_cooler(False) directly (rather than through
            # Hub.warm_camera) now gets the ramped warm too, because the path that
            # was cutting the TEC dead unattended was exactly this one.
            await self.warm()

    async def get_temperature(self) -> float | None:
        return _maybe_float(pick(await self.info(), "Temperature"))

    async def get_cooler(self) -> dict | None:
        """``{on, power, target_c, can_report_power}`` for the Monitor, or None
        when NINA reports no cooler. ``power`` is None unless NINA exposes
        ``CoolerPower`` (rare across versions)."""
        if not self.can_cool:
            return None
        info = await self.info()
        on = bool(pick(info, "CoolerOn", "IsCooling", default=False))
        power = _maybe_float(pick(info, "CoolerPower"))
        target = _maybe_float(pick(info, "TemperatureSetPoint", "TargetTemp"))
        return {"on": on, "power": power, "target_c": target,
                "can_report_power": power is not None}

    async def set_dew_heater(self, power: int) -> None:
        await self.client.get("/equipment/camera/dew-heater", power=int(power))


# ----------------------------------------------------------------------- mount

class NinaTelescope(_NinaDevice, Telescope):
    kind = "telescope"
    info_path = "/equipment/mount/info"

    async def connect(self) -> None:
        info = await self.info(force=True)
        self.connected = bool(pick(info, "Connected", default=False))
        self.name = pick(info, "Name", "DisplayName", default=self.name)

    async def get_position(self) -> tuple[float, float]:
        info = await self.info()
        return (float(pick(info, "RightAscension", "RA", default=0) or 0),
                float(pick(info, "Declination", "Dec", default=0) or 0))

    async def is_slewing(self) -> bool:
        return bool(pick(await self.info(force=True), "Slewing", default=False))

    async def slew(self, ra_hours: float, dec_deg: float) -> None:
        # Fire-and-forget, then converge on position. This is robust to ASCOM
        # drivers that report Slewing=true even when idle (observed on the ASI
        # Mount), which would hang NINA's server-side waitToFinish.
        try:
            # NINA's slew endpoint takes RA in DEGREES, not hours (verified live
            # against v2.2.15.1: sending ra=15.265h landed the mount at RA 1.02h
            # because the value was read as 15.265°). Dec is already in degrees.
            # The convergence loop below reads RA back in hours from the mount.
            await self.client.get("/equipment/mount/slew", ra=ra_hours * 15.0, dec=dec_deg,
                                  waitToFinish="false", timeout=30.0)
        except asyncio.CancelledError:
            await self.stop()
            raise
        last: tuple[float, float] | None = None
        stable = 0
        for _ in range(240):  # ~120s ceiling
            await asyncio.sleep(0.5)
            try:
                info = await self.info(force=True)
            except DeviceError:
                continue
            ra = float(pick(info, "RightAscension", "RA", default=0) or 0)
            dec = float(pick(info, "Declination", "Dec", default=0) or 0)
            if _sep_deg(ra, dec, ra_hours, dec_deg) < 0.25:
                return
            if last is not None and _sep_deg(ra, dec, last[0], last[1]) < 0.02:
                stable += 1
                if stable >= 4:   # stopped moving for ~2s — settled close enough
                    return
            else:
                stable = 0
            last = (ra, dec)

    async def _read_position_strict(self) -> tuple[float, float]:
        """The mount's position from a FRESH /equipment/mount/info
        (force=True: the 0.4 s info cache would hand back the pre-sync
        position). Raises DeviceError when either field is missing:
        ``get_position``'s default of 0 would read a missing field as RA 0h
        Dec 0, which a sync to (0, 0) would then "confirm"."""
        info = await self.info(force=True)
        ra = pick(info, "RightAscension", "RA")
        dec = pick(info, "Declination", "Dec")
        if ra is None or dec is None:
            raise DeviceError(f"{self.name}: mount info carried no position")
        return float(ra), float(dec)

    async def sync(self, ra_hours: float, dec_deg: float) -> None:
        """Sync, then READ THE POSITION BACK (#862, the #850 class).

        ``Success: true`` is NINA's word, not a measurement, so the position
        is read back from a fresh mount info and a sync it does not prove
        raises. Raises only ``SyncRefused`` or ``SyncUnverified`` (the AM5's
        contract after #850).

        A refusal is only what is positively known to be one: HTTP 200 with
        ``Success: false``, or HTTP 4xx. HTTP 5xx (a wedged or restarting
        NINA), a body that is not JSON, and no answer at all are unverified,
        the conservative arm.

        Both frames count: NINA transforms a sync to the mount's epoch
        (usually JNOW) and reports in it, while AstroDeck sends J2000, so the
        read-back is accepted within tolerance of the target or of its JNOW
        (``sync_verify.jnow_alternates``)."""
        kind: str | None = None
        try:
            # RA in DEGREES, same convention as the slew endpoint (see slew()).
            await self.client.get("/equipment/mount/sync", ra=ra_hours * 15.0,
                                  dec=dec_deg)
        except NinaReplyError as e:
            kind = ("refused" if e.http_status == 200
                    or 400 <= e.http_status < 500 else "unclear")
        except DeviceError:
            kind = "unclear"
        except Exception:  # noqa: BLE001 - the httpx transport family, raw
            kind = "link"
        if kind == "link":
            raise SyncUnverified(
                unverified_message(self.name, SYNC_UNVERIFIED_LINK_DURING),
                code="", reason=SYNC_UNVERIFIED_LINK_DURING)
        if kind == "unclear":
            raise SyncUnverified(
                unverified_message(self.name, SYNC_UNVERIFIED_UNCLEAR),
                code="", reason=SYNC_UNVERIFIED_UNCLEAR)
        if kind == "refused":
            residual = await refused_residual_deg(
                self._read_position_strict, ra_hours, dec_deg,
                alternates=jnow_alternates)
            raise SyncRefused(
                refused_message(self.name, NINA_SYNC_FAILED_REASON, residual),
                code=SYNC_REPLY_ERROR, reason=NINA_SYNC_FAILED_REASON,
                residual_deg=residual)
        await verify_sync(self.name, self._read_position_strict, ra_hours,
                          dec_deg, alternates=jnow_alternates)

    async def set_tracking(self, on: bool) -> None:
        # NINA Advanced API exposes this as `/equipment/mount/tracking` (verified
        # against v2.2.15.1 live); the older `set-tracking` path 404s. The bool is
        # passed as `enabled=true|false`.
        await self.client.get("/equipment/mount/tracking",
                              enabled=("true" if on else "false"))

    async def get_tracking(self) -> bool:
        return bool(pick(await self.info(), "TrackingEnabled", "Tracking", default=False))

    async def park(self) -> None:
        await self.client.get("/equipment/mount/park", timeout=300.0)

    async def unpark(self) -> None:
        await self.client.get("/equipment/mount/unpark")

    async def is_parked(self) -> bool:
        return bool(pick(await self.info(), "AtPark", "Parked", default=False))

    async def move_axis(self, axis: str, rate_deg_s: float) -> None:
        raise DeviceError("manual nudging isn't available through NINA — use Goto")

    async def pier_side(self) -> PierSide:
        # NINA/ASCOM report e.g. "pierEast"/"pierWest" (or "East"/"West").
        side = str(pick(await self.info(), "SideOfPier", default="")).lower()
        if "east" in side:
            return PierSide.EAST
        if "west" in side:
            return PierSide.WEST
        return PierSide.UNKNOWN

    async def time_to_meridian_flip(self) -> float | None:
        # force-fresh: a stale value here could miss/duplicate a flip
        v = pick(await self.info(force=True), "TimeToMeridianFlip")
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    async def stop(self) -> None:
        await self.client.get("/equipment/mount/slew-stop")


# --------------------------------------------------------------------- focuser

class NinaFocuser(_NinaDevice, Focuser):
    kind = "focuser"
    info_path = "/equipment/focuser/info"
    supports_native_autofocus = True

    async def connect(self) -> None:
        info = await self.info(force=True)
        self.connected = bool(pick(info, "Connected", default=False))
        self.name = pick(info, "Name", "DisplayName", default=self.name)
        self.max_position = int(pick(info, "MaxStep", "MaxPosition", default=100_000) or 100_000)

    async def get_position(self) -> int:
        return int(pick(await self.info(), "Position", default=0) or 0)

    async def get_temperature(self) -> float | None:
        return _maybe_float(pick(await self.info(), "Temperature"))

    async def move_to(self, position: int) -> None:
        """Absolute move; returns only once the drawtube has ARRIVED.

        Two failures were folded into one loop here. It polled ``IsMoving`` and
        returned the moment that read false — which an idle motor satisfies on
        the first poll, so a move the focuser refused looked exactly like a move
        that finished (the EAF did precisely that on 2026-07-31, and the ASIAIR
        driver had the same bug, audit finding #15). And after 800 polls it fell
        out of the loop and returned NORMALLY: the one path that means "this
        move is still not finished" reported success.
        """
        target = int(position)
        start = _maybe_int(pick(await self.info(force=True), "Position"))
        await self.client.get("/equipment/focuser/move", position=target)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FOCUS_MOVE_TIMEOUT_S
        last, idle_polls = start, 0
        try:
            while True:
                await asyncio.sleep(FOCUS_POLL_S)
                info = await self.info(force=True)
                moving = bool(pick(info, "IsMoving", "Moving", default=False))
                pos = _maybe_int(pick(info, "Position"))
                if pos is None:
                    # A bridge that will not report a position leaves absence of
                    # motion as the only evidence — but a MISSING number must
                    # not be read as position 0, which would manufacture a jam.
                    if not moving:
                        return
                elif abs(pos - target) <= FOCUS_ARRIVAL_TOLERANCE_STEPS:
                    return                                   # actually arrived
                elif pos != last:
                    last, idle_polls = pos, 0                # making progress
                else:
                    idle_polls = idle_polls + 1 if not moving else 0
                    if idle_polls >= 2:
                        raise DeviceError(
                            f"{self.name}: move to {target} did not happen — "
                            f"the focuser stopped at {pos} (started from "
                            f"{start}) and is no longer moving. It is probably "
                            "at a mechanical limit or the drawtube is jammed; "
                            "try a smaller move in the other direction.")
                if loop.time() > deadline:
                    raise DeviceError(
                        f"{self.name}: move to {target} did not settle within "
                        f"{FOCUS_MOVE_TIMEOUT_S:.0f}s — halted, stopped at "
                        f"{pos if pos is not None else 'an unknown position'} "
                        f"(started from {start})")
        except BaseException:
            try:
                await self.halt()
            except Exception:  # noqa: BLE001 — halt is best-effort
                pass
            raise

    async def halt(self) -> None:
        await self.client.get("/equipment/focuser/stop-move")

    async def is_moving(self) -> bool:
        # Cached info() on purpose — this rides the 2s status poll, and forcing
        # a fetch here would double the bridge traffic for every poll.
        return bool(pick(await self.info(), "IsMoving", "Moving", default=False))

    async def _last_af(self) -> dict | None:
        try:
            return await self.client.get("/equipment/focuser/last-af")
        except DeviceError:
            return None

    async def native_autofocus(self) -> dict:
        """Trigger NINA's native autofocus, then read its report and return
        the V-curve as ``{success, best_position, best_hfr, points}``."""
        before = pick(await self._last_af() or {}, "Timestamp", default=None)
        await self.client.get("/equipment/focuser/auto-focus", timeout=600.0)

        report: dict | None = None
        for _ in range(300):  # up to ~10 min, polling every 2s
            await asyncio.sleep(2.0)
            r = await self._last_af()
            if r and pick(r, "Timestamp", default=None) != before:
                report = r
                break
        if not report:
            return {"success": False, "best_position": await self.get_position(),
                    "best_hfr": None, "points": [],
                    "message": "no autofocus report from NINA (timed out)"}

        points = []
        for mp in pick(report, "MeasurePoints", "FocusPoints", default=[]) or []:
            p = pick(mp, "Position", "FocuserPosition")
            v = pick(mp, "Value", "HFR", "Measurement")
            if p is not None and v is not None:
                points.append({"position": int(round(float(p))), "hfr": float(v)})

        cfp = pick(report, "CalculatedFocusPoint", "FinalFocusPoint", default={}) or {}
        best = pick(cfp, "Position", default=None)
        best_hfr = _maybe_float(pick(cfp, "Value", "HFR"))
        if best is None:
            best = await self.get_position()
        return {"success": True, "best_position": int(round(float(best))),
                "best_hfr": best_hfr, "points": points, "message": "ok"}


# -------------------------------------------------------------------- rotator

class NinaRotator(_NinaDevice, Rotator):
    kind = "rotator"
    info_path = "/equipment/rotator/info"

    async def connect(self) -> None:
        info = await self.info(force=True)
        self.connected = bool(pick(info, "Connected", default=False))
        self.name = pick(info, "Name", "DisplayName", default=self.name)
        self.can_reverse = bool(pick(info, "CanReverse", default=False))

    async def get_mechanical_position(self) -> float:
        # NINA reports both; when AstroDeck owns the rotator nobody syncs it
        # inside NINA, so Position == MechanicalPosition and the fallback is safe.
        v = pick(await self.info(), "MechanicalPosition", "Position", default=0.0)
        return float(v or 0.0) % 360.0

    async def is_moving(self) -> bool:
        return bool(pick(await self.info(force=True), "IsMoving", "Moving",
                         default=False))

    async def move_mechanical(self, mech_deg: float) -> None:
        await self.client.get("/equipment/rotator/move-mechanical",
                              position=float(mech_deg) % 360.0)
        waited = 0.0
        try:
            while await self.is_moving():
                await asyncio.sleep(0.25)
                waited += 0.25
                if waited >= self.MOVE_TIMEOUT_S:
                    await self.halt()
                    raise DeviceError(
                        f"rotator move timed out after {self.MOVE_TIMEOUT_S:.0f}s")
        except asyncio.CancelledError:
            await self.halt()
            raise

    async def halt(self) -> None:
        # Bridge convention mirrors the focuser's stop-move; best-effort — a
        # bridge without the endpoint must not crash a cancel path.
        try:
            await self.client.get("/equipment/rotator/stop-move")
        except DeviceError:
            pass


# ------------------------------------------------------------------ filterwheel

class NinaFilterWheel(_NinaDevice, FilterWheel):
    kind = "filterwheel"
    info_path = "/equipment/filterwheel/info"

    async def connect(self) -> None:
        info = await self.info(force=True)
        self.connected = bool(pick(info, "Connected", default=False))
        self.name = pick(info, "Name", "DisplayName", default=self.name)
        avail = pick(info, "AvailableFilters", "SelectableFilters", default=[]) or []
        self.filter_names = [pick(f, "Name", default=str(i)) for i, f in enumerate(avail)]
        self._filter_ids = [pick(f, "Id", "Position", default=i) for i, f in enumerate(avail)]
        self.filter_offsets = [int(pick(f, "FocusOffset", "Offset", default=0) or 0)
                               for f in avail]

    async def get_position(self) -> int:
        sel = pick(await self.info(), "SelectedFilter", default=None)
        if isinstance(sel, dict):
            name = pick(sel, "Name")
            if name in self.filter_names:
                return self.filter_names.index(name)
            sid = pick(sel, "Id", "Position")
            if sid in self._filter_ids:
                return self._filter_ids.index(sid)
        return 0

    async def set_position(self, slot: int) -> None:
        fid = self._filter_ids[slot] if 0 <= slot < len(self._filter_ids) else slot
        try:
            await self.client.get("/equipment/filterwheel/change-filter",
                                  filterId=fid, timeout=120.0)
        finally:
            # The cached info() names the slot the wheel was on BEFORE this move
            # and stays fresh for its TTL, so a get_position() straight after
            # would report the old slot. Drop it, also when the move failed or
            # was cancelled: the wheel may have turned part way.
            self._info = None

    async def is_moving(self) -> bool:
        # Cached info() on purpose, same trade as NinaFocuser.is_moving: this
        # rides the 2s status poll and a forced fetch would double bridge
        # traffic for a flag whose worst-case staleness is one poll.
        #
        # `default=False` is the honest answer, not a guess: a bridge build that
        # omits IsMoving genuinely cannot tell us, and the UI's fallback (the
        # requested slot has not arrived) is a better witness than a fabricated
        # True would be.
        return bool(pick(await self.info(), "IsMoving", "Moving", default=False))


# ----------------------------------------------------------------------- switch

class NinaSwitch(_NinaDevice, Switch):
    kind = "switch"
    info_path = "/equipment/switch/info"

    async def connect(self) -> None:
        info = await self.info(force=True)
        self.connected = bool(pick(info, "Connected", default=False))
        self.name = pick(info, "Name", "DisplayName", default=self.name)

    async def get_ports(self) -> list[SwitchPort]:
        info = await self.info(force=True)
        ports: list[SwitchPort] = []
        for s in pick(info, "WritableSwitches", default=[]) or []:
            lo = float(pick(s, "Minimum", "Min", default=0) or 0)
            hi = float(pick(s, "Maximum", "Max", default=1) or 1)
            ports.append(SwitchPort(
                id=int(pick(s, "Id", "Index", default=len(ports))),
                name=pick(s, "Name", default=f"Switch {len(ports)}"),
                can_write=True, is_boolean=(lo == 0 and hi == 1),
                value=float(pick(s, "Value", default=0) or 0), min=lo, max=hi,
                unit=pick(s, "Unit", default="")))
        for s in pick(info, "ReadonlySwitches", "UnreachableSwitches", default=[]) or []:
            ports.append(SwitchPort(
                id=int(pick(s, "Id", "Index", default=len(ports))),
                name=pick(s, "Name", default=f"Sensor {len(ports)}"),
                can_write=False, is_boolean=False,
                value=float(pick(s, "Value", default=0) or 0),
                min=float(pick(s, "Minimum", default=0) or 0),
                max=float(pick(s, "Maximum", default=0) or 0),
                unit=pick(s, "Unit", default="")))
        return ports

    async def set_port(self, port_id: int, value: float) -> None:
        await self.client.get("/equipment/switch/set-switch-value",
                              index=port_id, value=value)


# ------------------------------------------------------------------------ guide

class NinaGuider(Guider):
    name = "NINA Guider"

    def __init__(self, client: NinaClient):
        self.client = client
        self.connected = False
        self._guiding = False
        self._pixel_scale = 1.0
        self._pixel_scale_known = False
        self._recent: list[dict] = []
        # The raw (RA, DEC) of each step in _recent, to match the next poll's
        # window against it, and the last DATABLE look at the graph: a step
        # that cannot be dated is stamped with it (#1283). _unaligned counts
        # successive polls that matched the last window in neither direction.
        self._keys: list[tuple[float, float]] = []
        self._seen_at = 0.0
        self._unaligned = 0
        self._warned = False
        self._newest_first = False   # observed order of NINA's window
        self._poll_task: asyncio.Task | None = None

    async def connect(self) -> None:
        info = await self.client.get("/equipment/guider/info")
        self.connected = bool(pick(info, "Connected", default=False))
        self.name = pick(info, "Name", default="NINA Guider")
        # PixelScale (arcsec/px) "varies by version". When NINA reports it,
        # _poll_graph scales raw px distances into arcsec, so stats() is honestly
        # arcsec (UX-15). When absent, the multiply is identity 1.0 → values stay
        # in px, so we must NOT claim arcsec.
        raw_scale = pick(info, "PixelScale", default=None)
        try:
            scale = float(raw_scale) if raw_scale is not None else 0.0
        except (TypeError, ValueError):
            scale = 0.0
        self._pixel_scale_known = scale > 0
        self._pixel_scale = scale if scale > 0 else 1.0

    async def disconnect(self) -> None:
        self.connected = False
        self._guiding = False
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
        self._poll_task = None

    async def start_guiding(self) -> None:
        # Say why the start failed. NINA's own Error text is never quoted
        # (NinaClient.get, #906), so a Success:false start reaches here as the
        # bare "NINA error on <path>" and gets the hint below instead (live
        # bug, when the Error was EMPTY: the failure logged "guide failed:" with
        # no reason at all).
        try:
            await self.client.get("/equipment/guider/start",
                                  calibrate="false", timeout=180.0)
        except DeviceError as e:
            raise DeviceError(f"NINA guider start failed: {self._fail_reason(str(e))}")
        state = ""
        for _ in range(120):
            info = await self.client.get("/equipment/guider/info")
            state = str(pick(info, "State", default=""))
            if state.lower().startswith("guid"):
                break
            await asyncio.sleep(1.0)
        else:
            # Never reached the guiding state — report why instead of pretending
            # it started (prior code silently set _guiding=True here).
            raise DeviceError(
                f"NINA guider did not start (state: {state or 'unknown'}); "
                "check that PHD2 has a star selected and is calibrated")
        self._guiding = True
        self._begin_session()
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_graph())
        bus.log("info", "NINA guider started", "guide")

    def _fail_reason(self, raw: str) -> str:
        """Best-effort human reason for a guide-start failure, robust to NINA
        returning an empty Error string."""
        raw = (raw or "").strip()
        if raw and raw.lower() not in ("nina error on /equipment/guider/start",):
            return raw
        return ("NINA's reason is not quoted (its log has it) — is PHD2 "
                "connected with a guide star selected?")

    async def stop_guiding(self) -> None:
        try:
            await self.client.get("/equipment/guider/stop")
        finally:
            self._guiding = False
            bus.publish("guide", **self.stats().__dict__)

    async def is_active(self) -> bool:
        try:
            info = await self.client.get("/equipment/guider/info")
            return str(pick(info, "State", default="")).lower().startswith("guid")
        except DeviceError:
            return self._guiding

    #: In NINA mode the actual guider IS PHD2 on the bridge host, and PHD2 can
    #: flip its calibration for a meridian flip (review 7d) — so advertise the
    #: capability and reach PHD2 directly to perform it.
    can_flip_calibration = True

    async def flip_calibration(self) -> bool:
        """Flip the guider's calibration for the far side of the pier (review 7d).

        NINA's Advanced API does not expose a guider calibration-flip endpoint,
        but in NINA mode the guider IS PHD2 running on the same bridge host — so
        we reach PHD2's JSON event server directly at ``<bridge-host>:4400`` for a
        single ``flip_calibration`` RPC, exactly as ``guide_frame`` reaches it for
        a star image. Short-lived connection (open -> request -> close).

        Returns True on success. Any failure (no PHD2, no usable calibration,
        unreachable port) is a logged NO-OP returning False (never raises) so the
        meridian flip still completes — guiding then re-calibrates on restart."""
        host = getattr(self.client, "host", None)
        if not host:
            bus.log("warning", "no PHD2 host known; cannot flip guider calibration; "
                    "will rely on a fresh calibration after the flip", "guide")
            return False
        reader = writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, 4400), timeout=3)
            req = {"method": "flip_calibration", "id": 1}
            writer.write((json.dumps(req) + "\r\n").encode())
            await writer.drain()
            # Read newline-delimited JSON until our id replies (skip async events).
            deadline = asyncio.get_running_loop().time() + 30
            while asyncio.get_running_loop().time() < deadline:
                line = await asyncio.wait_for(reader.readline(), timeout=30)
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("id") == 1:
                    if "error" in msg:
                        bus.log("warning",
                                "PHD2 flip_calibration failed "
                                f"({msg['error'].get('message', 'error')}); will rely "
                                "on a fresh calibration after the flip", "guide")
                        return False
                    bus.log("info",
                            "PHD2 calibration flipped for the meridian flip", "guide")
                    return True
            bus.log("warning", "PHD2 flip_calibration did not reply; will rely on a "
                    "fresh calibration after the flip", "guide")
            return False
        except Exception as e:
            bus.log("warning", f"PHD2 flip_calibration failed ({e}); will rely on a "
                    "fresh calibration after the flip", "guide")
            return False
        finally:
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass

    async def dither(self, pixels: float = 3.0, settle=None) -> None:
        # NINA runs its own dither+settle (the plugin exposes no settle knobs on
        # this endpoint), so settle overrides are accepted but not forwarded (UX-24).
        await self.client.get("/equipment/guider/dither", timeout=180.0)
        await asyncio.sleep(2.0)  # NINA performs its own settle

    async def _poll_graph(self) -> None:
        while self._guiding and self.connected:
            try:
                g = await self.client.get("/equipment/guider/graph") or {}
                self._absorb_steps(
                    pick(g, "GuideSteps", "Steps", default=[]) or [])
                bus.publish("guide", **self.stats().__dict__)
            except Exception:
                pass
            await asyncio.sleep(1.5)

    def _begin_session(self) -> None:
        """A guiding session begins: nothing seen yet, the warning armed."""
        self._seen_at = time.time()
        self._keys = []
        self._unaligned = 0
        self._warned = False
        self._newest_first = False

    def _absorb_steps(self, steps: list) -> None:
        """Fold one poll's window into ``_recent``, stamping each step once.

        NINA's graph is a rolling window (its own history setting) whose steps carry no time
        of their own (the ``Id`` is a position in the window, not an identity).
        The new window is the old one shifted, so the steps already seen are
        found by the overlap of the two sequences and keep their stamp; only
        the steps outside the overlap arrived since the last poll and take this
        poll's time. NINA's documentation does not say which end is newest, so
        both are handled: the new steps are the new window's tail (oldest
        first) or its head (newest first), and ``_recent`` keeps the order NINA
        sent.

        A step that cannot be dated (the first poll, a restarted guider, more
        than a window passed, a window that lines up in neither direction) is
        stamped with ``_seen_at``, the last DATABLE look: an overlapping poll,
        an empty window (the steps after it are later), or the start of
        guiding. A poll that cannot be dated leaves it where it was. While
        windows do not line up every step therefore carries that time, and an
        exposure that began after it reads the guider as silent, the safe
        reading (#1283)."""
        now = time.time()
        keys: list[tuple[float, float]] = []
        for s in steps:
            ra = pick(s, "RADistanceRawDisplay", "RADistanceRaw",
                      "RADistanceArcsec", "RADistance", default=0) or 0
            dec = pick(s, "DECDistanceRawDisplay", "DECDistanceRaw",
                       "DECDistanceArcsec", "DECDistance", default=0) or 0
            keys.append((float(ra), float(dec)))
        old_keys = self._keys
        shared, newest_first = self._overlap(keys)
        if shared and keys != old_keys:
            # Direction is learned only from a window that moved: an unchanged
            # one is matched forward first and says nothing about it.
            self._newest_first = newest_first

        def fresh(ks, t):
            return [{"t": t, "ra": round(ra * self._pixel_scale, 3),
                     "dec": round(dec * self._pixel_scale, 3)}
                    for ra, dec in ks]

        if shared:
            if newest_first:
                recent = (fresh(keys[:len(keys) - shared], now)
                          + self._recent[:shared])
            else:
                recent = (self._recent[len(self._recent) - shared:]
                          + fresh(keys[shared:], now))
            self._seen_at = now
            self._unaligned = 0
        else:
            recent = fresh(keys, self._seen_at)
            if not keys:
                self._seen_at = now
            elif old_keys:
                self._note_unaligned()
        self._recent = recent
        self._keys = keys

    def _note_unaligned(self) -> None:
        self._unaligned += 1
        if self._unaligned >= 3 and not self._warned:
            self._warned = True
            bus.log("warning",
                    "successive NINA guide graphs do not line up, so guide "
                    "steps cannot be dated and exposures will not be judged "
                    "on guiding until they do", "guide")

    def _overlap(self, keys: list[tuple[float, float]]
                 ) -> tuple[int, bool]:
        """How many steps the new window shares with the last one, and whether
        the new steps are at its head (newest first): ``(0, False)`` when they
        share less than a coincidence could explain (three steps, or the whole
        last window). The forward shift (old tail equals new head) is tried
        first, then the reverse (old head equals new tail), the longest run
        each way."""
        old = self._keys
        floor = max(min(len(old), 3), 1)
        longest = min(len(old), len(keys))
        for n in range(longest, floor - 1, -1):
            if old[len(old) - n:] == keys[:n]:
                return n, False
        for n in range(longest, floor - 1, -1):
            if old[:n] == keys[len(keys) - n:]:
                return n, True
        return 0, False

    def _newest(self, steps: list, n: int) -> list:
        """The newest ``n`` of ``steps``, in the order NINA sent: the head when
        the window was observed newest first, else the tail."""
        return steps[:n] if self._newest_first else steps[-n:]

    def stats(self) -> GuideStats:
        import math
        recent = self._newest(self._recent, 120)
        if recent:
            newest = self._newest(recent, 100)
            ras = [s["ra"] for s in newest]
            decs = [s["dec"] for s in newest]
            rms_ra = math.sqrt(sum(r * r for r in ras) / len(ras))
            rms_dec = math.sqrt(sum(d * d for d in decs) / len(decs))
        else:
            rms_ra = rms_dec = 0.0
        return GuideStats(
            guiding=self._guiding,
            rms_ra=round(rms_ra, 2), rms_dec=round(rms_dec, 2),
            rms_total=round(math.hypot(rms_ra, rms_dec), 2),
            snr=0.0, recent=recent,
            # UX-15: label px vs arcsec honestly — arcsec only when NINA actually
            # reported a PixelScale (mirrors native's image_scale_known gate); the
            # UI's `is_arcsec !== false` fallback can't save us since we publish the
            # field explicitly via stats().__dict__.
            is_arcsec=self._pixel_scale_known,
            image_scale=round(self._pixel_scale, 3) if self._pixel_scale_known else 0.0)

    async def guide_frame(self) -> bytes | None:
        """Guide-star thumbnail. NINA itself doesn't serve a raw star image over
        HTTP, but in NINA mode the guider IS PHD2 running on the same bridge
        host — so we reach PHD2's JSON event server directly at
        ``<bridge-host>:4400`` for one ``get_star_image`` RPC. Short-lived
        connection (open → request → close); isolated here so the rest of the
        NINA backend stays HTTP-only. Returns None (never raises) on any failure
        so the endpoint answers 404."""
        host = getattr(self.client, "host", None)
        if not host:
            return None
        reader = writer = None
        try:
            from ..guide.phd2 import star_image_to_png

            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, 4400), timeout=3)
            req = {"method": "get_star_image", "params": [15], "id": 1}
            writer.write((json.dumps(req) + "\r\n").encode())
            await writer.drain()
            # Read newline-delimited JSON until we see our id (skip async events).
            deadline = asyncio.get_running_loop().time() + 5
            while asyncio.get_running_loop().time() < deadline:
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                if not line:
                    return None
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get("id") == 1:
                    if "error" in msg:
                        return None
                    result = msg.get("result")
                    return star_image_to_png(result) if isinstance(result, dict) else None
            return None
        except Exception:
            return None
        finally:
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass


# ------------------------------------------------------------------ rig builder

_ROLE_CLASSES = {
    "camera": (NinaCamera, "/equipment/camera/info"),
    "telescope": (NinaTelescope, "/equipment/mount/info"),
    "focuser": (NinaFocuser, "/equipment/focuser/info"),
    "filterwheel": (NinaFilterWheel, "/equipment/filterwheel/info"),
    "switch": (NinaSwitch, "/equipment/switch/info"),
    "rotator": (NinaRotator, "/equipment/rotator/info"),
}


async def build_nina_rig(host: str, port: int = DEFAULT_PORT,
                         http: httpx.AsyncClient | None = None) -> dict:
    """Probe a NINA instance and build device objects for every role NINA
    reports as connected. Returns ``{client, devices: {role: dev}, guider}``."""
    client = NinaClient(host, port, http=http)
    # Fail fast with a clear error if NINA / the plugin isn't reachable.
    try:
        await client.get("/version")
    except DeviceError:
        raise
    except Exception as e:
        await client.close()
        raise DeviceError(f"cannot reach NINA at {host}:{port} — is the "
                          f"Advanced API plugin running? ({e})")

    devices: dict[str, Any] = {}
    for role, (cls, _path) in _ROLE_CLASSES.items():
        dev = cls(client, role)
        try:
            await dev.connect()
        except DeviceError:
            continue
        if dev.connected:
            devices[role] = dev

    guider: NinaGuider | None = NinaGuider(client)
    try:
        await guider.connect()
        if not guider.connected:
            guider = None
    except DeviceError:
        guider = None

    return {"client": client, "devices": devices, "guider": guider}


# -------------------------------------------------------------------- discovery

def _local_subnets() -> list[str]:
    """The /24 prefixes this machine is on (e.g. '192.168.250')."""
    ips: set[str] = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))           # no packets sent; just resolves the route
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    subnets = set()
    for ip in ips:
        if ip.startswith("127."):
            continue
        parts = ip.split(".")
        if len(parts) == 4:
            subnets.add(".".join(parts[:3]))
    return sorted(subnets)


async def _probe_version(client: httpx.AsyncClient, host: str, port: int) -> str | None:
    """Return the Advanced-API version if host:port speaks NINA, else None."""
    try:
        r = await client.get(f"http://{host}:{port}/v2/api/version")
        if r.status_code != 200:
            return None
        body = r.json()
        if body.get("Type") == "API" and body.get("Success"):
            return str(body.get("Response"))
    except Exception:
        return None
    return None


async def _detail(client: httpx.AsyncClient, host: str, port: int) -> dict:
    base = f"http://{host}:{port}/v2/api"
    out: dict[str, Any] = {"nina_version": None, "devices": {}}
    try:
        r = await client.get(f"{base}/version/nina")
        out["nina_version"] = r.json().get("Response")
    except Exception:
        pass
    role_paths = [("camera", "camera"), ("telescope", "mount"),
                  ("focuser", "focuser"), ("filterwheel", "filterwheel"),
                  ("guider", "guider"), ("rotator", "rotator")]
    for role, path in role_paths:
        try:
            r = await client.get(f"{base}/equipment/{path}/info")
            d = r.json().get("Response", {})
            if isinstance(d, dict) and d.get("Connected"):
                out["devices"][role] = pick(d, "Name", "DisplayName", default=role)
        except Exception:
            pass
    return out


async def discover_nina(port: int = DEFAULT_PORT, timeout: float = 0.6,
                        extra_hosts: list[str] | None = None) -> list[dict]:
    """Find NINA Advanced API instances on the local network.

    Sweeps this machine's own /24 subnet(s) plus any explicitly named hosts,
    probing ``<host>:<port>/v2/api/version`` concurrently. Connection-refused
    is fast, so only firewalled hosts cost the full timeout. Returns a list of
    ``{host, hostname, port, url, api_version, nina_version, devices}``.
    """
    candidates: list[str] = []
    for sub in _local_subnets():
        candidates += [f"{sub}.{i}" for i in range(1, 255)]
    for h in extra_hosts or []:
        # SSRF guard: an explicitly-named extra host is user-controlled, so
        # validate (bare hostname/IP, in-range port, resolves to a routable IP)
        # before probing it. The local-subnet sweep above is trusted LAN; this
        # only gates the user-supplied additions. A blocked/invalid host is
        # skipped (discovery is best-effort and must not 500 on one bad input).
        # Probe the addresses the guard APPROVED — resolving the name a second
        # time here would let an attacker's record answer public to the check and
        # 127.0.0.1 to the probe (DNS rebinding).
        try:
            candidates.extend(validate_scan_host(h, port))
        except (AlpacaScanError, OSError):
            pass
    candidates = list(dict.fromkeys(candidates))  # de-dupe, preserve order

    sem = asyncio.Semaphore(128)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async def guarded(ip: str):
            async with sem:
                ver = await _probe_version(client, ip, port)
                return (ip, ver) if ver else None

        probed = await asyncio.gather(*[guarded(ip) for ip in candidates])
        found = [p for p in probed if p]

        results = []
        for ip, api_version in found:
            detail = await _detail(client, ip, port)
            try:
                hostname = socket.gethostbyaddr(ip)[0]
            except OSError:
                hostname = None
            results.append({
                "host": ip, "hostname": hostname, "port": port,
                "url": f"http://{ip}:{port}", "api_version": api_version,
                **detail,
            })
    results.sort(key=lambda r: r["host"])
    return results
