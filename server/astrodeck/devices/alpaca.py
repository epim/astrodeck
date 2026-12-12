# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""ASCOM Alpaca backend.

Speaks the Alpaca HTTP/REST device protocol — the open standard supported by
ZWO, Pegasus Astro, QHY, PrimaLuceLab and (via ASCOM Remote) every classic
ASCOM driver. Includes UDP discovery (port 32227) and the binary ImageBytes
protocol for fast image downloads with JSON fallback.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import socket
import struct
import time
from typing import Any

import httpx
import numpy as np

from .base import (
    Camera,
    CameraFrame,
    CoverCalibrator,
    CoverState,
    DeviceError,
    Dome,
    DomeShutterState,
    FilterWheel,
    Focuser,
    LinkSilence,
    PierSide,
    Rotator,
    SafetyMonitor,
    SetParkRefused,
    Switch,
    SwitchPort,
    Telescope,
    TRACKING_RATES,
    SyncRefused,
    SyncUnverified,
)
from ..events import bus
from .sync_verify import (
    SYNC_PARKED_REASON,
    SYNC_REFUSED_BY_DRIVER_REASON,
    SYNC_REPLY_ERROR,
    SYNC_UNVERIFIED_LINK_DURING,
    SYNC_UNVERIFIED_UNCLEAR,
    refused_message,
    refused_residual_deg,
    unverified_message,
    verify_sync,
)

DISCOVERY_PORT = 32227
DISCOVERY_MSG = b"alpacadiscovery1"

# A3 (final-branch-review tonight-risk #5): overall deadline for the
# AlpacaCamera.expose imageready poll = exposure_s + this margin. Guards a
# responsive-but-stuck camera (driver answers imageready=false forever) that
# would otherwise hang the guide loop indefinitely; expiry raises
# DeviceError("imageready timeout"), which the native guider's retry envelope
# then handles in guiding contexts (imaging surfaces the DeviceError path).
_IMAGEREADY_POLL_MARGIN_S = 30.0

# Home control (2026-07-30). ASCOM FindHome is asynchronous on most drivers, so
# the PUT returning proves nothing; we poll AtHome. Homing sweeps the full range
# on some mounts, hence a park-sized budget rather than a slew-sized one.
FIND_HOME_TIMEOUT_S = 180.0
FIND_HOME_POLL_S = 1.0

# --- focuser move completion ------------------------------------------------
# An absolute move succeeds when the drawtube REACHES the target, not when the
# device stops claiming to move: an idle motor reads not-moving on the first
# poll, so a move the driver silently refused is indistinguishable from one that
# finished. That mistake was found on the EAF (2026-07-31, refused every move
# past a mechanical stop and reported success every time) and again on the
# ASIAIR (audit finding #15); the same numbers are used here so the three cannot
# drift. ARRIVAL_TOLERANCE_STEPS matches zwo_usb.py and ui/src/lib/focusMove.ts.
FOCUS_POLL_S = 0.25
FOCUS_MOVE_TIMEOUT_S = 180.0
ARRIVAL_TOLERANCE_STEPS = 2

_client_id = 4242
_txn = 0


def _next_txn() -> int:
    global _txn
    _txn += 1
    return _txn


async def discover(timeout: float = 2.0) -> list[dict[str, Any]]:
    """Broadcast Alpaca discovery and return [{address, port, devices:[...]}]."""
    loop = asyncio.get_running_loop()
    found: dict[str, int] = {}

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
            try:
                port = json.loads(data.decode())["AlpacaPort"]
                found[addr[0]] = port
            except (ValueError, KeyError):
                pass

    transport, _ = await loop.create_datagram_endpoint(
        Proto, local_addr=("0.0.0.0", 0), allow_broadcast=True
    )
    try:
        for dest in ("255.255.255.255", "127.0.0.1"):
            try:
                transport.sendto(DISCOVERY_MSG, (dest, DISCOVERY_PORT))
            except OSError:
                pass
        await asyncio.sleep(timeout)
    finally:
        transport.close()

    servers = []
    async with httpx.AsyncClient(timeout=3.0) as http:
        for host, port in found.items():
            base = f"http://{host}:{port}"
            try:
                r = await http.get(f"{base}/management/v1/configureddevices")
                devices = r.json().get("Value", [])
            except Exception:
                devices = []
            servers.append({"address": host, "port": port, "devices": devices})
    return servers


class AlpacaScanError(DeviceError):
    """A manual Alpaca host/port scan failed in a differentiated way.

    ``kind`` is one of ``"unreachable" | "not_alpaca" | "timeout"`` so the UI
    can give a beginner who typo'd the IP a useful, specific message instead of
    a generic "network error".
    """

    def __init__(self, kind: str, msg: str):
        super().__init__(msg)
        self.kind = kind


class AlpacaReplyError(DeviceError):
    """An Alpaca server ANSWERED, and the answer was an error (#862):
    ``http_status`` != 200, or ``error_number`` (the body's ErrorNumber) != 0.

    A plain DeviceError subclass, so every existing catch is unchanged; it
    exists so a sync can tell "the driver said no" from "no answer came".
    ``http_status == 200 and error_number is None`` means the server answered
    with an error whose number cannot be read, which is NOT a known refusal.
    There is no -1 sentinel, so no "0x-1" can reach a log."""

    def __init__(self, message: str, *, http_status: int,
                 error_number: int | None):
        super().__init__(message)
        self.http_status = http_status
        self.error_number = error_number


def _error_number(raw: Any) -> int | None:
    """The body's ErrorNumber as an int, or None when it is not a number."""
    if isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _shown_error_number(number: int) -> str:
    """An ASCOM error number as a log line shows it: ``0x408`` for the
    positive ones (the spec's own spelling), plain decimal for the negative
    COM HRESULTs, which have no sensible hex."""
    return f"0x{number:X}" if number > 0 else f"{number}"


#: ASCOM InvalidWhileParked. NOT 0x400 (NotImplemented) for "does not support
#: sync": until #872 the comhost reported EVERY COM driver exception as 0x400,
#: so that mapping would have mislabeled a COM driver's "not tracking" or link
#: timeout. The comhost now maps each to its own number
#: (``comhost/server.py`` ``_alpaca_error_number``); the read-back still treats
#: any ErrorNumber as a refusal and singles out only this one.
_ASCOM_INVALID_WHILE_PARKED = 0x408

#: ASCOM NotConnected. The one answered error that says the device is NOT there:
#: the comhost answers it for a device that was never connected or that was
#: fault-evicted and rebuilt empty (#937), and a client reads it as "reconnect"
#: (#966).
_ASCOM_NOT_CONNECTED = 0x407


# A bare hostname only — no scheme, path, query, userinfo, or an embedded
# ``:port``. Labels are RFC-952/1123-ish. IP literals never reach this regex:
# ``validate_scan_host`` parses them with ``ipaddress`` first, so a bare IPv6
# literal IS accepted (and ``_authority`` brackets it) — only a BRACKETED one
# ``[::1]`` is rejected, since that is URL syntax rather than a host.
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$"
)


