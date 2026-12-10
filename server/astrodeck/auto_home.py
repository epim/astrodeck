# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Home by itself when the mount does not know where it points (#1464, item 5).

After a power loss the AM5 reports home wherever the tube is, and the driver
latches the position unknown. Until #1464 the resume ladder and the sun watch
HELD in that state and waited for a person at the scope. The owner ruled that
needing a person there is a defect (2026-12-09): the mount has its own home
sensor, and ``find_home`` sends its own go-home (``:hC#``), which ends on
``H`` in the status word and clears the latch on the mount's own evidence
(PR #1466).

So the two paths that used to hold ask this module first. It is the ONE place
that decides whether to home, so the rules cannot drift between them:

- ONLY the mount's own go-home. Never a goto, a slew or a park: those are aimed
  from the position nobody knows. ``find_home`` is not aimed from it.
- ONCE PER EPISODE. An episode is one stretch with the position latch set. A
  home that fails or times out is not repeated; the caller holds as it always
  did, with "automatic Home failed" added to its words. The episode ends the
  first time any caller sees the position known again.
- BOUNDED. ``AUTO_HOME_TIMEOUT_S`` is above the driver's own bound
  (``zwo_am5.HOME_WAIT_S``, which stops the mount with ``:Q#`` before it
  raises) and below the engine's park bound, so the driver's stop fires first.
- SWITCHABLE. ``safety.auto_home_when_position_unknown`` (default on). Off, the
  callers behave exactly as before this module existed.
- NEVER LOGS A POSITION. One warning each time it homes on its own, with the
  reason and, afterwards, the seconds it took.

The episode state is kept on the hub (``_auto_home_state``): the resume ladder
and the sun watch share it, so two paths seeing the same latch send one home.
"""
from __future__ import annotations

import asyncio
import logging
from typing import NamedTuple

from .config import config_store
from .devices.base import position_known_for_motion
from .events import bus

_log = logging.getLogger(__name__)

#: How long an automatic home may run before it is cancelled and counted as
#: failed. The AM5 driver bounds its own wait at 180 s and stops the mount
#: first (``HOME_WAIT_S``); the engine's park bound is 240 s. Measured: one home
#: from an arbitrary orientation took 25 s (2026-12-09).
AUTO_HOME_TIMEOUT_S = 200.0

#: The outcomes ``auto_home_if_position_unknown`` answers.
NOT_NEEDED = "not_needed"          # the position is known
DISABLED = "disabled"              # the setting is off
UNAVAILABLE = "unavailable"        # no mount, or one with no go-home
BUSY = "busy"                      # another path's home is in flight
HOMED = "homed"                    # this call homed it and the latch is clear
FAILED = "failed"                  # this call tried and it did not clear
FAILED_EARLIER = "failed_earlier"  # an earlier call this episode failed

#: The words a hold carries after a failed automatic home.
FAILED_WORDS = "Automatic Home failed."

#: The state values kept on the hub.
_RUNNING = "running"
_FAILED = "failed"


class AutoHomeResult(NamedTuple):
    outcome: str
    seconds: float | None = None

    @property
    def failed(self) -> bool:
        return self.outcome in (FAILED, FAILED_EARLIER)


def failed_suffix(result: AutoHomeResult | None) -> str:
    """`` Automatic Home failed.`` when the result says so, else ``""``."""
    return " " + FAILED_WORDS if result is not None and result.failed else ""


async def auto_home_if_position_unknown(hub, *, who: str, reason: str,
                                        cfg=None, clock=None
                                        ) -> AutoHomeResult:
    """Send the mount's own go-home once for this position-unknown episode.

    ``who`` names the path for the log ("auto-resume", "sun watch"); ``reason``
    is words, never a position. Never raises but for a cancel. See the module
    docstring for the rules."""
    tel = hub.devices.get("telescope") if getattr(hub, "devices", None) else None
    if tel is None:
        return AutoHomeResult(UNAVAILABLE)
    if position_known_for_motion(hub, tel):
        # THE EPISODE ENDS here, whoever sees it: the next latch is a new one.
        hub._auto_home_state = None
        return AutoHomeResult(NOT_NEEDED)
    if cfg is None:
        cfg = config_store.cfg()
    safety = getattr(cfg, "safety", None)
    if not getattr(safety, "auto_home_when_position_unknown", True):
        return AutoHomeResult(DISABLED)
    if not getattr(tel, "can_find_home", False) or not callable(
            getattr(tel, "find_home", None)):
        return AutoHomeResult(UNAVAILABLE)
    state = getattr(hub, "_auto_home_state", None)
    if state == _RUNNING:
        return AutoHomeResult(BUSY)
    if state == _FAILED:
        return AutoHomeResult(FAILED_EARLIER)

    # MARKED BEFORE IT RUNS, so a second path arriving while the home is in
    # flight does not send another, and a failure is not retried.
    hub._auto_home_state = _RUNNING
    loop = asyncio.get_running_loop()
    started = clock() if clock is not None else loop.time()
    name = getattr(tel, "name", "the mount")
    bus.log("warning",
            f"{who}: the mount's position is unknown ({reason}), so it is "
            f"homing on its own with the mount's go-home (:hC#), once "
            f"(safety.auto_home_when_position_unknown). {name}",
            "mount")
    problem = ""
    try:
        bump = getattr(hub, "bump_motion_epoch", None)
        if callable(bump):
            bump()
        lock = getattr(hub, "_motion_lock", None)
        if lock is not None:
            async with lock:
                await _home(hub, tel)
        else:
            await _home(hub, tel)
    except asyncio.CancelledError:
        hub._auto_home_state = None      # a stop is not a failed home
        raise
    except asyncio.TimeoutError:
        problem = f"it did not finish in {AUTO_HOME_TIMEOUT_S:.0f} s"
    except Exception as e:  # noqa: BLE001 - any failure is a hold
        _log.error("automatic home failed", exc_info=e)
        problem = f"{type(e).__name__}: {str(e)[:160]}"
    seconds = (clock() if clock is not None else loop.time()) - started
    if (not problem and position_known_for_motion(hub, tel)
            and getattr(tel, "home_confirmed", None) is not False):
        hub._auto_home_state = None      # the episode is over: success
        bus.log("info",
                f"{who}: automatic Home finished in {seconds:.0f} s on the "
                "mount's own home sensor; the position is known", "mount")
        return AutoHomeResult(HOMED, seconds)
    hub._auto_home_state = _FAILED
    bus.log("warning",
            f"{who}: automatic Home failed after {seconds:.0f} s "
            f"({problem or 'the mount did not report its home sensor'}); the "
            "position stays unknown and nothing will send it home again until "
            "it is known", "mount")
    return AutoHomeResult(FAILED, seconds)


async def _home(hub, tel) -> None:
    """The home itself, as ``POST /api/mount/home`` does it, bounded."""
    invalidate = getattr(hub, "invalidate_field_solve", None)
    if callable(invalidate):
        invalidate("the mount is homing")
    moved = getattr(hub, "note_pointing_moved", None)
    if callable(moved):
        moved()
    await asyncio.wait_for(tel.find_home(), AUTO_HOME_TIMEOUT_S)
