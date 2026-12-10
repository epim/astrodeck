# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Last-known device state, so a power cut is DETECTABLE rather than guessed.

This module RECORDS; it never restores. Driving a focuser back to a remembered
number would be a guess about a device that has just told us it does not know
where it is — the recovery ladder measures instead (autofocus, plate solve).

Detecting the CONDITION rather than the CAUSE is deliberate. The alternative,
reading Windows' unexpected-shutdown event, answers a different question: it
would miss a yanked USB hub, a browned-out powered hub, or a device that reset
on its own while the PC stayed up. Comparing what a device reports against what
it last reported catches all of those, and ports to any OS. "What it last
reported" means the number on disk BEFORE this process started: the status poll
rewrites the file within seconds of connect, so anything comparing against the
live file is comparing the boot against itself.

There is deliberately NO pointing verdict. The AM5 is a harmonic drive with no
brake, so a heavy OTA can sag while the motors are unpowered, and the mount's
own encoders cannot report a shift that happened while it was off. Re-centering
is therefore unconditional, and a verdict about pointing would only ever be a
reason to skip a check that must never be skipped.
"""
from __future__ import annotations

import asyncio
import itertools
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ..persist import read_json_or, write_json_atomic

#: A tracked field rarely changes, but the status poll runs several times a
#: second. Coalesce so this is not rewriting the file continuously.
FINGERPRINT_WRITE_INTERVAL_S = 10.0

#: A write that takes longer than this announces itself. The disk cost of this
#: file was invisible for months because nothing ever timed it; on the rig it
#: reached 7 s because the write re-hardened the whole capture tree.
FINGERPRINT_SLOW_WRITE_S = 1.0

#: record() is no longer single-threaded: the status poll dispatches it with
#: asyncio.to_thread, and poll_status runs both from the status loop and from
#: the /api/status route, so two worker threads can enter at once.
#:
#: THE STATUS PATH NEVER WAITS ON THE DISK (#884). Moving the call to a worker
#: thread (#97) freed the event loop, not the request: with the write inside a
#: lock, every concurrent status call parked a default-executor worker on that
#: lock for as long as the write took, so status was slowest exactly when the
#: disk was, and the parked workers starved every other to_thread route. The
#: status poll now calls ``record_nowait``, which observes and claims the
#: write under locks held for assignments only, and hands the write to ONE
#: background writer thread. ``record`` is the same thing that waits for the
#: write itself; nothing on a request path may call it.
#:
#: THREE LOCKS. _state_lock and _write_lock are never held together and
#: neither is ever held across I/O. record takes _state_lock for the
#: observation, releases it, then takes _write_lock for the latch and the
#: hand-off. _io_lock is the third and the only one a write is held under.
#:
#: _state_lock guards ONLY the observation trio -- _known/_last_pos/_confirmed
#: -- wherever it is touched: _observe (with its one-time _ensure_boot read),
#: verdict's in-process branch, and vouch. Unlocked, a vouch carrying a
#: MEASURED position (an autofocus result) could be overwritten by a worker
#: mid-_observe holding a stale device reading; verdict would then answer
#: focus_trusted=False and the resume ladder would re-run a full autofocus
#: every ten minutes -- precisely the waste vouch exists to prevent. Held for
#: microseconds, which is why the loop may take it.
#:
#: IT DOES NOT COVER THE WRITE, and that is the point. MEASURED around a real
#: record(): a small already-private state directory holds 3.46 ms, 2000 files
#: already private 7.52 ms, and 2000 files NOT yet private 89.64 ms -- and the
#: rig is roughly 10x slower on this path. The case that decides it is the
#: first write of a process into a captures/ that is not yet protected: the
#: full propagating SetSecurityInfo, 7057 ms on the rig, reachable on a
#: first-ever boot, a fresh install, an upgrade from a pre-hardening release
#: or a restored capture tree. A verdict() or vouch() on the loop behind one
#: lock covering that write is a multi-second event-loop stall -- the class
#: this whole change exists to kill, and harder to see than the original,
#: because py-spy would show verdict waiting on a lock rather than the write.
_state_lock = threading.Lock()

#: The coalescing latch AND the hand-off to the writer (_pending and
#: _writer_alive), together and never apart: two callers must not both read
#: _last_write before either sets it. Held for a comparison and a few
#: assignments, NEVER across I/O, which is what lets the status path take it
#: while a write is stuck.
#:
#: The cost of the split from the write: another thread may advance _last_pos
#: between this call's _observe and the write, so the file can carry a reading
#: newer than the one this caller saw. Same device, newer number -- and the
#: written value was always "the latest reading", never "this call's argument"
#: (see the comment on the payload). Nothing downstream can tell the
#: difference, and nothing that can block indefinitely is held under it.
_write_lock = threading.Lock()

#: Serialises the disk write itself, so two atomic writes never interleave
#: over the same staging directory -- the thing the original single lock was
#: added for (#97). The writer thread holds it for a write; so does a ``record``
#: caller that waits for its own. ``record_nowait`` callers never take it, which
#: is the point of it being a lock of its own. Held across I/O, therefore never
#: taken together with _state_lock or _write_lock.
_io_lock = threading.Lock()

#: The write the next writer pass owes the disk: (path, fields) as staged by
#: ``_claim``, or None. LATEST WINS: a write still queued when the next one is
#: claimed is replaced, because the file holds one reading and the newer one is
#: the better number. Nothing is lost by it that the OBSERVATION has not already
#: kept -- that runs on every call, ahead of this (see ``_observe``). Guarded by
#: _write_lock.
_pending: tuple[Path, dict] | None = None
#: Whether a writer thread is running (or has been told to start), so a second
#: is never started. Guarded by _write_lock, and cleared by the writer under it
#: in the same critical section that finds _pending empty, so a write staged
#: just as the writer retires either is seen by it or finds the flag clear and
#: starts the next one.
_writer_alive: bool = False
#: Set while no writer is running and nothing is queued. ``wait_idle`` waits on
#: it. Changed only under _write_lock, with _writer_alive.
_idle = threading.Event()
_idle.set()

#: A slow write recorded by the worker thread, for the coroutine that
#: dispatched it to publish. NOT ``bus.log`` from inside ``record``:
#: ``EventBus.publish`` hands each event to ``asyncio.Queue.put_nowait``, which
#: sets futures and calls ``loop.call_soon`` -- loop-affine, not thread-safe,
#: and its night-log append does file I/O. Same rule, same reason, as the ZWO
#: pulse watchdog thread (``devices/backends/zwo_am5``): the thread records,
#: the loop says it.
#:
#: NO ABSOLUTE PATH IN THE MESSAGE. It goes to the bus, so it reaches the WS
#: stream, the /api/logs ring (CAP_VIEW_STATUS, the lowest capability) and the
#: durable night log. The owner ruling at the top of
#: ``tests/test_no_absolute_paths_externally.py`` is "no absolute filesystem
#: path leaves this process, for anybody", and CAPTURE_DIR names the
#: operator's Windows account. The elapsed time is the whole signal; the file
#: name is carried the way every other bus.log in this codebase carries one.
_slow_write_notice: str | None = None

#: Its own lock, so the read-then-clear in ``take_slow_write_notice`` is atomic
#: against the worker that sets it. A lock of its own rather than _io_lock, for
#: the same reason _state_lock is not _write_lock: the reader is the event
#: loop, and the notice is set from inside the write, so sharing that lock
#: would make the loop queue behind the write. Held for one assignment, never
#: across I/O.
#:
#: The only nesting anywhere in this module: ``_write`` acquires it while
#: holding _io_lock, and nothing acquires _io_lock while holding it.
#: _state_lock and _write_lock are never held together with either. One
#: direction, so no cycle.
_notice_lock = threading.Lock()

_PATH: Path | None = None
_last_write: float = 0.0

#: The file AS IT WAS WHEN THIS PROCESS STARTED, read once inside record()
#: before that record's own first write. Without it the record is destroyed by
#: the boot it exists to describe: the status poll writes the POST-restart
#: position within ~2 s of connect, so by the resume ladder's first tick the
#: file holds this boot's own reading and the comparison answers "trusted"
#: after a cut that moved nothing AND after one that moved everything. Same
#: read-before-write shape as zwo_usb._check_position_reference.
_boot: dict | None = None
_boot_loaded: bool = False
#: WHICH file the snapshot came from. A snapshot describes one state directory,
#: so if _path() ever resolves somewhere else the snapshot is about a different
#: file and is re-taken. In production the path never moves and this is a
#: no-op; it exists so this cached state cannot become the shared-state flake
#: _path() itself was uncached to kill — see its docstring.
_boot_path: Path | None = None

#: What the focuser is BELIEVED to hold, carried across every gap in
#: observation — a restart, a USB drop, a browned-out hub. Advances only while
#: the device has been watched continuously (see _observe): a move we saw
#: happen is a move, a number that appeared while we were not looking is not.
_known: int | None = None
#: The last position the device actually reported, so a disconnect writes the
#: remembered number forward rather than blanking it.
_last_pos: int | None = None
#: Whether the device has re-proved itself since the last gap.
_confirmed: bool = False

#: THE ORDER IN WHICH READINGS WERE TAKEN AND MEASUREMENTS WERE ADOPTED (#760).
#: ``vouch`` adopts a MEASURED position, and a status poll that read the
#: focuser BEFORE that measurement and reaches ``record`` AFTER it would put the
#: forgotten position back over it. Nothing said when a reading was taken, so
#: ``new_sample_stamp`` does: a poll takes one before it reads the device,
#: ``vouch`` takes one when it adopts, and a stamped reading older than the last
#: vouch is ignored.
#:
#: A COUNTER, NOT A CLOCK. ``time.monotonic`` on Windows reads GetTickCount64
#: and ticks every 15.625 ms, so a poll and a vouch inside one tick would tie,
#: and no choice of ``<`` or ``<=`` is right for a tie: one accepts the stale
#: reading, the other discards a fresh one. Two ``next`` calls on one counter
#: are strictly ordered, and the order is the only thing wanted here.
#:
#: Taken WITHOUT any lock, because the caller is the event loop and
#: ``_state_lock`` can be held across ``_ensure_boot``'s one-time file read; a
#: stamp that waited on a disk read would put that read on the loop.
#: ``itertools.count.__next__`` is a single C call and so atomic under the GIL.
_stamps = itertools.count(1)
#: The stamp ``vouch`` took when it last adopted a measurement, or None when it
#: never has. Guarded by ``_state_lock``, like the trio it qualifies.
_last_vouch_stamp: int | None = None


def new_sample_stamp() -> int:
    """A stamp to take BEFORE reading the device, to hand to ``record``.

    Taken before the read, not after, so a reading that straddles a vouch is
    counted as the older of the two. That errs the safe way: ignoring a good
    sample costs one status poll (the next samples again, and is newer), while
    accepting a stale one erases a measurement.
    """
    return next(_stamps)


def _now() -> float:
    return time.monotonic()


def _as_int(value: object) -> int | None:
    """Ints or nothing — a stepper count that will not coerce is not a count."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _path() -> Path:
    """Resolved on EVERY call, never cached.

    Caching it in the module global was order-dependent: whichever caller
    touched this first froze the path to the CAPTURE_DIR of that moment, so a
    later reader looked in a directory the writer had stopped using. It surfaced
    as two unrelated resume tests failing in the full suite while passing alone
    — the signature of shared state, and the same class of flake as reading the
    process-wide bus ring. A Path join costs nothing; correctness here is worth
    more than the microsecond.

    ``_PATH`` remains as a test override only.
    """
    if _PATH is not None:
        return _PATH
    from ..hub import CAPTURE_DIR
    return Path(CAPTURE_DIR) / "device_fingerprint.json"