def _resolved_ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if a *resolved* IP is one an unauthenticated scan must never reach.

    Checking the resolved IP (not just the literal) is half of the DNS-rebinding
    defence — ``evil.com`` resolving to ``127.0.0.1`` / ``169.254.169.254`` is
    rejected here even though the literal looked public. The other half is that
    the caller must then DIAL the address this approved (see ``validate_scan_host``
    and ``query_server``); re-resolving the name would hand the attacker a second
    answer. ``169.254.0.0/16`` (link-local, incl. the cloud-metadata IP) is
    covered by ``is_link_local``.
    """
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _authority(host: str, port: int) -> str:
    """``host:port`` for a URL, bracketing an IPv6 literal as RFC 3986 requires.

    Without the brackets ``2606:4700::1111`` + port 11111 concatenates into
    ``2606:4700::1111:11111`` — a different (and unvalidated) address.
    """
    try:
        if ipaddress.ip_address(host).version == 6:
            return f"[{host}]:{port}"
    except ValueError:
        pass
    return f"{host}:{port}"


def validate_scan_host(host: str, port: int) -> list[str]:
    """Validate a user-supplied Alpaca/NINA scan target before any network I/O.

    Raises :class:`AlpacaScanError` (kind ``"invalid"``) if:

    - ``host`` is not a bare hostname/IP literal (blocks ``evil.com/x?``,
      ``user@host``, an embedded ``host:port``, schemes, IPv6 brackets);
    - ``port`` is not an integer in ``1..65535``;
    - the host **resolves** to a loopback/private/link-local/reserved/metadata
      address (the SSRF guard);

    or kind ``"unreachable"`` if the name does not resolve to anything usable.

    Returns the approved address literals, and the caller MUST connect to one of
    them rather than to ``host``. That is the DNS-rebinding half of the guard:
    resolving here and then letting the HTTP client resolve the name again gives
    an attacker-controlled record a second answer (public first, ``127.0.0.1``
    second) between the check and the connection. This is the single chokepoint
    shared by the Alpaca and NINA manual-scan entry points.
    """
    host = (host or "").strip()
    if not host:
        raise AlpacaScanError("invalid", "no host given")

    # Reject anything that is not a plain hostname/IPv4: catches user@, :port,
    # path/query, scheme, IPv6 brackets — all in one shot.
    try:
        ip_literal: ipaddress._BaseAddress | None = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None
    if ip_literal is None and not _HOSTNAME_RE.match(host):
        raise AlpacaScanError(
            "invalid", f"'{host}' is not a valid hostname or IP address")

    # Port must be a real, in-range integer (rejects non-numeric/oversized).
    try:
        port_i = int(port)
    except (TypeError, ValueError):
        raise AlpacaScanError("invalid", f"invalid port: {port!r}")
    if not (1 <= port_i <= 65535):
        raise AlpacaScanError("invalid", f"port out of range: {port_i}")

    # Resolve ONCE and reject the resolved IP(s). A literal IP resolves to
    # itself; a hostname is resolved via getaddrinfo. The survivors are returned
    # so the caller dials them — this lookup is the only one that ever happens.
    resolved: list[str] = []
    if ip_literal is not None:
        resolved = [str(ip_literal)]
    else:
        try:
            infos = socket.getaddrinfo(host, port_i, proto=socket.IPPROTO_TCP)
        except OSError:
            raise AlpacaScanError("unreachable", f"could not resolve host '{host}'")
        resolved = [info[4][0] for info in infos]

    approved: list[str] = []
    for addr in resolved:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            # Not an address we can reason about, so it was never really checked
            # — drop it rather than hand it back as approved.
            continue
        if _resolved_ip_blocked(ip):
            raise AlpacaScanError(
                "invalid",
                f"host '{host}' resolves to a blocked address ({addr}); "
                f"only routable LAN/Internet hosts may be scanned")
        if str(ip) not in approved:      # getaddrinfo repeats an address per family
            approved.append(str(ip))

    if not approved:
        raise AlpacaScanError("unreachable", f"could not resolve host '{host}'")
    return approved


async def query_server(host: str, port: int) -> dict:
    """Server-side fetch of an Alpaca server's configured devices.

    The browser cannot do this scan directly (CORS); the backend proxies it.
    Raises :class:`AlpacaScanError` with a differentiated ``kind`` so the UI can
    tell "wrong IP" from "right IP but not an Alpaca server".
    """
    # Dial the address the guard approved, NOT the name: putting `host` back in
    # the URL authority would let httpx resolve it a second time, which is the
    # whole DNS-rebinding window. The user's original host:port rides in the Host
    # header so a vhosted Alpaca server still answers, and redirects stay OFF
    # (httpx's default) — following one would re-dial an unvalidated target.
    addrs = validate_scan_host(host, port)
    url = f"http://{_authority(addrs[0], port)}/management/v1/configureddevices"
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.get(url, headers={"Host": _authority(host, port)})
    except httpx.TimeoutException:
        # Host reachable but the request (connect or read) timed out — distinct
        # from "can't connect at all"; the copy must not say "device is on?".
        raise AlpacaScanError("timeout", f"{host}:{port} did not respond in time")
    except (httpx.ConnectError, httpx.TransportError):
        raise AlpacaScanError(
            "unreachable",
            f"could not connect to {host}:{port} — check the IP, port and that "
            f"the device is on")
    if r.status_code != 200:
        # No upstream status in the message: this route is viewer-reachable, and
        # echoing 401-vs-404-vs-503 turns it into a port/host scan oracle (the
        # 502 handler in the API layer says it does not leak one — this is where
        # that promise is actually kept).
        raise AlpacaScanError(
            "not_alpaca", f"{host}:{port} answered but is not an Alpaca server")
    try:
        devices = r.json().get("Value", [])
    except ValueError:
        raise AlpacaScanError(
            "not_alpaca", f"{host}:{port} answered but did not return Alpaca JSON")
    return {"address": host, "port": port, "devices": devices}


class AlpacaConnection:
    """One Alpaca server endpoint; shared by its devices."""

    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.base = f"http://{host}:{port}/api/v1"
        self.http = httpx.AsyncClient(timeout=30.0)

    def repoint(self, port: int) -> None:
        """Send later requests to ``port`` on the same host. The server behind
        it moved (the managed comhost respawns on a new ephemeral port, #992);
        the devices sharing this connection follow, since they read their
        address from it."""
        self.port = port
        self.base = f"http://{self.host}:{port}/api/v1"

    async def get(self, dev_type: str, dev_num: int, method: str, **params: Any) -> Any:
        params |= {"ClientID": _client_id, "ClientTransactionID": _next_txn()}
        r = await self.http.get(f"{self.base}/{dev_type}/{dev_num}/{method}", params=params)
        return self._unwrap(r, f"{dev_type}/{dev_num}/{method}")

    async def put(self, dev_type: str, dev_num: int, method: str, **params: Any) -> Any:
        data = {k: v for k, v in params.items()}
        data |= {"ClientID": _client_id, "ClientTransactionID": _next_txn()}
        r = await self.http.put(f"{self.base}/{dev_type}/{dev_num}/{method}", data=data)
        return self._unwrap(r, f"{dev_type}/{dev_num}/{method}")

    @staticmethod
    def _unwrap(r: httpx.Response, route: str = "") -> Any:
        """The reply's ``Value``, or an :class:`AlpacaReplyError` that names
        the status, the route and the SIZE of the reply, never its words
        (#906). Both the HTTP body and the driver's ErrorMessage are text a
        driver wrote, and an ASCOM mount driver's error for a position read, a
        slew or the site write names the numbers it was asked about. At the
        home position the mount points at the pole, so that is a site oracle
        (#140, #166) in an exception text that reaches log lines and
        ``last_error``. The ASCOM error number is kept: it is the one part
        that can be looked up. Any device type is treated alike, because a
        roof or dome driver that checks the mount's park position quotes it
        too."""
        on = f" on {route}" if route else ""
        if r.status_code != 200:
            raise AlpacaReplyError(
                f"Alpaca HTTP {r.status_code}{on}: reply of "
                f"{len(r.content)} bytes not quoted",
                http_status=r.status_code, error_number=None)
        body = r.json()
        if body.get("ErrorNumber", 0) != 0:
            number = _error_number(body.get("ErrorNumber"))
            which = "" if number is None else f" {_shown_error_number(number)}"
            raise AlpacaReplyError(
                f"Alpaca error{which}{on}: the driver's message is not quoted",
                http_status=200, error_number=number)
        return body.get("Value")

    async def close(self) -> None:
        await self.http.aclose()


class _AlpacaDevice:
    """Mixin: shared connect/disconnect over the Alpaca 'connected' property."""

    dev_type: str
    backend = "alpaca"
    hardware = True

    def __init__(self, conn: AlpacaConnection, dev_num: int, name: str):
        self.conn = conn
        self.dev_num = dev_num
        self.name = name
        self.connected = False
        self.role = ""

    # connection identity — lets Profiles replay host:port + which device. Read
    # through the connection, not copied, so a device whose connection was
    # repointed (#992) does not go on reporting the address it used to have.
    @property
    def host(self) -> str:
        return self.conn.host

    @property
    def port(self) -> int:
        return self.conn.port

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": getattr(self, "kind", "device"),
            "connected": self.connected,
            "host": self.host,
            "port": self.port,
            "dev_type": self.dev_type,
            "dev_num": self.dev_num,
            "role": self.role,
            "backend": self.backend,
        }

    async def _get(self, method: str, **params: Any) -> Any:
        """The reply's value, MEASURING ``connected`` off what comes back, both
        ways: a transport failure (``_note_link_lost``) or a NotConnected
        answer (``_note_not_connected``) says the device is not there, and a
        good reply from a device whose link was lost (``_note_answered``) says
        it is back. Every other answered error leaves it alone."""
        try:
            value = await self.conn.get(self.dev_type, self.dev_num, method, **params)
        except AlpacaReplyError as e:
            self._heard()
            self._note_not_connected(e)
            raise
        except httpx.TransportError:
            self._note_link_lost()
            raise
        self._heard()
        self._note_answered(method)
        return value

    async def _put(self, method: str, **params: Any) -> Any:
        """As ``_get`` above, for PUT."""
        try:
            value = await self.conn.put(self.dev_type, self.dev_num, method, **params)
        except AlpacaReplyError as e:
            self._heard()
            self._note_not_connected(e)
            raise
        except httpx.TransportError:
            self._note_link_lost()
            raise
        self._heard()
        self._note_answered(method)
        return value

    #: True from a measured transport failure on a connected device until it is
    #: heard from again (``_note_answered``, ``probe_link``) or told to connect
    #: or disconnect. ``connected`` is False meanwhile, so the reconnect gate
    #: sees the drop; this says the device is IN DOUBT, not absent
    #: (``base.is_present``).
    link_lost: bool = False

    def _heard(self) -> None:
        """An answer came back (a refusal included). Only a camera keeps the
        silence clock (``AlpacaCamera``, #1385); every other device type marks
        a transport failure at once, as #989 ruled."""

    def _silence_bound_passed(self) -> bool:
        """Whether a transport failure may mark the device lost yet. Always,
        here; ``AlpacaCamera`` waits out its silence bound (#1385)."""
        return True

    def _note_link_lost(self) -> None:
        """``connected`` is MEASURED, not remembered (issue #16, every device
        type since #989).

        It used to be a pure memory of "the Connected=True PUT once
        succeeded", never touched again until an explicit ``disconnect()`` --
        so a device whose Alpaca server vanished mid-night still read
        'connected' to the reconnect gate
        (``sequence/engine.py._reconnect_gate``) forever, the same shape of
        bug ``zwo_am5.py`` fixed for the mount's serial link. Only the camera
        measured it until #989.

        Only a TRANSPORT failure (``httpx.TransportError`` -- no HTTP response
        came back at all) measures it false here. A ``DeviceError`` means the
        driver DID answer -- a non-200 status or an ASCOM ``ErrorNumber`` --
        and answering, even to refuse the call, is proof the device is still
        there; folding that in too would reconnect a device that is merely
        busy or was asked for something it declined. The one exception is
        NotConnected (0x407), which says the device is NOT there
        (``_note_not_connected``, #966).

        THE MEASUREMENT RUNS BOTH WAYS. An HTTP client has no link to reopen:
        a ReadTimeout on one slow call, or a server restarting for a minute,
        is over by the next request, and a flag that only ``connect()`` could
        put back made one blip a permanent 'no telescope connected' (the
        mount STOP route, the roof's never-crush guard and the safety poller
        all ask). So a device that was connected also records ``link_lost``,
        which ``_note_answered`` and ``probe_link`` clear, and which every
        consumer that must not mistake a blip for an absence reads
        (``base.is_present``). A device that was NOT connected (never
        connected, disconnected on purpose) records nothing: a failed read of
        it is no news, and nothing may later 'heal' a device the operator
        disconnected.

        A CAMERA waits out its silence bound first (``_silence_bound_passed``,
        #1385): a failure inside it only raises."""
        if not self._silence_bound_passed():
            return
        if self.connected:
            self.link_lost = True
        self.connected = False

    def _note_answered(self, method: str) -> None:
        """A good reply from a device whose link was lost proves it is back
        (the #16 rule read the other way: an answer proves the device is
        there). Not the ``connected`` property itself: that one is the
        question ``probe_link`` asks, and the VALUE of its answer decides,
        which a bare 'a reply came back' does not."""
        if self.link_lost and method.lower() != "connected":
            self.connected = True
            self.link_lost = False

    async def probe_link(self) -> bool:
        """Ask the server whether this device is connected, for a device whose
        link was lost. True, and ``connected`` restored, only on an answer of
        Connected=True. The hub runs this on its status cadence for every
        device in doubt (`Hub._kick_link_probes`), because a device that reads
        not-connected is not polled by anything else, so nothing would ever
        hear it come back.

        An answer of Connected=False, or NotConnected (0x407), says the server
        is up and the device is NOT connected there (a restarted server that
        lost its state): that is no longer a blip, so the doubt ends with
        ``connected`` still False and only ``connect()`` (the reconnect gate,
        an operator's reconnect) restores it. Any other failure leaves the
        doubt standing. Never raises."""
        if not self.link_lost:
            return self.connected
        try:
            up = await self.conn.get(self.dev_type, self.dev_num, "connected")
        except AlpacaReplyError as e:
            self._heard()
            self._note_not_connected(e)
            return False
        except Exception:      # noqa: BLE001 - still unreachable, or unreadable
            return False
        self._heard()
        if not self.link_lost:
            # disconnect() or connect() ran while the question was out: its
            # word stands, not this reply's.
            return self.connected
        if up is True:
            self.connected = True
            self.link_lost = False
            return True
        self.link_lost = False
        return False

    def _note_not_connected(self, exc: AlpacaReplyError) -> None:
        """A server that answers NotConnected (0x407) has told us the device is
        not there, so ``connected`` goes false and the reconnect gate sees it
        (#966). Every other answered error is still proof of presence (#16): a
        device that refuses one call is a device that is there.

        Without this, a comhost device that was fault-evicted (#937) kept
        reading 'connected' while every request answered 0x407, and was polled
        forever.

        Not a blip, so no ``link_lost``: the server is up and says the device
        is not connected there, and only ``connect()`` changes that."""
        if exc.error_number == _ASCOM_NOT_CONNECTED:
            self.connected = False
            self.link_lost = False

    async def connect(self) -> None:
        await self._put("connected", Connected=True)
        self.connected = True
        self.link_lost = False

    def _connected_after_probes(self) -> None:
        """For a ``connect()`` that goes on to run best-effort probes: raise if
        the link was lost while they ran. The probes swallow their own errors
        (a mount that lacks a property is business as usual), and a transport
        failure among them now measures ``connected`` false, so without this
        the connect returned normally for a device that read not connected
        and the hub registered it as connected (#989)."""
        if not self.connected:
            self.link_lost = False
            raise DeviceError(
                f"{self.name}: the Alpaca server stopped answering while the "
                f"device was connecting")

    async def disconnect(self) -> None:
        try:
            await self._put("connected", Connected=False)
        finally:
            self.connected = False
            self.link_lost = False


_SENSOR_TYPES = {0: None, 1: None, 2: "RGGB", 3: "CMYG", 4: "CMYG2", 5: "LRGB"}


class AlpacaCamera(LinkSilence, _AlpacaDevice, Camera):
    dev_type = "camera"

    #: driver-derived saturation ADU (MaxADU). None until proven; the clip mask
    #: stays disabled while it is unknown (live-preview spec finding #3).
    full_well: int | None = None
    #: whether ``coolerpower`` is readable (probed once at connect); drives the
    #: Monitor ThermometerBar power bar vs. on/off degrade (monitor spec §6.2).
    can_report_cooler_power: bool = False

    def __init__(self, conn: AlpacaConnection, dev_num: int, name: str):
        _AlpacaDevice.__init__(self, conn, dev_num, name)
        self._exposing = False
        self.full_well = None
        self.can_report_cooler_power = False

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        self.sensor_width = await self._get("cameraxsize")
        self.sensor_height = await self._get("cameraysize")
        self.pixel_size_um = await self._get("pixelsizex")
        try:
            self.max_gain = await self._get("gainmax")
        except DeviceError:
            self.max_gain = 0
        # ASCOM MaxBinX → the UI's bin ceiling (UX-27). Keep the base default
        # (4) if the driver doesn't report it or reports a nonsense <1.
        try:
            mb = int(await self._get("maxbinx"))
            if mb >= 1:
                self.max_bin = mb
        except (DeviceError, TypeError, ValueError):
            pass
        try:
            self.can_cool = await self._get("cansetccdtemperature")
        except DeviceError:
            self.can_cool = False
        try:
            self.bayer_pattern = _SENSOR_TYPES.get(await self._get("sensortype"))
        except DeviceError:
            self.bayer_pattern = None
        # MaxADU → full_well. Many CMOS deliver 12/14-bit in a 16-bit container,
        # so true saturation is well below 65535; reading it makes the clip mask
        # honest. A driver that doesn't expose it (or reports 0) leaves full_well
        # None → clip mask disabled, never a wrong "approximate" overlay.
        try:
            mx = await self._get("maxadu")
            self.full_well = int(mx) if mx and int(mx) > 0 else None
        except DeviceError:
            self.full_well = None
        # Probe coolerpower once so the Monitor can show a real power bar where
        # the camera supports it and degrade to ON/OFF where it doesn't.
        if self.can_cool:
            try:
                await self._get("coolerpower")
                self.can_report_cooler_power = True
            except DeviceError:
                self.can_report_cooler_power = False

    async def expose(self, seconds: float, gain: int, offset: int, binning: int = 1,
                     light: bool = True, save: bool = False,
                     target: str = "") -> CameraFrame:
        """One exposure; a transport failure leaves as ONE ``DeviceError``.

        ``_get``, ``_put`` and the image download measure ``connected`` false
        on a ``httpx.TransportError`` and re-raise it unchanged (their callers
        and tests rely on the raw type), but this is the boundary the sequence
        engine's in-exposure heal reads: it catches ``DeviceError`` and asks
        whether the camera now reads dropped (#16). A raw httpx error passed it
        and ended the run in the generic arm with the heal never asked (#1429).
        The words are the type's name and the camera's, never the driver's or
        the transport's text; the cause rides ``__cause__``."""
        self.exposure_in_flight_s = max(0.0, float(seconds or 0.0))
        try:
            return await self._expose(seconds, gain, offset, binning, light,
                                      save, target)
        except httpx.TransportError as e:
            raise DeviceError(
                f"{self.name}: the Alpaca server stopped answering during the "
                f"exposure ({type(e).__name__})") from e
        finally:
            self.exposure_in_flight_s = 0.0

    async def _expose(self, seconds: float, gain: int, offset: int, binning: int,
                      light: bool, save: bool, target: str) -> CameraFrame:
        if self.max_gain:
            await self._put("gain", Gain=gain)
        try:
            await self._put("offset", Offset=offset)
        except DeviceError:
            pass
        await self._put("binx", BinX=binning)
        await self._put("biny", BinY=binning)
        await self._put("numx", NumX=self.sensor_width // binning)
        await self._put("numy", NumY=self.sensor_height // binning)
        await self._put("startexposure", Duration=seconds, Light=light)
        self._exposing = True
        deadline = time.monotonic() + seconds + _IMAGEREADY_POLL_MARGIN_S
        try:
            while not await self._get("imageready"):
                if time.monotonic() > deadline:
                    await self._confirm_still_connected()
                    raise DeviceError("imageready timeout")
                await asyncio.sleep(min(0.5, max(0.1, seconds / 20)))
        except asyncio.CancelledError:
            await self.abort_exposure()
            raise
        finally:
            self._exposing = False
        data = await self._download_image()
        temp = await self.get_temperature()
        return CameraFrame(
            data=data, exposure_s=seconds, gain=gain, offset=offset,
            binning=binning, bayer_pattern=self.bayer_pattern,
            temperature_c=temp, timestamp=time.time(),
            # Alpaca returns raw linear sensor data; carry the probed MaxADU →
            # full_well so the clip/saturation overlay is honest (clip mask stays
            # disabled while full_well is None).
            full_well=self.full_well, data_is_linear=True,
        )

    async def _confirm_still_connected(self) -> None:
        """The camera answered HTTP but never said the image was ready (#1385):
        ask whether it still says it is connected."""
        try:
            up = await self._get("connected")
        except Exception:  # noqa: BLE001 - _get already measured a transport failure or NotConnected; any other refusal proves presence
            return
        if up is False:
            self.connected = False
            self.link_lost = False

    async def _download_image(self) -> np.ndarray:
        """Prefer the binary ImageBytes protocol; fall back to JSON arrays."""
        url = f"{self.conn.base}/camera/{self.dev_num}/imagearray"
        params = {"ClientID": _client_id, "ClientTransactionID": _next_txn()}
        # This read goes through the client directly, not through ``_get``, so
        # it measures ``connected`` itself (#989, #966, #990).
        try:
            r = await self.conn.http.get(
                url, params=params, headers={"Accept": "application/imagebytes"}
            )
        except httpx.TransportError:
            self._note_link_lost()
            raise
        self._heard()
        ctype = r.headers.get("content-type", "")
        # The JSON fallback is an ordinary Alpaca reply, so it is unwrapped like
        # one: a failure names the status, the route and the ASCOM error
        # number, never the driver's ErrorMessage (#926, the #906 rule). The
        # ImageBytes arm carries its error number in the header instead and
        # raises the same error type, so a NotConnected (0x407) is read alike
        # on both (#990).
        try:
            if "imagebytes" in ctype:
                return self._parse_imagebytes(r.content)
            value = self.conn._unwrap(r, f"camera/{self.dev_num}/imagearray")
        except AlpacaReplyError as e:
            self._note_not_connected(e)
            raise
        arr = np.array(value, dtype=np.int32)  # Alpaca arrays are [x][y]
        return np.clip(arr.T, 0, 65535).astype(np.uint16)

    @staticmethod
    def _parse_imagebytes(buf: bytes) -> np.ndarray:
        (meta_ver, err_no, _ctxn, _stxn, data_start, _img_type, tx_type,
         rank, dim1, dim2, dim3) = struct.unpack_from("<11i", buf, 0)
        if err_no != 0:
            # The header's number only: the message the spec puts after it is
            # a driver's text and is never read (#906). Typed, so the caller
            # can tell NotConnected from any other refusal (#990).
            raise AlpacaReplyError(
                f"ImageBytes error {_shown_error_number(err_no)}",
                http_status=200, error_number=err_no)
        dtypes = {1: np.int16, 2: np.int32, 3: np.float64, 4: np.float32,
                  6: np.uint8, 8: np.uint16, 9: np.uint32}
        dt = dtypes.get(tx_type)
        if dt is None or rank not in (2, 3):
            raise DeviceError(f"unsupported ImageBytes format (type={tx_type}, rank={rank})")
        arr = np.frombuffer(buf, dtype=dt, offset=data_start)
        # ImageBytes is the flat memory dump of the .NET row-major array
        # int[dim1, dim2(, dim3)] — the RIGHTMOST index varies fastest, so
        # buf[k] = pixel(x = k // dim2, y = k % dim2). C-order reshape gives
        # arr[x][y] (matching the JSON ImageArray convention).
        shape = (dim1, dim2) if rank == 2 else (dim1, dim2, dim3)
        arr = arr.reshape(shape, order="C")
        if rank == 3:
            arr = arr[:, :, 0]
        # Alpaca image arrays are [x][y]; transpose to row-major [y][x].
        arr = arr.T
        return np.clip(arr.astype(np.int32), 0, 65535).astype(np.uint16)

    async def abort_exposure(self) -> None:
        try:
            await self._put("abortexposure")
        except DeviceError:
            await self._put("stopexposure")

    async def set_cooler(self, on: bool, target_c: float | None = None) -> None:
        if target_c is not None:
            await self._put("setccdtemperature", SetCCDTemperature=target_c)
        await self._put("cooleron", CoolerOn=on)

    async def get_temperature(self) -> float | None:
        try:
            return await self._get("ccdtemperature")
        except DeviceError:
            return None

    async def get_cooler(self) -> dict | None:
        """``{on, power, target_c}`` for the Monitor thermal cell, or None when
        the camera has no cooler. ``power`` is None when the driver can't report
        it (``can_report_cooler_power`` was False at connect). ``at_target`` is
        computed by the hub against the shared ``COOLER_AT_TARGET_C``."""
        if not self.can_cool:
            return None
        try:
            on = bool(await self._get("cooleron"))
        except DeviceError:
            on = False
        power: float | None = None
        if self.can_report_cooler_power:
            try:
                power = float(await self._get("coolerpower"))
            except DeviceError:
                power = None
        target: float | None = None
        try:
            target = float(await self._get("setccdtemperature"))
        except DeviceError:
            target = None
        return {"on": on, "power": power, "target_c": target,
                "can_report_power": self.can_report_cooler_power}


_PULSE_DIRS = {"north": 0, "south": 1, "east": 2, "west": 3}

# --- single-axis rotation (TPPA clean arc, 2026-09-09) -----------------------
# ``Telescope.rotate_axis`` on an ASCOM/Alpaca mount is MoveAxis for a measured
# duration, so the numbers below are the ones that decide how far a stalled
# event loop can carry the telescope. A polar-alignment leg is ~12 degrees.
#
#: How long ONE rotation should ideally take. Short enough that the sky has not
#: moved much (the arc's altitude vetting prices a leg at ~45 s end to end) and
#: long enough that the start/stop round trips and the mount's own acceleration
#: ramp are a small fraction of it.
AXIS_ROTATION_TARGET_S = 12.0
#: Never drive an axis faster than this, whatever the driver offers. A goto may
#: use the mount's full slew rate because the mount decides when to stop; here
#: WE decide, off a clock, and the cost of one second of inattention is one
#: second times this. At 1 deg/s a badly-blocked loop is embarrassing; at the
#: 4 deg/s some drivers offer it is a cable wrap.
AXIS_ROTATION_MAX_RATE_DEG_S = 1.0
#: Below this, a 12 degree leg takes over four minutes, the field sets while it
#: runs, and the tracking correction stops being a rounding error. A driver
#: whose fastest MoveAxis rate is slower than this does not get the capability —
#: the goto path is better for it, and saying so is the honest answer.
AXIS_ROTATION_MIN_RATE_DEG_S = 0.05
#: Refuse the rotation when the timed move ran this many times longer than
#: intended. The stop always fires (it is in a ``finally``), so this is not a
#: runaway guard — it is a "the arc you just made is not the arc anything
#: downstream was told about" guard, and a refusal beats a measurement built on
#: a leg nobody planned.
AXIS_ROTATION_OVERRUN_FACTOR = 1.5

#: name (TRACKING_RATES) <-> ASCOM DriveRates enum (Sidereal=0/Lunar=1/Solar=2;
#: King=3 is out of scope -- YAGNI).
_TRACKING_RATE_ENUM = {"sidereal": 0, "lunar": 1, "solar": 2}
_TRACKING_RATE_NAME = {v: k for k, v in _TRACKING_RATE_ENUM.items()}


class AlpacaTelescope(_AlpacaDevice, Telescope):
    dev_type = "telescope"

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        # Probe DestinationSideOfPier ONCE at connect so the pier-collision
        # capability flag is set before the FIRST slew — the engine's pier guard
        # gates on the flag, so a lazy first-call probe would leave it inert on
        # slew #1. Best-effort: a mount that doesn't support the call (or any
        # transport error) leaves the flag False and stays correctly ungated.
        try:
            ra, dec = await self.get_position()
            await self.destination_pier_side(ra, dec)
        except Exception:
            pass
        # Probe CanPulseGuide ONCE at connect — same rationale as the pier
        # probe above: the native guider's start-gate (spec §4) checks the
        # flag before the FIRST pulse, so a lazy first-call probe would leave
        # it inert. Best-effort: a mount that doesn't support the property (or
        # any transport error) leaves the flag at its False default.
        try:
            self.can_pulse_guide = bool(await self._get("canpulseguide"))
        except Exception:
            pass
        # Probe TrackingRates ONCE at connect (multi-rate mount tracking,
        # 2026-07-21) -- same rationale as the two probes above. A mount that
        # only advertises Sidereal (or doesn't support the property at all)
        # leaves the flag at its False default and the UI's rate control
        # stays hidden; only a driver reporting BOTH lunar(1) and solar(2)
        # gets the capability.
        try:
            rates = await self._get("trackingrates")
            offered = {int(v) for v in (rates or [])}
            if {1, 2} <= offered:
                self.can_set_tracking_rate = True
        except Exception:
            pass

        # Probe CanFindHome ONCE at connect (Home control, 2026-07-30) — same
        # rationale as the probes above, and the same honesty rule: the UI only
        # offers Home when the mount says it can, so a scope with no home sensor
        # never shows a button that would 400.
        try:
            self.can_find_home = bool(await self._get("canfindhome"))
        except Exception:
            pass

        # Probe CanSetPark ONCE at connect (#1495), for the same reason: the
        # UI offers "Set park here" only for a mount that says it can.
        try:
            self.can_set_park = bool(await self._get("cansetpark"))
        except Exception:
            # A driver without CanSetPark, or any transport error, leaves the
            # flag False, so the control stays hidden.
            pass

        # Probe CanMoveAxis + AxisRates for the PRIMARY (RA) axis ONCE at
        # connect (TPPA clean arc, 2026-09-09) — same rationale again: the
        # polar-alignment driver picks its rotation mechanism before the first
        # leg, so a lazy probe would leave every mount on the goto path. Both
        # halves are required: a driver that says CanMoveAxis and offers no
        # usable rate cannot rotate an axis by a stated angle, and claiming it
        # can would send an alignment down a path that stalls.
        try:
            await self._probe_axis_rotation()
        except Exception:
            pass
        # Every probe above swallowed its own error; a link lost among them
        # is not a connect that worked (#989).
        self._connected_after_probes()

    async def get_position(self) -> tuple[float, float]:
        ra = await self._get("rightascension")
        dec = await self._get("declination")
        return ra, dec

    async def is_slewing(self) -> bool:
        return await self._get("slewing")

    async def slew(self, ra_hours: float, dec_deg: float) -> None:
        await self._put("slewtocoordinatesasync", RightAscension=ra_hours,
                        Declination=dec_deg)
        try:
            while await self._get("slewing"):
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            await self._put("abortslew")
            raise

    async def sync(self, ra_hours: float, dec_deg: float) -> None:
        """Sync, then READ THE POSITION BACK (#862, the #850 class).

        ``ErrorNumber == 0`` is the driver's word, not a measurement: a driver
        that answers success and does not move its position read as success,
        and the run imaged the wrong field. So the position is read back
        (``sync_verify.verify_sync``) and a sync it does not prove raises.

        Raises only ``SyncRefused`` or ``SyncUnverified``, never a plain
        ``DeviceError`` (the AM5's contract after #850): a plain one would go
        past ``hub.solve_and_sync`` to the "plate solve failed" arm and the
        no-light hold, for a solve that worked. A refusal is only what is
        POSITIVELY known to be one: an ASCOM ErrorNumber that is a number, or
        HTTP 4xx. Everything else is unverified, the conservative arm,
        because the resume ladder slews on a small refusal and holds on an
        unverified sync: no answer at all (a refused connection, a reset, a
        timeout), HTTP 5xx, a body that is not JSON, or an ErrorNumber that
        is not a number.

        The driver's ErrorMessage is NEVER logged or quoted (a driver may put
        the target in it); only the ASCOM error number is, in its own info
        line, as the one thing that can be looked up. Every raise is made
        outside the ``except`` block, so no transport text rides along in
        ``__context__``."""
        kind: str | None = None
        error_number: int | None = None
        try:
            await self._put("synctocoordinates", RightAscension=ra_hours,
                            Declination=dec_deg)
        except AlpacaReplyError as e:
            if e.error_number is not None or 400 <= e.http_status < 500:
                kind = "refused"
                error_number = e.error_number
            else:
                kind = "unclear"
        except (httpx.HTTPError, OSError):
            kind = "link"
        except (DeviceError, ValueError):
            kind = "unclear"
        except Exception:  # noqa: BLE001 - the contract: nothing else escapes
            # e.g. httpx's RuntimeError from a client a reconnect just closed,
            # or an AttributeError from ``_unwrap`` on a JSON body that is not
            # an object. CancelledError is a BaseException and still
            # propagates.
            kind = "unclear"
        if kind == "link":
            raise SyncUnverified(
                unverified_message(self.name, SYNC_UNVERIFIED_LINK_DURING),
                code="", reason=SYNC_UNVERIFIED_LINK_DURING)
        if kind == "unclear":
            raise SyncUnverified(
                unverified_message(self.name, SYNC_UNVERIFIED_UNCLEAR),
                code="", reason=SYNC_UNVERIFIED_UNCLEAR)
        if kind == "refused":
            reason = (SYNC_PARKED_REASON
                      if error_number == _ASCOM_INVALID_WHILE_PARKED
                      else SYNC_REFUSED_BY_DRIVER_REASON)
            if error_number is not None:
                shown = _shown_error_number(error_number)
                bus.log("info", f"{self.name}: the driver answered the sync "
                                f"with ASCOM error {shown}", "mount")
            residual = await refused_residual_deg(self.get_position,
                                                  ra_hours, dec_deg)
            raise SyncRefused(refused_message(self.name, reason, residual),
                              code=SYNC_REPLY_ERROR, reason=reason,
                              residual_deg=residual)
        # The frame is consistent by construction: the hub sent the sync in
        # the frame it chose (``to_mount_frame``), and ASCOM reports
        # RightAscension/Declination in the frame the driver was synced in.
        await verify_sync(self.name, self.get_position, ra_hours, dec_deg)

    async def set_tracking(self, on: bool) -> None:
        await self._put("tracking", Tracking=on)

    async def get_tracking(self) -> bool:
        return await self._get("tracking")

    async def set_tracking_rate(self, rate: str) -> None:
        if rate not in TRACKING_RATES:
            raise DeviceError(f"{self.name}: unknown tracking rate {rate!r}")
        await self._put("trackingrate", TrackingRate=_TRACKING_RATE_ENUM[rate])

    async def get_tracking_rate(self) -> str:
        value = await self._get("trackingrate")
        return _TRACKING_RATE_NAME.get(int(value), "sidereal")

    async def find_home(self) -> None:
        """ASCOM ``FindHome``. Asynchronous on most drivers, so poll ``AtHome``
        rather than trusting the PUT to have finished — a caller that returns
        early would report "homed" while the mount is still swinging."""
        await self._put("findhome")
        deadline = asyncio.get_running_loop().time() + FIND_HOME_TIMEOUT_S
        while True:
            if asyncio.get_running_loop().time() > deadline:
                raise DeviceError(
                    f"{self.name}: home did not complete within "
                    f"{FIND_HOME_TIMEOUT_S:.0f}s")
            await asyncio.sleep(FIND_HOME_POLL_S)
            try:
                if await self._get("athome"):
                    return
            except Exception:  # noqa: BLE001
                # A driver without AtHome cannot confirm; fall back to "not
                # slewing" so we still return rather than hanging to the cap.
                if not await self.is_slewing():
                    return

    async def set_park_here(self) -> dict:
        """ASCOM ``SetPark``: the driver stores the mount's current pose as
        its park position. Never commands motion by itself. Refused, with the
        reason, when the mount said at connect that it cannot, or while it is
        slewing or parked (a parked mount is already at its park pose)."""
        if not self.can_set_park:
            raise SetParkRefused(
                f"{self.name}: park position not set: the driver does not "
                "support SetPark",
                reason="the driver does not support SetPark")
        try:
            moving = bool(await self._get("slewing"))
            parked = bool(await self._get("atpark"))
        except Exception as exc:  # noqa: BLE001 - any read failure is a refusal
            raise SetParkRefused(
                f"{self.name}: park position not set: the mount's state "
                f"could not be read ({exc})",
                reason="the mount's state could not be read") from exc
        if moving:
            raise SetParkRefused(
                f"{self.name}: park position not set: the mount is slewing",
                reason="the mount is slewing; wait for it to stop")
        if parked:
            raise SetParkRefused(
                f"{self.name}: park position not set: the mount is parked, so "
                "it is already at its park pose",
                reason="the mount is parked; unpark it and move the tube to "
                       "where the park should be")
        await self._put("setpark")
        return {"status": "stored", "code": "",
                "message": "Park position stored by the mount's driver.",
                "tracking_stopped": False,
                "readback": {"raw": None, "parsed": None, "verified": False,
                             "note": "ASCOM offers no read-back of the stored "
                                     "park position"}}

    async def park_info(self) -> dict:
        """Read-only: what ASCOM can say about the park (no stored pose)."""
        try:
            parked = bool(await self._get("atpark"))
        except Exception:  # noqa: BLE001 - one field, not the call
            parked = None
        return {"can_set_park": bool(self.can_set_park), "parked": parked}

    async def park(self) -> None:
        await self._put("park")

    async def unpark(self) -> None:
        await self._put("unpark")

    async def is_parked(self) -> bool:
        return await self._get("atpark")

    async def move_axis(self, axis: str, rate_deg_s: float) -> None:
        await self._put("moveaxis", Axis=0 if axis == "ra" else 1, Rate=rate_deg_s)

    #: (min, max) MoveAxis rate this driver offers on the primary axis, in
    #: deg/s, once probed. None until ``_probe_axis_rotation`` has succeeded.
    _axis_rate_range: tuple[float, float] | None = None

    async def _probe_axis_rotation(self) -> None:
        """Decide, ONCE at connect, whether this mount can rotate one axis by a
        stated angle — and at what rate.

        Two ASCOM properties, and BOTH are needed. ``CanMoveAxis(0)`` says the
        driver accepts the call at all. ``AxisRates(0)`` says which rates it
        will actually honour: ASCOM's contract is that a rate inside one of the
        offered ranges is performed as asked, and a rate outside them is an
        error — so a driver that advertises MoveAxis but offers only, say,
        guide-speed rates cannot turn 12 degrees in any reasonable time, and
        claiming the capability for it would hand the polar driver a mechanism
        that takes four minutes a leg (see AXIS_ROTATION_MIN_RATE_DEG_S).

        Best-effort, like every other probe in this connect: any failure leaves
        ``can_rotate_axis`` False and the mount correctly on the goto path."""
        if not bool(await self._get("canmoveaxis", Axis=0)):
            return
        offered = await self._get("axisrates", Axis=0)
        best: tuple[float, float] | None = None
        for entry in offered or ():
            # Alpaca serialises an ASCOM Rate as {"Minimum": x, "Maximum": y};
            # be tolerant of a driver that lower-cases them.
            try:
                lo = float(entry.get("Minimum", entry.get("minimum")))
                hi = float(entry.get("Maximum", entry.get("maximum")))
            except (AttributeError, TypeError, ValueError):
                continue
            if hi <= 0.0:
                continue
            lo = max(lo, 0.0)
            if best is None or hi > best[1]:
                best = (lo, hi)
        if best is None or best[1] < AXIS_ROTATION_MIN_RATE_DEG_S:
            return
        self._axis_rate_range = best
        self.can_rotate_axis = True

    def _axis_rate_for(self, degrees: float) -> float:
        """The rate (deg/s, unsigned) to turn ``degrees`` at: aim for a move of
        AXIS_ROTATION_TARGET_S, then clamp into what the driver offers and into
        our own safety cap."""
        lo, hi = self._axis_rate_range or (0.0, AXIS_ROTATION_MAX_RATE_DEG_S)
        want = abs(degrees) / AXIS_ROTATION_TARGET_S
        return max(lo, min(want, hi, AXIS_ROTATION_MAX_RATE_DEG_S))

    async def rotate_axis(self, axis: str, degrees: float) -> float:
        """ASCOM ``MoveAxis`` at a chosen rate for a measured time, then stop.

        THE MECHANISM WAS CHOSEN OVER A GOTO, and the reason is in
        ``Telescope.rotate_axis``: a goto moves both axes through the mount's
        own model of the sky and lands with that model's error, which on
        2026-09-09 bent three polar-alignment arcs off their cone and produced
        359', 493' and 504' on a mount 33' out. MoveAxis is the only call in
        ASCOM that names a MECHANICAL axis and no sky coordinate, so it is the
        only one that cannot move the declination axis by accident.

        TRACKING STAYS ON, and the returned number is why. ASCOM defines
        MoveAxis as motion IN ADDITION to the tracking rate, so over an interval
        the RA axis turns (tracking + rate x time) and the extra turn — the part
        this returns — is exactly the quantity the equatorial-frame geometry
        downstream expects. Stopping tracking would make the caller responsible
        for the sky's own rotation between exposures, measured on a clock it
        does not own. See ``polar/native.py``'s
        ``_turn_the_guard_should_expect``.

        THE ELAPSED TIME IS MEASURED, NOT ASSUMED. ``asyncio.sleep(d)`` sleeps
        for AT LEAST d, and this event loop is regularly blocked for seconds by
        a synchronous frame readout — the GN-02 pulse-guide incident (rig
        2026-09-06) was +83, +128 and +35 arcsec of unwanted travel from exactly
        that, at a 250th of this rate. So the axis is stopped in a ``finally``
        whatever happens, the window is bracketed with the monotonic clock, and
        what comes back is rate x the time the axis was really running. A caller
        that grades an arc against an INTENTION would call a stalled leg a
        mount fault; graded against this, it is just a longer leg.

        The bracket is deliberately conservative: the clock starts after the
        start PUT returns and stops before the stop PUT is issued, so it
        understates by about one round trip at each end rather than overstating.

        A STOP DURING THE MOVE still works through the paths it always did:
        ``Telescope.stop`` zeroes both axes, the polar session's motion-epoch
        fence abandons the run, and cancelling this coroutine runs the
        ``finally``. The manual-slew deadman (``hub.note_move``) is NOT armed
        here and does not need to be — it exists for a touch-and-hold whose
        client vanished, and this move already carries its own stop."""
        if not self.can_rotate_axis:
            return await super().rotate_axis(axis, degrees)
        if axis not in ("ra", "dec"):
            raise DeviceError(f"{self.name}: unknown axis {axis!r}")
        ax = 0 if axis == "ra" else 1
        rate = self._axis_rate_for(degrees)
        if rate <= 0.0:
            raise DeviceError(
                f"{self.name}: no usable MoveAxis rate for a {degrees:+.2f}° "
                f"rotation")
        intended_s = abs(degrees) / rate
        sign = 1.0 if degrees >= 0.0 else -1.0
        loop = asyncio.get_running_loop()
        await self._put("moveaxis", Axis=ax, Rate=sign * rate)
        started = loop.time()
        stop_error: Exception | None = None
        try:
            await asyncio.sleep(intended_s)
        finally:
            elapsed = loop.time() - started
            try:
                await self._put("moveaxis", Axis=ax, Rate=0.0)
            except Exception as e:  # noqa: BLE001 - handled below, never masked
                stop_error = e
                # AbortSlew stops MoveAxis too, and a moving axis is worth a
                # second attempt down a different code path in the driver.
                try:
                    await self._put("abortslew")
                    stop_error = None
                except Exception:  # noqa: BLE001
                    pass
        if stop_error is not None:
            raise DeviceError(
                f"{self.name}: the {axis} axis was started for a "
                f"{degrees:+.2f}° rotation and the STOP failed "
                f"({stop_error}) — the axis may still be running. Stop the "
                f"mount and check where it is pointing before doing anything "
                f"else.") from stop_error
        if elapsed > intended_s * AXIS_ROTATION_OVERRUN_FACTOR:
            raise DeviceError(
                f"{self.name}: a {degrees:+.2f}° rotation of the {axis} axis "
                f"at {rate:.3f}°/s should have taken {intended_s:.1f}s and the "
                f"axis ran for {elapsed:.1f}s, so it turned about "
                f"{rate * elapsed:.2f}° instead. The axis has been stopped. "
                f"Something held this process up mid-move; nothing that plans "
                f"around the rotation can trust it.")
        return sign * rate * elapsed

    async def pulse_guide(self, direction: str, ms: int) -> None:
        await self._put("pulseguide", Direction=_PULSE_DIRS[direction], Duration=ms)

    async def guide_rates(self) -> tuple[float, float] | None:
        """Read ``GuideRateRightAscension``/``GuideRateDeclination`` (ASCOM
        deg/s at 1x guide speed). Mirrors ``pier_side``'s try/except: any
        driver that doesn't support the properties (or a transport error)
        yields None, and calibration falls back to advisories (dossier §17)."""
        try:
            ra = await self._get("guideraterightascension")
            dec = await self._get("guideratedeclination")
            return float(ra), float(dec)
        except (DeviceError, httpx.HTTPError, OSError):
            return None

    async def pier_side(self) -> PierSide:
        try:
            side = await self._get("sideofpier")
            return {0: PierSide.EAST, 1: PierSide.WEST}.get(side, PierSide.UNKNOWN)
        except DeviceError:
            return PierSide.UNKNOWN

    async def destination_pier_side(self, ra_hours: float, dec_deg: float) -> PierSide:
        """Probe the mount's ``DestinationSideOfPier`` for the pre-slew pier guard
        (Batch 4b). On the first successful probe set the capability flag True so
        the UI offers pier-limit enforcement; any failure (driver doesn't support
        the call, transport error) returns UNKNOWN and leaves the flag untouched."""
        try:
            side = await self._get("destinationsideofpier",
                                   RightAscension=ra_hours, Declination=dec_deg)
        except (DeviceError, httpx.HTTPError, OSError):
            return PierSide.UNKNOWN
        self.reports_destination_pier_side = True
        return {0: PierSide.EAST, 1: PierSide.WEST}.get(side, PierSide.UNKNOWN)

    async def stop(self) -> None:
        # Emergency stop: abort any slew AND zero both manual-motion axes, so a
        # mid-nudge STOP halts the mount rather than leaving an axis driving.
        #
        # F-A3 (DURABLE HALT): a failed abortslew must NOT skip the MoveAxis
        # zeroing — on real drivers AbortSlew alone does not reliably stop a
        # MoveAxis-driven manual slew, and the deadman fires precisely when the
        # network is flaky. Catch the httpx transport family (not just
        # DeviceError) around abortslew so we always still attempt the 0/0 zero.
        # Re-raise the original error afterward so the hub watchdog sees the
        # failure and RETRIES on its next tick rather than disarming.
        abort_err: Exception | None = None
        try:
            await self._put("abortslew")
        except (DeviceError, httpx.HTTPError, OSError) as e:
            abort_err = e
        try:
            await self.move_axis("ra", 0)
            await self.move_axis("dec", 0)
        except (DeviceError, httpx.HTTPError, OSError) as e:
            # Zeroing failed too — surface it so the watchdog retries.
            raise e if abort_err is None else abort_err
        if abort_err is not None:
            raise abort_err


class AlpacaFocuser(_AlpacaDevice, Focuser):
    dev_type = "focuser"

    #: ASCOM ``Absolute``. On a RELATIVE focuser ``Move(Position)`` is a step
    #: COUNT, not a destination, and ``Position`` may not be readable at all —
    #: so the arrival check below does not apply to one. Assumed True when the
    #: driver will not say: absolute is overwhelmingly the common case, and
    #: assuming relative would silently disable the check for everyone.
    absolute: bool = True

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        self.max_position = await self._get("maxstep")
        try:
            self.step_size_um = await self._get("stepsize")
        except DeviceError:
            self.step_size_um = None
        try:
            self.absolute = bool(await self._get("absolute"))
        except DeviceError:
            self.absolute = True

    async def get_position(self) -> int:
        return await self._get("position")

    async def _position_or_none(self) -> int | None:
        """Where the drawtube is, or None when this focuser cannot say.

        None is not a failure — it is the honest answer for a relative focuser,
        and for a driver whose ``Position`` read errors. The caller then has
        only absence-of-motion to go on and says so, rather than reading a
        missing number as position 0 and reporting a jam that is not there."""
        if not self.absolute:
            return None
        try:
            return int(await self._get("position"))
        except (DeviceError, TypeError, ValueError):
            return None

    async def move_to(self, position: int) -> None:
        """Absolute move; returns only once the drawtube has ARRIVED.

        This loop used to be ``while ismoving: sleep`` — no arrival test and no
        deadline. Both halves were wrong on real hardware: a driver that ignores
        the move reports not-moving immediately and this returned SUCCESS, and a
        driver that never clears ``IsMoving`` held the caller forever, which on
        the autofocus path means the sweep never ends and the night is over.
        The shape below is ``EafFocuser._move_to_locked``'s, which is the one
        that has been proven against a focuser that really did refuse to move.
        """
        target = int(position)
        start = await self._position_or_none()
        await self._put("move", Position=target)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FOCUS_MOVE_TIMEOUT_S
        last, idle_polls = start, 0
        try:
            while True:
                await asyncio.sleep(FOCUS_POLL_S)
                moving = bool(await self._get("ismoving"))
                pos = await self._position_or_none()
                if pos is None:
                    # Nothing to compare against: absence of motion is all the
                    # evidence this focuser can give.
                    if not moving:
                        return
                elif abs(pos - target) <= ARRIVAL_TOLERANCE_STEPS:
                    return                                   # actually arrived
                elif pos != last:
                    last, idle_polls = pos, 0                # making progress
                else:
                    # Not at the target and not advancing. Two polls of that
                    # with the device idle before it counts, so a slow motor
                    # start cannot cry wolf.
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
            # Halt on ANY abnormal exit (cancel / timeout / transport failure):
            # a driver that raises while the motor is still commanded leaves the
            # drawtube travelling with nobody waiting for it.
            try:
                await self._put("halt")
            except Exception:  # noqa: BLE001 — halt is best-effort
                pass
            raise

    async def halt(self) -> None:
        await self._put("halt")

    async def is_moving(self) -> bool:
        return bool(await self._get("ismoving"))

    async def get_temperature(self) -> float | None:
        try:
            return await self._get("temperature")
        except DeviceError:
            return None


class AlpacaRotator(_AlpacaDevice, Rotator):
    dev_type = "rotator"

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        try:
            self.can_reverse = bool(await self._get("canreverse"))
        except DeviceError:
            self.can_reverse = False

    async def get_mechanical_position(self) -> float:
        return float(await self._get("mechanicalposition"))

    async def is_moving(self) -> bool:
        return bool(await self._get("ismoving"))

    async def move_mechanical(self, mech_deg: float) -> None:
        await self._put("movemechanical", Position=float(mech_deg))
        waited = 0.0
        try:
            while await self._get("ismoving"):
                await asyncio.sleep(0.25)
                waited += 0.25
                if waited >= self.MOVE_TIMEOUT_S:
                    await self._put("halt")
                    raise DeviceError(
                        f"rotator move timed out after {self.MOVE_TIMEOUT_S:.0f}s")
        except asyncio.CancelledError:
            await self._put("halt")
            raise

    async def halt(self) -> None:
        await self._put("halt")

    async def get_reverse(self) -> bool:
        if not self.can_reverse:
            return False
        try:
            return bool(await self._get("reverse"))
        except DeviceError:
            return False

    async def set_reverse(self, value: bool) -> None:
        if not self.can_reverse:
            raise DeviceError("this rotator does not support reverse")
        await self._put("reverse", Reverse=bool(value))


class AlpacaFilterWheel(_AlpacaDevice, FilterWheel):
    dev_type = "filterwheel"

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        self.filter_names = await self._get("names")

    async def get_position(self) -> int:
        pos = await self._get("position")
        return max(0, pos)  # -1 means moving

    async def set_position(self, slot: int) -> None:
        await self._put("position", Position=int(slot))
        while await self._get("position") == -1:
            await asyncio.sleep(0.3)

    async def is_moving(self) -> bool:
        """ASCOM reports a turning wheel by returning ``Position == -1``
        (IFilterWheelV2 §Position) — the one wire fact that says "between
        slots".

        ``get_position`` above clamps that -1 to 0 so no caller ever sees a
        negative slot, and that clamp is precisely what hid the turn: mid-move
        the status poll read 0 and the Capture screen calmly named slot 1's
        filter. Read the RAW value here instead, so the sentinel survives.
        """
        return int(await self._get("position")) < 0


class AlpacaSwitch(_AlpacaDevice, Switch):
    dev_type = "switch"

    async def get_ports(self) -> list[SwitchPort]:
        n = await self._get("maxswitch")
        ports = []
        for i in range(n):
            name = await self._get("getswitchname", Id=i)
            can_write = await self._get("canwrite", Id=i)
            lo = await self._get("minswitchvalue", Id=i)
            hi = await self._get("maxswitchvalue", Id=i)
            value = await self._get("getswitchvalue", Id=i)
            ports.append(SwitchPort(
                id=i, name=name, can_write=can_write,
                is_boolean=(lo == 0 and hi == 1), value=value, min=lo, max=hi,
            ))
        return ports

    async def set_port(self, port_id: int, value: float) -> None:
        await self._put("setswitchvalue", Id=port_id, Value=value)


class AlpacaSafetyMonitor(_AlpacaDevice, SafetyMonitor):
    """ASCOM SafetyMonitor — a cloud/rain/roof sensor exposing a single
    ``IsSafe`` boolean (Batch 4b). The base ``reading()`` wraps this into a
    ``SafetyReading``; the hub polls it on its own cadence."""

    dev_type = "safetymonitor"

    async def is_safe(self) -> bool:
        return bool(await self._get("issafe"))


#: ASCOM ShutterState enum -> AstroDeck DomeShutterState (PRO-4). An out-of-range
#: or unreadable value degrades to UNKNOWN in ``shutter_state`` (a state read must
#: never raise).
_DOME_SHUTTER_STATE = {
    0: DomeShutterState.OPEN,
    1: DomeShutterState.CLOSED,
    2: DomeShutterState.OPENING,
    3: DomeShutterState.CLOSING,
    4: DomeShutterState.ERROR,
}


class AlpacaDome(_AlpacaDevice, Dome):
    """ASCOM IDomeV2 roll-off roof / dome — the observatory-close role (PRO-4).

    Mirrors ``AlpacaRotator`` (motion + halt) and ``AlpacaSafetyMonitor`` (a
    single tolerant state read): ``shutter_state`` NEVER raises out of the read,
    degrading any error/unreachable driver to ``UNKNOWN``. ``set_bound`` is
    gated on the probed ``CanSlave`` exactly like ``AlpacaRotator.set_reverse``.

    ``requires_park_before_close`` is intentionally LEFT at its fail-safe True
    default: ASCOM exposes no roof-through-mount geometry, so we must assume a
    close could crush an unparked OTA and let ``sequence/roof.close_observatory``
    enforce park-first. ``close_shutter`` does NOT itself park — the close-order
    guard owns that.
    """

    dev_type = "dome"

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        # Probe CanSlave ONCE at connect so set_bound is correctly gated before
        # the first call. THE URL SEGMENTS BELOW ARE ASCOM'S SPELLING, not
        # ours: `canslave` and `slaved` are the Alpaca wire names and renaming
        # them would talk to a device that does not exist. The do-not list
        # governs what WE call things.
        # Best-effort: a roll-off roof that cannot bind (or any
        # transport error) leaves the flag at its False default.
        try:
            self.can_bind = bool(await self._get("canslave"))
        except (DeviceError, httpx.HTTPError, OSError):
            self.can_bind = False
        self._connected_after_probes()

    async def shutter_state(self) -> DomeShutterState:
        # A state read must NEVER raise (dossier: like PierSide/CoverState): any
        # driver error, unreachable host, or non-numeric value -> UNKNOWN.
        try:
            raw = int(await self._get("shutterstatus"))
        except (DeviceError, httpx.HTTPError, OSError, TypeError, ValueError):
            return DomeShutterState.UNKNOWN
        return _DOME_SHUTTER_STATE.get(raw, DomeShutterState.UNKNOWN)

    async def open_shutter(self) -> None:
        await self._put("openshutter")

    async def close_shutter(self) -> None:
        # SAFETY: this does NOT park. sequence/roof.close_observatory owns the
        # park-first ordering (requires_park_before_close); here we only command
        # the shutter closed.
        await self._put("closeshutter")

    async def abort(self) -> None:
        await self._put("abortslew")

    async def get_bound(self) -> bool:
        try:
            return bool(await self._get("slaved"))
        except (DeviceError, httpx.HTTPError, OSError):
            return False

    async def set_bound(self, on: bool) -> None:
        if not self.can_bind:
            raise DeviceError(f"{self.name} cannot bind to the mount")
        await self._put("slaved", Slaved=bool(on))


#: ASCOM CoverStatus enum -> AstroDeck CoverState (PRO-5). Same integer order.
_COVER_STATE = {
    0: CoverState.NOT_PRESENT,
    1: CoverState.CLOSED,
    2: CoverState.MOVING,
    3: CoverState.OPEN,
    4: CoverState.UNKNOWN,
    5: CoverState.ERROR,
}

#: ASCOM CalibratorStatus enum -> AstroDeck calibrator-state string. NotReady(2)
#: and Unknown(4) both collapse to "unknown" (the panel is not settled/known).
_CALIBRATOR_STATE = {
    0: "not_present",
    1: "off",
    2: "unknown",
    3: "ready",
    4: "unknown",
    5: "error",
}


class AlpacaCoverCalibrator(_AlpacaDevice, CoverCalibrator):
    """ASCOM ICoverCalibratorV1 flat panel (+ optional motorized cover) — the
    F-F role (PRO-5).

    ``get_cover_state``/``get_calibrator_state`` are tolerant state reads that
    degrade to UNKNOWN/"unknown" rather than raising. ``calibrator_on`` clamps
    the requested level into ``0..max_brightness`` (both probed at connect), and
    ``close_cover`` is gated on the probed ``has_cover`` exactly like
    ``AlpacaRotator.set_reverse`` gates on ``can_reverse``.
    """

    dev_type = "covercalibrator"

    async def connect(self) -> None:
        await _AlpacaDevice.connect(self)
        # MaxBrightness -> clamp ceiling. Keep the base default (1, an on/off-only
        # panel) if the driver doesn't report it or reports a nonsense <1.
        try:
            mb = int(await self._get("maxbrightness"))
            if mb >= 1:
                self.max_brightness = mb
        except (DeviceError, httpx.HTTPError, OSError, TypeError, ValueError):
            pass
        # Derive has_cover: CoverState NotPresent(0) => no motorized cover, so the
        # cover methods correctly raise. Any error leaves has_cover at its False
        # default (fail-safe: don't command a cover we can't confirm).
        try:
            self.has_cover = int(await self._get("coverstate")) != 0
        except (DeviceError, httpx.HTTPError, OSError, TypeError, ValueError):
            self.has_cover = False
        self._connected_after_probes()

    async def get_brightness(self) -> int:
        return int(await self._get("brightness"))

    async def get_calibrator_state(self) -> str:
        try:
            raw = int(await self._get("calibratorstate"))
        except (DeviceError, httpx.HTTPError, OSError, TypeError, ValueError):
            return "unknown"
        return _CALIBRATOR_STATE.get(raw, "unknown")

    async def calibrator_on(self, brightness: int) -> None:
        level = max(0, min(self.max_brightness, int(brightness)))
        await self._put("calibratoron", Brightness=level)

    async def calibrator_off(self) -> None:
        await self._put("calibratoroff")

    async def get_cover_state(self) -> CoverState:
        try:
            raw = int(await self._get("coverstate"))
        except (DeviceError, httpx.HTTPError, OSError, TypeError, ValueError):
            return CoverState.UNKNOWN
        return _COVER_STATE.get(raw, CoverState.UNKNOWN)

    async def open_cover(self) -> None:
        await self._put("opencover")

    async def close_cover(self) -> None:
        if not self.has_cover:
            raise DeviceError(f"{self.name} has no cover")
        await self._put("closecover")


DEVICE_CLASSES = {
    "camera": AlpacaCamera,
    "telescope": AlpacaTelescope,
    "focuser": AlpacaFocuser,
    "rotator": AlpacaRotator,
    "filterwheel": AlpacaFilterWheel,
    "switch": AlpacaSwitch,
    "safetymonitor": AlpacaSafetyMonitor,
    "dome": AlpacaDome,
    "covercalibrator": AlpacaCoverCalibrator,
}


def make_device(host: str, port: int, dev_type: str, dev_num: int, name: str):
    cls = DEVICE_CLASSES.get(dev_type.lower())
    if cls is None:
        raise DeviceError(f"unsupported Alpaca device type: {dev_type}")
    return cls(AlpacaConnection(host, port), dev_num, name)