@dataclass(frozen=True)
class Verdict:
    #: False when the focuser's live position disagrees with the record — the
    #: EAF forgets its position on power loss, so a mismatch means it lost count.
    focus_trusted: bool


def _ensure_boot() -> None:
    """Take the pre-boot snapshot once, before this process's first write.

    Read BEFORE that write because afterwards the file is our own post-restart
    reading, and comparing that to the device is comparing the device to
    itself. Loaded lazily rather than at import because _path() is resolved
    late on purpose — see its docstring.
    """
    global _boot, _boot_loaded, _boot_path, _known, _last_pos, _confirmed
    global _last_vouch_stamp
    path = _path()
    if _boot_loaded and path == _boot_path:
        return
    _boot = read_json_or(path, None)
    _boot_loaded = True
    _boot_path = path
    _known = _last_pos = (_as_int(_boot.get("focuser_position"))
                          if isinstance(_boot, dict) else None)
    _confirmed = False            # a restart IS a gap; nothing watched yet
    _last_vouch_stamp = None      # and no measurement of THIS state survives it


def _observe(focuser_position: int | None) -> None:
    """Track the focuser across gaps — on EVERY call, not once per write.

    Coalescing exists to spare the disk. Running this behind it would let a
    device that dropped and came back inside one 10 s window look continuous,
    which is precisely the event this module exists to catch.
    """
    global _known, _last_pos, _confirmed
    _ensure_boot()
    pos = _as_int(focuser_position)
    if pos is None:
        # Disconnected, or no focuser on this rig at all. Keep the number and
        # open a gap: whatever comes back has to prove it is the same device
        # holding the same count.
        _confirmed = False
        return
    if _confirmed:
        _known = pos              # watched the whole way: a real move
    elif _known is not None and pos == _known:
        _confirmed = True         # came back holding what it held
    # A first reading that DISAGREES leaves _known alone. It is the power-cut
    # tell, and nothing in here can re-establish it — only a measurement
    # (autofocus, plate solve) knows where the device really is.
    _last_pos = pos


def _stale(sample_stamp: int | None) -> bool:
    """Whether a reading was taken before the last ``vouch`` adopted a
    measurement. The caller holds ``_state_lock``.

    An UNSTAMPED reading is never stale: it is taken as of the moment it is
    observed, under the lock, so it can only be newer than any vouch that has
    already happened. That is every caller before #760, and it is why the lock
    still has to be right (see ``_state_lock``): the stamp covers a reading
    that was taken earlier and is delivered late, the lock covers one that is
    delivered while a vouch is in progress.
    """
    return (sample_stamp is not None and _last_vouch_stamp is not None
            and sample_stamp < _last_vouch_stamp)


def _claim(*, focuser_position: int | None, filter_slot: int | None,
           ra_hours: float | None, dec_deg: float | None,
           parked: bool | None, tracking: bool | None,
           sample_stamp: int | None) -> tuple[Path, dict] | None:
    """Observe the reading, then say whether this call owes the disk a write.

    Returns what to write (the path, resolved NOW so a test that has moved
    ``CAPTURE_DIR`` by the time the writer runs still lands where it pointed,
    and every field but the focuser position) or None when the interval has
    not elapsed. Touches no disk but ``_ensure_boot``'s one-time read, which
    only ``_state_lock`` is held across.

    ``sample_stamp`` (#760) is a ``new_sample_stamp()`` the caller took BEFORE
    it read the device. A reading older than the last ``vouch`` is ignored, in
    full: it is neither a move nor a gap, only a report of how things stood
    before a measurement. The write then carries the vouched position (it
    writes ``_last_pos``, never the argument), which is the better number.
    """
    global _last_write
    with _state_lock:
        if not _stale(sample_stamp):
            _observe(focuser_position)
    with _write_lock:
        now = _now()
        if _last_write and now - _last_write < FINGERPRINT_WRITE_INTERVAL_S:
            return None
        _last_write = now
    return _path(), {
        "filter_slot": filter_slot,
        "ra_hours": ra_hours,
        "dec_deg": dec_deg,
        "parked": parked,
        "tracking": tracking,
    }


def record(*, focuser_position: int | None, filter_slot: int | None,
           ra_hours: float | None, dec_deg: float | None,
           parked: bool | None, tracking: bool | None,
           sample_stamp: int | None = None) -> None:
    """Persist current device state, at most once per interval, and return
    once it is on disk.

    Written with the atomic writer so a power cut mid-write cannot leave a
    truncated file — the one failure that would make this module lie exactly
    when it matters. Swallows its own errors: bookkeeping must never break a run.

    NOT FOR A REQUEST PATH: the caller waits for the disk, and during a slow
    write that is every caller (#884). The status poll calls ``record_nowait``.
    This is for a caller that needs the file written before it goes on.

    Callable from any thread. See ``_state_lock`` for why the observation and
    the write take different locks, and why neither is ever held across the
    other. ``sample_stamp`` is explained on ``_claim``.
    """
    staged = _claim(focuser_position=focuser_position,
                    filter_slot=filter_slot, ra_hours=ra_hours,
                    dec_deg=dec_deg, parked=parked, tracking=tracking,
                    sample_stamp=sample_stamp)
    if staged is not None:
        _write(*staged)


def record_nowait(*, focuser_position: int | None, filter_slot: int | None,
                  ra_hours: float | None, dec_deg: float | None,
                  parked: bool | None, tracking: bool | None,
                  sample_stamp: int | None = None) -> None:
    """``record`` for a request path: observes now, writes later, never waits.

    The observation, the coalescing latch and the stale-sample check all run on
    THIS call, exactly as in ``record``; only the disk write is handed to the
    background writer. So a slow or stuck write costs the caller nothing, and
    a device that dropped off and came back while the writer was busy is still
    seen as having dropped off. The file lands within a writer pass of the
    claim, and carries the same six fields it always did.
    """
    staged = _claim(focuser_position=focuser_position,
                    filter_slot=filter_slot, ra_hours=ra_hours,
                    dec_deg=dec_deg, parked=parked, tracking=tracking,
                    sample_stamp=sample_stamp)
    if staged is not None:
        _submit(staged)


def _thread_clause() -> str:
    """Which thread ran the write that is being reported (#1297): the 2026-11-10
    log held eight multi-second warnings and could not say whether the loop had
    waited for them. A thread running an event loop is the loop's thread."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return "off the event loop"
    return "on the event loop"


def _write(path: Path, fields: dict) -> None:
    """Put one staged write on disk, timed. Swallows its own errors."""
    with _io_lock:
        try:
            started = time.monotonic()
            outcome = "took"
            try:
                payload = {
                    # _last_pos, not the argument: a focuser that has dropped
                    # off the bus reports None, and writing that would blank
                    # the one number the next boot has to compare against — an
                    # unrelated cable would make the power cut undetectable.
                    # Read outside _state_lock, so a concurrent caller's
                    # _observe may have advanced it since this call's own:
                    # the same device, a reading microseconds newer. See the
                    # note on _write_lock.
                    "focuser_position": _last_pos,
                    **fields,
                }
                # An unchanged file is not rewritten (#1447). A parked rig
                # reports the same six numbers all night, and each rewrite is
                # a temp file, an fsync of it and of the directory and a
                # rename: on the rig that is the disk cost that showed up
                # beside the event-loop stalls. The comparison is against
                # the file itself, never a remembered copy, so a file that was
                # deleted, truncated or replaced is written again.
                if read_json_or(path, None) == payload:
                    return
                write_json_atomic(path, payload, backup=False)
            except Exception:
                outcome = "failed after"
                raise
            finally:
                # IN THE FINALLY. Timed only on success, a 7 s propagating
                # SetSecurityInfo that then raised PrivatePermissionsError
                # would be swallowed in silence -- which is the invisibility
                # this self-report exists to end. Say so, every time it
                # happens: a bookkeeping write is meant to be free, and one
                # that is not has to be visible without a profiler attached to
                # the live server. Handed to the loop -- see
                # _slow_write_notice, and note what may NOT go in the text.
                elapsed = time.monotonic() - started
                if elapsed >= FINGERPRINT_SLOW_WRITE_S:
                    _set_slow_write_notice(
                        f"device fingerprint write {outcome} "
                        f"{elapsed:.1f}s ({path.name}), {_thread_clause()}"
                    )
        except Exception:  # noqa: BLE001 — telemetry must never break a run
            pass


def _submit(staged: tuple[Path, dict]) -> None:
    """Queue a claimed write for the background writer and return at once.

    Starts the writer when none is running. A write already queued is replaced
    (latest wins, see ``_pending``).
    """
    global _pending, _writer_alive
    with _write_lock:
        _pending = staged
        if _writer_alive:
            return
        _writer_alive = True
        _idle.clear()
    try:
        threading.Thread(target=_drain, name="fingerprint-writer",
                         daemon=True).start()
    except Exception:  # noqa: BLE001 — no thread to spare: say none is running
        # The queued write stays queued and the next claim tries again; a
        # flag left set here would mean no writer is ever started again.
        with _write_lock:
            _writer_alive = False
            _idle.set()


def _drain() -> None:
    """The writer thread: write what is queued until nothing is, then retire.

    The thread does not outlive its work, so an idle server holds none and a
    test never inherits one. It is a daemon: a write queued in the last
    seconds of a process is at most one coalescing interval behind a file that
    is replaced atomically, and a stuck disk must not hold the process open.
    """
    global _pending, _writer_alive
    while True:
        with _write_lock:
            staged, _pending = _pending, None
            if staged is None:
                _writer_alive = False
                _idle.set()
                return
        _write(*staged)


def wait_idle(timeout: float | None = None) -> bool:
    """Block until the background writer has nothing queued and nothing in
    flight; False if ``timeout`` passed first. For tests and for tear-down. The
    status path never calls it."""
    return _idle.wait(timeout)


def _set_slow_write_notice(notice: str) -> None:
    global _slow_write_notice
    with _notice_lock:
        _slow_write_notice = notice


def take_slow_write_notice() -> str | None:
    """Hand any pending slow-write warning to a caller ON THE LOOP THREAD.

    Called once per dispatch by whoever ran :func:`record` off the loop; the
    bus publish has to happen there rather than in the worker. See
    ``_slow_write_notice``. The read-and-clear is atomic against the worker
    that sets it, so one slow write is announced exactly once.
    """
    global _slow_write_notice
    with _notice_lock:
        notice, _slow_write_notice = _slow_write_notice, None
    return notice


def _judge(known: object, focuser_position: int | None) -> Verdict:
    # EXACT match. The EAF is a stepper reporting integers, so any difference at
    # all means it lost count; there is no meaningful tolerance to allow.
    try:
        trusted = (known is not None and focuser_position is not None
                   and int(known) == int(focuser_position))
    except (TypeError, ValueError):
        trusted = False
    return Verdict(focus_trusted=bool(trusted))


def verdict(*, focuser_position: int | None) -> Verdict:
    """Compare live device state against the record.

    An absent or unreadable file trusts NOTHING. That is a first-ever boot or a
    wiped state directory, and distrust costs only an autofocus, while misplaced
    trust costs a night of blurred frames.

    The basis is the PRE-BOOT number (_known), not the live file, once anything
    has recorded in this process — the recorder overwrites the file with this
    boot's own reading long before the resume ladder's first tick. The file is
    still read when nothing has recorded yet: that is the un-restarted case,
    where the file has not been touched since the last process wrote it.

    Reads the in-process trio under ``_state_lock``, because a worker thread
    can be inside ``_observe`` mutating it. The lock does NOT cover the disk
    read: that would put the loop behind whatever the file system is doing.

    THE DECISION IS RE-TAKEN AFTER THE READ, not before it. Deciding "nothing
    has recorded in this process, so read the file", releasing, and then
    reading leaves a window in which a worker's ``record`` can complete both
    ``_ensure_boot`` and its ``os.replace``. The file read back is then one
    this boot has just written, and the comparison is the device against
    itself: focus_trusted=True after a power cut that moved the focuser, the
    ladder skips the autofocus, and the night is soft. That is the exact
    "comparing the boot against itself" hazard the ``_boot`` snapshot exists
    to prevent, and it is the dangerous direction -- misplaced trust, not a
    wasted autofocus. So the file is read speculatively and thrown away if the
    snapshot has appeared in the meantime.
    """
    path = _path()
    with _state_lock:
        if _boot_loaded and path == _boot_path:
            return _judge(_known, focuser_position)
    raw = read_json_or(path, None)
    with _state_lock:
        if _boot_loaded and path == _boot_path:
            # A worker recorded while we were reading; that file is now this
            # boot's own output. The snapshot is the only honest basis left.
            return _judge(_known, focuser_position)
        if not isinstance(raw, dict):
            return Verdict(focus_trusted=False)
        return _judge(raw.get("focuser_position"), focuser_position)


def vouch(*, focuser_position: int | None) -> None:
    """Adopt a MEASURED position as the trusted reference.

    Nothing else in this module can re-establish trust once a gap has opened,
    and that is correct: a number the device reports after a power cut is a
    default, not a measurement. But an autofocus IS a measurement, and the
    recovery ladder runs one precisely because the fingerprint said the focuser
    had lost count. Without a way to say so, a ladder that autofocuses and then
    refuses at the plate solve re-runs the whole autofocus on every ten-minute
    retry — minutes of mount time and focuser travel per tick, under exactly
    the cloudy conditions that cause the retries.

    Only a caller that has just MEASURED may call this. The status poll must
    not: it reads what the device claims, which is the thing being doubted.

    Under ``_state_lock`` for the whole adoption. A worker thread inside
    ``_observe`` writes the same trio, and with ``_confirmed`` true it assigns
    the device's LIVE reading to ``_known``; interleaved, that reading lands
    after the measurement and silently replaces it. ``_ensure_boot`` is inside
    the lock too, because it writes the trio as well.
    """
    global _known, _last_pos, _confirmed, _last_vouch_stamp
    pos = _as_int(focuser_position)
    if pos is None:
        return
    with _state_lock:
        _ensure_boot()    # never let this be the read that skips the snapshot
        _known = _last_pos = pos
        _confirmed = True
        # AFTER the snapshot, which clears it, and inside the lock the stale
        # check reads it under: any stamped reading taken before this line is
        # older than the measurement and will be ignored (#760).
        _last_vouch_stamp = next(_stamps)


def reset_for_tests() -> None:
    """Drop the coalescing latch AND the boot snapshot: a test's first record()
    writes, and re-reads the file as a fresh process would.

    The snapshot has to be here or every test after the first in a worker
    inherits the previous one's — trust it never established, showing up only as
    an order-dependent flake. It is also how a test SIMULATES a restart: the
    file survives, the process state does not.

    Lets the background writer finish first (bounded: a writer a test left
    stuck must not hang the suite), so a write the last test handed it cannot
    land after this reset and report a slow-write notice into the next test.
    """
    global _last_write, _boot, _boot_loaded, _boot_path, _slow_write_notice
    global _known, _last_pos, _confirmed, _last_vouch_stamp, _pending
    _idle.wait(10.0)
    with _write_lock:
        _pending = None
    _last_write = 0.0
    _slow_write_notice = None
    _last_vouch_stamp = None      # the counter itself keeps counting: stamps stay ordered
    _boot = None
    _boot_loaded = False
    _boot_path = None
    _known = None
    _last_pos = None
    _confirmed = False
