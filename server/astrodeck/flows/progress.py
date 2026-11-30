# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""What a flow has banked and what it still owes (#189 S1 item 9, spec 8).

The pure half of ``GET /api/flows/{id}/progress``: per block, per panel and
per step, how many subs the flow's session has banked and how many are still
owed, plus how many of the session's frames sit on steps this flow no longer
has. The session is the one Run would continue or has just finished
(``SessionStore.current_for_flow``, #189 hardening A2); the route picks it,
and this module only counts it.
The card's state chip ("212/315 subs", spec 1.2), the modal's per-panel bars
and the CONTINUE button's copy are all read off this one answer, so every rule
here is a number an operator acts on:

* BLOCKS ARE THE COMPILE'S NODES. One entry per TARGET, one per POOL member,
  grouped by the compile's ``node_id``: the canvas card is what the operator
  looks at, and the card is a node.
* A PLAN TARGET IS FOUND BY ITS IDENTITY, never by its position in the list.
  ``to_plan`` drops an entry it cannot point at (a TARGET with no coordinates,
  a POOL member the catalogue does not know), so the plan's list is SHORTER
  than the compile's whenever that happens, and zipping the two hands every
  later block its neighbour's frames. Recomputing the id with the functions in
  ``identity`` that minted it cannot slide.
* A FRAME COUNTS THE WAY THE SESSION COUNTS. The ledger was counted by the
  session's FROZEN ``count_mode``; a new compile that asks for a different
  mode is a recount CONTINUE has to announce first (spec 5.9,
  ``accept_recount``), not one the card may show on its own. Banked is capped
  at the step's count, so what the blocks owe is ``Session.owed()`` whenever
  the session's plan is this plan.
* A FRAME ON A STEP NO PLAN STEP HAS IS ORPHANED. The ledger counts by step id
  alone (``Session.accepted_by_step``), and a step id changes with the recipe
  (#77), so a 120 s sub is never banked on the 180 s step that replaced it,
  however alike their filters. EVERY such frame is counted, accepted or not:
  the count mode decides what fills a quota, and an orphaned frame fills
  none. It is a file on disk the flow no longer has a step for, which is how
  CONTINUE's dropped-steps refusal counts it too
  (``continuation.plan_replace_report``). A SKIPPED PANEL'S FRAMES ARE NOT
  ORPHANED (S3, spec 5.9, 2.5): skipping is not a change of identity, so
  re-enabling the panel brings its step ids and its frames back. They are
  shown on the block's ``skipped`` entry for that panel instead, found by
  the frame's target id as ``plan_replace_report`` finds them.
* A MOSAIC'S PANELS ARE FOUND THROUGH ITS PLAN GROUP (S3, spec 3.3). The
  group's id is recomputed from the block's anchor with the functions
  ``to_plan`` minted it with (``identity.group_id`` over ``_block_key``), and
  the panels are the plan targets whose ``mosaic_group`` is that id, never
  the targets whose names look like the block's: two blocks may share a
  name, and a panel's name is only its label. The block names that group
  (``group_id``, S5), which is how the run-mode sheet matches the group a
  run publishes to the block it draws.
* A LOCKED ANGLE IS SHOWN WHERE IT CAME FROM (Revision 2, owner ruling 9).
  An unframed TARGET takes the position angle its first plate solve
  measured, and from then on every run commands it, so the flow editor must
  show it rather than leave it a hidden fact. A panel whose target the
  session holds a lock for carries ``locked_angle``: the angle, and the
  words ``LOCK_SOURCE`` says it came from. A TARGET block carries it too
  when every one of its panels is locked to that one angle. The key is
  absent when there is no lock, so every answer without one is the answer
  S1 gave.
* NOTHING DERIVED FROM THE SITE (spec 6.9). The route is ``CAP_VIEW_STATUS``
  and a viewer can read it. This function takes no site and no config and
  reads no clock of its own, and the one clock it is handed (``now``, below)
  only keys a night, so it cannot compute an altitude or a transit time; the
  keys it emits are pinned to an allow-list by
  ``tests/test_flows_progress.py`` (a mosaic's by
  ``tests/test_flows_progress_mosaic.py``, which also moves the site and
  checks that no number in the answer moves with it, the #19 way).
  The one outside answer it reads is the catalogue's canonical IDENTITY of a
  TARGET known only by its name (``tonight.resolve_target``, #229), which is
  a catalogue constant ("M31", "Jupiter"). The lookup computes a position as
  well, and for a body that position comes from the clock and, for the Moon,
  the site; it is thrown away here, never used and never emitted. A lock's
  times are never emitted either: when the first solve ran is when the run
  first reached the target, a moment its altitude at the site decides.
* CONTINUE'S NIGHT COMES FROM THE ROUTE THAT HAS THE CLOCK (#511, H4). The
  route adds ``continue_night`` (``continue_night`` below) with the clock it
  reads and hands in, never one read here, so ``flow_progress`` reads none
  of its own. It is a small count keyed by ``events.night_key``, local noon
  to local noon in the SERVER'S zone: the site is never asked, so moving it
  moves nothing (the route's #19 test moves the site with the key valued).
* A DORMANT SESSION'S STANDING SET-ASIDE PANELS ARE LISTED ON ITS MOSAIC
  BLOCK (#727, backlog wave 16). RETRY SET-ASIDE PANELS (#600) could only be
  drawn while a run was live, because the rows read set-aside state off the
  live ``state.group``; once the run ended owing a panel nothing on screen
  said so, and the dormant half of the route (POST with ``session_id``) was
  script-only. The block now carries ``set_aside`` (``_set_aside_tonight``),
  the same panels that route would clear, so the button can be drawn for
  them with the session's id. It is the one clock this module reads: the
  night the route's own dormant retry keys by (``events.night_key`` of the
  request's clock), handed in by the ROUTE as ``now`` the way
  ``continue_night`` is, so a record of an earlier night is never offered
  and ``flow_progress`` still reads no clock of its own. WORDS AND FLAGS
  ONLY, as ``skipped`` is: the panel's id, name, cell and whether it may
  still expire tonight; never the record's reason (free text, which nothing
  here can vet), its kind, its night or its time.
* A POOL BLOCK LISTS ITS SET-ASIDE CANDIDATES THE SAME WAY (#1245, backlog
  wave 12). The retry route clears a pool's candidates as it clears a
  mosaic's panels, but only a block with a ``grid`` listed any, so no surface
  could offer it. A pool block of a dormant session now carries ``set_aside``
  too, one row per candidate with ``row`` and ``col`` null; absent where
  nothing is set aside.
* A POOL BLOCK NAMES ITS GROUP (#1336), as a mosaic block does: ``group_id``,
  the id of the plan group its candidates are members of, which a live run
  publishes as ``state.group.id`` and the retry names (``group`` null would
  retry every mosaic as well). Present whatever the session's status and with
  or without ``now``; absent when the candidates are in no plan group. It is
  the one key a pool block gained at #1336; ``set_aside`` is still the
  dormant session's alone.
* A PANEL SET ASIDE NIGHT AFTER NIGHT SAYS SO (#180 part A, backlog WP-131).
  A panel that cannot centre or start guiding is set aside every night and
  never completes, and every night looked like a transient failure. A panel
  whose session has set it aside whole, for a STARVING kind, on
  ``STARVED_AFTER_NIGHTS`` or more nights running (and shot no frame on any of
  them) carries ``starved: {nights, kind}`` (``_starved``,
  ``Session.set_aside_streak``): a count, and one of three fixed words, never
  the record's reason (free text a viewer must not read) and never a time. The
  key is absent where it is not true, as ``locked_angle`` is, so every answer
  without one is the answer before.
* A NIGHT THAT NEVER REACHED THE PANEL IS NOT A NIGHT IT WAS SPARED (#942,
  #970). A run that has started is a night in the session before any record
  of it exists, and a night that ran but clouded out before the panel's turn
  never gets one, so the streak used to end at either and the flag dropped
  out. The session steps over a night that holds nothing of the panel, no
  set-aside record and no frame (``Session.set_aside_streak``), so neither
  extends the count nor ends it, and the answer needs no clock for it: the
  group driver's own read (``earlier_starved_nights``) is the same walk, so
  the card and the driver agree.

Pure otherwise: no devices, no store, and no clock or config of its own.
"""
from __future__ import annotations

import math
from typing import TYPE_CHECKING

from ..events import night_key
from ..sequence.group_rules import CENTRING
from ..sequence.session import STARVED_AFTER_NIGHTS, STARVING_KINDS
from . import identity, tonight
# ONE READING OF WHICH PANELS A PLAN SKIPS, CONTINUE's own (#335), so the
# card and the dropped-steps question name one set of frames as lost.
from .continuation import plan_skipped_ids
# ONE READING OF A BLOCK'S KEY. `to_plan` mints every id from these: the
# coordinates (`_coords`), the layout angle (`_angles`), the grid
# (`_mosaic_numbers`) and the key over the anchor (`_block_key`). Asked the
# same question through a second copy, a rounding or a percent read as a
# fraction would key the card on ids no ledger holds, and every panel would
# read "nothing banked" against a live campaign.
from .to_plan import _angles, _block_key, _coords, _mosaic_numbers

if TYPE_CHECKING:                       # pragma: no cover - typing only
    from ..sequence.models import SequencePlan, Target, TargetGroup
    from ..sequence.session import Session


#: Where a locked angle came from, in the words the flow editor shows (owner
#: ruling 9: "whatever the first angle of the first shot is, is locked").
#: The route says it itself rather than forwarding the ``source`` text the
#: engine stored with the lock: that text is free, a viewer reads this
#: answer, and nothing here can vet free text for a time or a place.
LOCK_SOURCE = "measured by the first shot's plate solve"


def flow_progress(compiled: dict, plan: "SequencePlan",
                  session: "Session | None", *, flow_id: str,
                  now: float | None = None) -> dict:
    """Banked and owed subs of one flow, JSON-ready.

    ``compiled`` is ``compile_plan``'s output and ``plan`` the
    ``to_sequence_plan(compiled, flow_id=flow_id)`` it expands to. ``session``
    is ``SessionStore.current_for_flow``'s answer: the flow's newest session,
    or None when the flow has never run or that newest session was
    abandoned::

        {flow_id,
         session: null | {id, status, nights, count_mode},
         blocks: [{node_id, name, kind: "target" | "pool", banked, owed, total,
                   [locked_angle: {pa_deg, source}],
                   panels: [{target_id, name, row, col, banked, owed, total,
                             [locked_angle: {pa_deg, source}],
                             [starved: {nights, kind}],
                             [rotating: {visits, kind}],
                             steps: [{step_id, filter, frame_type, exposure_s,
                                      count, banked, owed}]}]}],
         orphaned: {frames, steps}}

    The ROUTE adds ``armed`` and ``plan_saved_ts`` to ``session``
    (``replay_facts``, S7, #473) and ``continue_night`` (``continue_night``,
    H4, #511); this answer keeps the four keys above.

    A TARGET block has one panel, at row 0 and col 0. A POOL block has one
    panel per member, in rank order, with row and col null: a pool is a list
    of candidates, not a grid. A panel whose entry ``to_plan`` dropped has
    ``target_id`` null and no steps, so it owes nothing, which is what the plan
    will shoot for it. ``nights`` is how many OBSERVING NIGHTS the session has
    run (``Session.observing_nights``): one per distinct ``events.night_key``
    of its runs' start stamps, so a restart the same night is the same night.
    THE MEANING CHANGED IN S7 (#430, S7 orchestrator ruling 7): until then it
    counted RUNS, one report id per engine start, and a night that held a
    restart counted twice. The key kept its name, so every reader of it now
    reads nights.

    A MOSAIC (a TARGET block with a grid, S3) has one panel per panel the
    plan shoots, in the plan's order, each at its own 0-based ``row`` and
    ``col``, and the block adds three keys no other block carries::

        grid: {rows, cols},
        skipped: [{target_id, name, row, col, banked}],
        group_id: str | null

    ``group_id`` (S5) is the id of the plan group that shoots the block's
    panels, the ``state.group.id`` a run publishes while it shoots them, or
    null when the plan holds no group for the block (every panel skipped,
    or no coordinates).

    ``skipped`` lists, in grid order, the panels the operator skipped
    (``TargetGroup.skipped_ids``, or the plan's own ``skipped_ids`` for a
    block with every panel skipped, #335). They owe nothing while skipped
    and are in none of the block's sums, and ``banked`` is what the ledger
    holds on the panel, counted by the session's count mode, so a skip
    never hides what re-enabling the panel brings back (``_skipped``). A
    block ``to_plan`` dropped whole (no coordinates, or every panel
    skipped) has no panels.

    ``locked_angle`` is present only where there is a lock (``_locked``,
    ``_block_lock``): ``pa_deg`` in the CROTA2 convention the session stored,
    and ``source``, ``LOCK_SOURCE``. Never the lock's times.

    ``measured_angle`` (#187) is present only on a mosaic block set to
    "Measure at the first solve" whose session has run the relay
    (``_measured_angle``): ``{pa_deg, from_pa_deg, night, carried,
    max_move_deg, threshold_deg, orphaned_frames}``, the angle the grid was
    last laid out at and whether ruling 3 carried the counts there. Numbers
    and a night key only.

    ``starved`` is present only on a panel set aside whole on
    ``STARVED_AFTER_NIGHTS`` or more nights running (``_starved``): ``nights``,
    how many, counting tonight once the panel is set aside on it (until
    then the nights before it, #942) and not counting a night the session
    ran that never reached the panel (#970), and ``kind``,
    "centring", "guide_start" or "deferred". Never the record's reason.

    ``rotating`` is present only on a MOSAIC panel that is being skipped
    (owner ruling D-E, #180 part B; ``_rotating``, ``Session.standing_skip``):
    ``{visits, kind}``, its consecutive failed visits and the streak's word
    ("centring", "guide_start", "deferred" or "rejects"). A rotating panel is
    never set aside for its own failures, so it carries no ``starved`` unless
    nights of it have gone by with no frame, and the Tonight note says it is
    being skipped.

    ``now`` (#727) is the clock the ROUTE hands in, as it does for
    ``continue_night``, and with it a DORMANT session's mosaic block (and,
    since #1245, its pool block) adds
    one key no other block carries::

        set_aside: [{target_id, name, row, col, for_now}]

    the block's panels the session holds a standing whole-panel set-aside
    record for TONIGHT (the night ``now`` falls in, ``events.night_key``) and
    that still owe frames: the panels ``POST /api/sequence/retry-set-aside``
    would clear for this session, in the plan's order, so the sheet can draw
    RETRY SET-ASIDE PANELS for them with the session's id (``_set_aside_tonight``).
    ``for_now`` is the engine's own word for a centring set-aside that may
    still expire tonight, here too. Absent where there is none, as
    ``locked_angle`` is absent where there is no lock, so every answer
    without one, and every answer asked with no ``now``, is the answer
    before #727.

    ``orphaned`` counts every one of the session's frames whose step id is in
    no step of ``plan``, whatever the count mode, and how many distinct step
    ids they sit on.

    Raises ``ValueError`` for an empty ``flow_id``: with no flow id nothing can
    be matched by identity, and every block would read "nothing banked" while
    the ledger holds the campaign. Raises it too for a plan that is not this
    compile's (see ``_refuse_a_foreign_plan``), for the same reason.
    """
    if not flow_id:
        raise ValueError(
            "flow progress needs the flow id: plan targets are found by the "
            "ids the flow compiled to, and with no flow id none can be found")
    counts = _counts(session)
    by_id = {t.id: t for t in plan.targets}
    members_used: dict[str, set[str]] = {}
    blocks: list[dict] = []
    block_of: dict[str, dict] = {}
    for index, entry in enumerate(compiled.get("targets") or []):
        node_id = str(entry.get("node_id") or "")
        name = str(entry.get("name") or "").strip()
        is_pool = entry.get("pool_rank") is not None
        if entry.get("mosaic") and not is_pool:
            # One compiled entry is the whole block, so it is one block here
            # whatever its node id; `to_plan` gives an id-less entry uuid4s,
            # which `_mosaic` cannot find and `_refuse_a_foreign_plan` skips.
            block = _mosaic(plan, entry, counts, session, flow_id=flow_id,
                            node_id=node_id, name=name)
            block_of[node_id or f"#{index}"] = block
            blocks.append(block)
            continue
        if is_pool:
            target = _member(plan_by_id=by_id, flow_id=flow_id,
                             node_id=node_id, name=name,
                             used=members_used.setdefault(node_id, set()))
        else:
            target = _single(plan, entry, flow_id=flow_id, node_id=node_id)
        # An entry with no node id (a compiled dict built by hand, older than
        # S1) is its own block: grouping every such entry under "" would give
        # one block two panels at row 0, col 0.
        key = node_id or f"#{index}"
        block = block_of.get(key)
        if block is None:
            block = block_of[key] = {
                "node_id": node_id, "name": name,
                "kind": "pool" if is_pool else "target",
                "banked": 0, "owed": 0, "total": 0, "panels": []}
            blocks.append(block)
        panel = _panel(target, name, counts,
                       at=(None, None) if is_pool else (0, 0))
        lock = _locked(session, target)
        if lock is not None:
            panel["locked_angle"] = lock
        starved = _starved(session, target)
        if starved is not None:
            panel["starved"] = starved
        block["panels"].append(panel)
        for field in ("banked", "owed", "total"):
            block[field] += panel[field]
    group_ids = {g.id for g in plan.groups}
    for block in blocks:
        if block["kind"] == "pool":
            # A POOL node has no name of its own: its members ARE what the
            # operator typed on it, so the block reads as its members box.
            block["name"] = ", ".join(p["name"] for p in block["panels"])
            _name_pool_group(block, by_id, group_ids)
        else:
            lock = _block_lock(block["panels"])
            if lock is not None:
                block["locked_angle"] = lock
    _refuse_a_foreign_plan(compiled, plan, blocks, flow_id)
    if now is not None:
        _set_aside_tonight(blocks, by_id, group_ids, session, now)
    return {"flow_id": flow_id,
            "session": _summary(session),
            "blocks": blocks,
            "orphaned": _orphaned(plan, session)}


def _name_pool_group(block: dict, by_id: dict[str, "Target"],
                     group_ids: set[str]) -> None:
    """Add ``group_id`` to a POOL block: the id of the plan group its
    candidates are members of, which a live run publishes as
    ``state.group.id`` while it is on the pool (#1336), as a mosaic block's
    ``group_id`` is. Whatever the session's status, and with or without a
    clock. Absent when the candidates are in no plan group (the compile
    takes a pool out of its group when a candidate name repeats), so no run
    publishes one and the UI offers nothing for it.

    A group id is a hash of the flow, the node and the block key: nothing
    of the site, and ``state.group.id`` serves it to every principal."""
    first = by_id.get(block["panels"][0]["target_id"]) if block["panels"] else None
    if first is not None and first.mosaic_group in group_ids:
        block["group_id"] = first.mosaic_group


def _refuse_a_foreign_plan(compiled: dict, plan: "SequencePlan",
                           blocks: list[dict], flow_id: str) -> None:
    """Refuse a plan whose targets this compile does not account for.

    Every target ``to_plan`` builds comes from one compiled entry, keyed on
    that entry's node id, so when the plan really is
    ``to_sequence_plan(compiled, flow_id=flow_id)`` every one of its targets
    is some panel's. A target no panel claims means the plan came from
    somewhere else: most likely a compile WITHOUT ``flow_id``, whose uuid4 ids
    nothing can match, so every panel would read "nothing banked" and every
    frame of the campaign "orphaned". That payload is well-formed and wrong,
    and an operator would believe it, so it is an error instead.

    Not checked when an entry has no node id: ``to_plan`` leaves such an
    entry's ids uuid4 on purpose, and its target is unclaimable by design."""
    if any(not entry.get("node_id")
           for entry in compiled.get("targets") or []):
        return
    claimed = {p["target_id"] for b in blocks for p in b["panels"]}
    stray = [t.name for t in plan.targets if t.id not in claimed]
    if stray:
        raise ValueError(
            f"{len(stray)} plan target(s) match no block of this compile "
            f"({', '.join(stray)}): the plan was not compiled from it with "
            f"flow_id={flow_id!r}, so every count read against it would be "
            f"wrong")


def _counts(session: "Session | None") -> dict[str, int]:
    """Frames per step id, counted by the session's frozen ``count_mode``.

    ``Session._counts`` rather than a second copy of its rule: it is what
    ``owed()``, ``remaining()`` and ``done_map()`` count by, and the chip and
    the run's ending must never answer "is this done" differently (#252)."""
    return {} if session is None else session._counts()


def _summary(session: "Session | None") -> dict | None:
    if session is None:
        return None
    return {"id": session.id, "status": session.status,
            "nights": len(session.observing_nights()),
            "count_mode": session.plan.count_mode}


def replay_facts(session: "Session") -> dict:
    """``{armed, plan_saved_ts}``: what an armed auto-resume would replay,
    for the editor's notice (#473, S7 orchestrator ruling 1; spec 5.9: "the
    armed session will replay the version from 2026-09-22; press CONTINUE to
    apply your edits"). The progress ROUTE adds both to its ``session``;
    ``flow_progress`` does not, so its own answer keeps the four keys its
    allow-list holds it to.

    ``armed``: ResumeArm would start this session (``Session.is_armed``,
    the rule ``SessionStore.armed`` picks by): dormant, with auto-resume on.

    ``plan_saved_ts``: the flow record's saved time for the version the
    session froze (``Session.plan_saved_ts``), unix seconds, or None for a
    session that never recorded one. Neither is derived from the site: one is
    a status and a flag, the other the moment an operator pressed Save.

    A stored time that is not a finite number reads as None, as a lock's
    angle does (``_locked``): the server never writes one, a hand-edited
    file can, and NaN in the answer would fail the route's JSON rendering
    for every reader of the card."""
    ts = session.plan_saved_ts
    if (isinstance(ts, bool) or not isinstance(ts, (int, float))
            or not math.isfinite(ts)):
        ts = None
    return {"armed": session.is_armed(),
            "plan_saved_ts": None if ts is None else float(ts)}


def continue_night(session: "Session", now: float) -> int | None:
    """The night a CONTINUE pressed at ``now`` would start: the number
    ``POST /api/flows/{id}/run`` answers as its ``session.night``, or None
    when the press would continue nothing (#511, H4; spec 5.9, S7
    orchestrator ruling 7). The progress ROUTE adds it to its ``session``
    beside ``replay_facts``, with the clock it read for the request.

    ONE RULE WITH THE RUN ROUTE: ``Session.night_at``, the method
    ``_continue_flow_session`` asks, so the button and the run's own log line
    cannot count the night differently. Until H4 the button printed
    ``nights + 1``, because this answer carried no clock, and on a night the
    session had already run (a second CONTINUE in the evening, a CONTINUE
    after a crash) it read one night more than the run route answered.

    NONE UNLESS THE SESSION IS DORMANT. ``run_flow`` continues a dormant
    session straight away and no other: a complete one starts fresh, as
    night 1 of a new session, unless its flow was edited to owe more, in
    which case the press ASKS first (409 ``reopen``, #179) and a night number
    would promise a continue the operator may decline; and an active one is
    the rig's live run, which RUN stops. A night number beside any of them
    would state a CONTINUE that no press makes, so the route then leaves the
    key out, the way a panel carries ``locked_angle`` only where there is a
    lock. The button for a complete session that owes more therefore still
    reads RUN, and the press asks. Saying so on the button would take a
    ``reopens`` flag on the route's ``session``, from ``reopen_report`` of
    the compile the route already holds; not built yet.

    NOT DERIVED FROM THE SITE: ``night_at`` keys ``now`` with
    ``events.night_key``, the server's own local noon-to-noon date, which is
    how ``captures/logs/<night>.jsonl`` is named. A count of nights, never a
    time of day; the route's #19 test moves the site with this valued."""
    if session.status != "dormant":
        return None
    return session.night_at(now)


def _set_aside_tonight(blocks: list[dict], by_id: dict[str, "Target"],
                       group_ids: set[str], session: "Session | None",
                       now: float) -> None:
    """Add ``set_aside`` to each mosaic and each pool block of a DORMANT
    ``session``: the panels, or the pool's candidates, it holds a standing
    set-aside record for tonight and that still owe frames (#727, #1245).
    Nothing is added for any other session or block.

    A POOL block lists its candidates by name, each with ``row`` and ``col``
    null as its entry in ``panels`` has them. The block's ``group_id``, which
    the retry names, is `_name_pool_group`'s and is there already. A candidate is
    listed only while it is a member of a plan group (``group_ids``): the
    compile takes a pool out of its group when a candidate name repeats, and
    the route's ``t.mosaic_group in groups`` then skips those candidates, so
    a row for one would be a button that answers 409.

    EVERY PANEL LISTED IS ONE ``POST /api/sequence/retry-set-aside`` CLEARS,
    so a button drawn for them never answers 409 "nothing is set aside"
    (test_w16_dormant_set_aside_route.py holds the two together). That
    route's dormant path runs on a DORMANT session only, keys its records by
    ``events.night_key`` of its own clock (here ``now``, which the progress
    route reads once per request), takes the panels of the plan's mosaic
    groups, and leaves a panel that owes nothing alone (a complete one, which
    is ``total > 0`` and ``owed == 0`` here) and any calibration target. A
    record of another night is history, and an expired one and a cleared one
    are not standing (``Session.set_aside_on``).

    WHOLE-PANEL RECORDS ONLY (``step_id`` null). A step the reject guard set
    aside leaves the panel's other steps to be shot, so a line that said the
    panel was set aside would be false, and the live ``state.group`` lists
    whole panels only; the retry clears both kinds together, which is not a
    reason to word a half-set-aside panel as a whole one.

    ``for_now`` is ``SequenceEngine._may_expire``'s answer for the record: a
    centring set-aside with a time (it expires 45 minutes after it, time
    only, #534) and no expiry of that panel yet tonight. A restart tonight
    takes such a panel up again when its time comes, so the sheet words it as
    the live run does (``set aside for now``), not as set aside for the
    night. The record that stands is the LAST one a panel has, as the engine
    reads them back.

    Words and flags only: the panel's id, name and cell, and that flag. Never
    the record's reason (free text, which nothing here can vet, as for
    ``LOCK_SOURCE``), kind, night or time."""
    if session is None or session.status != "dormant":
        return
    night = night_key(now)
    standing: dict[str, dict] = {}
    for rec in session.set_aside_on(night):
        if rec.get("step_id") is None and rec.get("target_id"):
            standing[rec["target_id"]] = rec
    if not standing:
        return
    expired = session.set_aside_expiries_on(night)
    for block in blocks:
        pool = block["kind"] == "pool"
        if "grid" not in block and not pool:
            continue
        listed: list[dict] = []
        for panel in block["panels"]:
            tid = panel["target_id"]
            rec = standing.get(tid)
            target = by_id.get(tid)
            if rec is None or target is None or target.calibration:
                continue
            if pool and target.mosaic_group not in group_ids:
                continue
            if panel["total"] > 0 and panel["owed"] == 0:
                continue
            ts = rec.get("ts")
            timed = (not isinstance(ts, bool) and isinstance(ts, (int, float))
                     and math.isfinite(ts))
            listed.append({
                "target_id": tid, "name": panel["name"],
                "row": panel["row"], "col": panel["col"],
                "for_now": (rec.get("kind") == CENTRING and timed
                            and expired.get(tid, 0) == 0)})
        if listed:
            block["set_aside"] = listed


def _locked(session: "Session | None",
            target: "Target | None") -> dict | None:
    """``{pa_deg, source}`` for the angle ``session`` has locked ``target``
    to (owner ruling 9), or None when it has none.

    Read through ``Session.locked_angle``, keyed by the target id this compile
    names: a re-frame re-keys the ids (spec 3.3, ruling 3), and the lock the
    old ids hold is then nobody's here, which is the one way a lock is
    cleared. 0 is a real position angle, so it is shown like any other.

    Only the angle is taken from the record. Its ``solved_at`` and
    ``exposed_at`` are the lock's times, which a viewer may not read (see
    the module docstring), and its ``source`` is free text (``LOCK_SOURCE``).
    A record whose angle is not a finite number is shown as no lock:
    ``lock_angle`` never writes one, a hand-edited file can, and NaN in the
    answer would fail the route's JSON rendering for every reader."""
    if session is None or target is None:
        return None
    lock = session.locked_angle(target.id)
    if not isinstance(lock, dict):
        return None
    pa = lock.get("pa_deg")
    if (isinstance(pa, bool) or not isinstance(pa, (int, float))
            or not math.isfinite(pa)):
        return None
    return {"pa_deg": float(pa), "source": LOCK_SOURCE}


def _finite_or_none(value) -> float | None:
    """``value`` as a float when it is a finite number, else None (a bool is
    no number): the same reading ``replay_facts`` gives a stored time."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _measured_angle(session: "Session | None",
                    group: "TargetGroup | None") -> dict | None:
    """What the last relay did for a block that measures its angle ("Measure
    at the first solve", #187), read off the group of the plan the SESSION
    froze, where the engine wrote it (``TargetGroup.measured``): the angle,
    the night, whether the counts carried (ruling 3) and, when they did not,
    how far a panel corner moved against what the grid allows and how many
    subs were left behind. None for a block that measures nothing, a session
    that has not run the relay yet, or a record whose angle is no number.

    The group is found by the id this compile names: the relay left the
    session's plan on the ids a compile of the stored flow makes, so they
    agree until the flow is edited in a way that re-keys the block, which is
    the one way the record stops being its own. Numbers and a night key
    only: no free text travels, since a viewer reads this answer."""
    if session is None or group is None or not group.measure_angle:
        return None
    mine = next((g for g in session.plan.groups
                 if g.id == group.id and isinstance(g.measured, dict)), None)
    if mine is None:
        return None
    m = mine.measured
    pa = _finite_or_none(m.get("pa_deg"))
    if pa is None:
        return None
    orphaned = m.get("orphaned_frames")
    return {"pa_deg": pa,
            "from_pa_deg": _finite_or_none(m.get("from_pa_deg")),
            "night": str(m.get("night") or ""),
            "carried": m.get("carried") is True,
            "max_move_deg": _finite_or_none(m.get("max_move_deg")),
            "threshold_deg": _finite_or_none(m.get("threshold_deg")),
            "orphaned_frames": (orphaned if isinstance(orphaned, int)
                                and not isinstance(orphaned, bool) else 0)}


def _starved(session: "Session | None",
             target: "Target | None") -> dict | None:
    """``{nights, kind}`` for a panel ``session`` has set aside whole, for a
    STARVING kind, on ``STARVED_AFTER_NIGHTS`` or more nights running, or
    None (#180 part A, backlog WP-131).

    Read through ``Session.set_aside_streak``, keyed by the target id this
    compile names, as ``_locked`` is: a re-frame re-keys the ids and the
    records the old ids hold are then nobody's here, which is the one way a
    streak starts again. A streak of fewer nights is no answer at all, so
    every panel short of the threshold, and every answer for a session that
    never set one aside, is exactly what it was before.

    A night the session ran that never reached the panel (tonight, before
    its record lands, or one that clouded out first) is stepped over by the
    streak, so it neither adds to the count nor ends it (#942, #970). See
    ``Session.set_aside_streak``.

    WORDS AND A COUNT ONLY, as ``_set_aside_tonight`` is: ``kind`` is one of
    the closed set ``STARVING_KINDS``, so no free text can travel in it, and
    the record's reason and times are never read here. A viewer reads this
    answer."""
    if session is None or target is None:
        return None
    nights, kind = session.set_aside_streak(target.id)
    if nights < STARVED_AFTER_NIGHTS or kind is None:
        return None
    return {"nights": nights, "kind": kind}


#: The kinds a skip record carries: the starving kinds and the reject rule's.
#: A closed set, so no free text a hand-edited record held can travel.
_ROTATING_KINDS = (*STARVING_KINDS, "rejects")


def _rotating(session: "Session | None",
              target: "Target | None") -> dict | None:
    """``{visits, kind}`` for a panel of a rotating mosaic that is being
    SKIPPED (owner ruling D-E, #180 part B): it failed its bound of
    consecutive visits, is not set aside, and is tried again every round until
    it banks a frame. None when it has no standing skip
    (``Session.standing_skip``: a frame banked since ends it), so every panel
    and every answer without one is exactly what it was before.

    WORDS AND A COUNT ONLY, as ``_starved`` is: ``kind`` one of the closed
    ``_ROTATING_KINDS`` and ``visits`` a whole number, never the record's
    time. A viewer reads this answer."""
    if session is None or target is None:
        return None
    rec = session.standing_skip(target.id)
    if rec is None:
        return None
    kind, visits = rec.get("kind"), rec.get("visits")
    if (kind not in _ROTATING_KINDS or isinstance(visits, bool)
            or not isinstance(visits, int) or visits < 1):
        return None
    return {"visits": visits, "kind": kind}


def _block_lock(panels: list[dict]) -> dict | None:
    """A TARGET block's locked angle: the one every panel the plan holds is
    locked to, or None. A single target is one panel, so this is that
    panel's lock. A block some of whose panels are unlocked, or locked to
    different angles, has no one angle to show, and each panel shows its
    own. A POOL block is never asked: its members are separate objects, not
    one field, so their angles agreeing would mean nothing."""
    held = [p for p in panels if p["target_id"] is not None]
    locks = [p.get("locked_angle") for p in held]
    if not locks or any(lock is None for lock in locks):
        return None
    if len({lock["pa_deg"] for lock in locks}) != 1:
        return None
    return dict(locks[0])


def _single(plan: "SequencePlan", entry: dict, *, flow_id: str,
            node_id: str) -> "Target | None":
    """The plan target a TARGET block compiled to, or None when ``to_plan``
    dropped it.

    Each plan target's id is recomputed from this block's compiled ``entry``,
    ITS OWN geometry and this block's node id, through ``identity.target_key``
    - the one function ``to_plan._identify`` minted it with. The node id is in
    the id, so a target of any other block cannot match, whatever its place in
    the list; the geometry comes from the target, so this needs no coordinate
    parsing. The entry is what says WHICH key: a TARGET with typed
    coordinates is keyed on the geometry it is at now, and one with only a
    name on the catalogue's canonical identity for the name (#189 A5, #229),
    because the catalogue's answer for a name moves between the compile the
    run made and the one the card reads, and the name as typed is only one
    spelling of the object. That identity comes from ``tonight.resolve_target``,
    the resolver ``to_plan._coords`` asked, so the two sides cannot disagree
    on which object a name is; the name as typed would key "M 31" apart from
    the "M31" ``to_plan`` keyed. It is asked here at now and there at the
    compile's instant, and answers alike because the resolver chooses the
    row at one shared instant, ``tonight.IDENTITY_WHEN`` (#249); chosen at
    each caller's own, a body and a fixed row tied on a name's best rank
    could swap between the two. A name the catalogue does not know was
    dropped by ``to_plan``, and is None here. Either way it is the block's
    1x1 grid at r0c0.

    KEYED AS ``to_plan`` KEYS A 1x1 BLOCK SINCE S3 (#189, spec 3.3): on its
    stored ANCHOR when the anchor is this block's, so a nudge the save carried
    finds the ids the counts were banked on, and on the angle the block is
    LAID OUT at (``_angles``), which for "Camera fixed at PA" is the planned
    angle the rotator is never told. Keyed on the commanded angle, as S1 did,
    a fixed-camera block matched nothing, and neither did a nudged one, and
    ``_refuse_a_foreign_plan`` then failed the whole answer. With no anchor
    and a commanded angle the key is S1's, byte for byte."""
    canonical = None
    if not identity.typed_coordinates(entry):
        name = str(entry.get("name") or "").strip()
        hit = tonight.resolve_target(name) if name else None
        if hit is None:
            return None
        canonical = hit.identity
    layout = _angles(entry)[1]
    for target in plan.targets:
        key = _block_key(entry, target.ra_hours, target.dec_deg, layout,
                         canonical, anchor=entry.get("frame_anchor"))
        group = identity.group_id(flow_id, node_id, key)
        if identity.target_id(group, 0, 0) == target.id:
            return target
    return None


def _group(plan: "SequencePlan", entry: dict, *, flow_id: str,
           node_id: str) -> "tuple[str | None, TargetGroup | None]":
    """``(group id, group)`` for a mosaic entry: the id ``to_plan`` gave the
    block's ``TargetGroup``, and that group in ``plan``, or None for either.

    THE ID IS RECOMPUTED, NEVER LOOKED UP BY NAME OR PLACE. ``to_plan``
    minted it as ``identity.group_id(flow_id, node_id, key)`` over
    ``_block_key``: the block's anchor first, its current geometry and grid
    otherwise (spec 3.3, ruling 3). The same four helpers answer the same
    question here, with the same inputs: the entry's coordinates as
    ``_coords`` parses or resolves them, the layout angle, and the grid with
    the overlap as a fraction. The node id is in the id, so no other block's
    group can match, whatever it is called.

    No id without a node id or a flow id (``to_plan`` gave the group a
    uuid4 then), nor for an entry ``to_plan`` dropped for want of
    coordinates. The group is None as well when the id names none, which is
    a block whose every panel is skipped: ``to_plan`` emits no group of no
    members."""
    if not flow_id or not node_id:
        return None, None
    coords = _coords(entry, None)
    if coords is None:
        return None, None
    ra_hours, dec_deg, canonical = coords
    nums = _mosaic_numbers(entry)
    key = _block_key(entry, ra_hours, dec_deg, _angles(entry)[1], canonical,
                     anchor=entry["mosaic"].get("frame_anchor"),
                     grid=dict(rows=nums["rows"], cols=nums["cols"],
                               overlap=nums["overlap"] / 100.0,
                               fov_x=nums["fov_x"], fov_y=nums["fov_y"]))
    gid = identity.group_id(flow_id, node_id, key)
    return gid, next((g for g in plan.groups if g.id == gid), None)


def _mosaic(plan: "SequencePlan", entry: dict, counts: dict[str, int],
            session: "Session | None", *, flow_id: str, node_id: str,
            name: str) -> dict:
    """The block entry of a mosaic: its panels found through its plan group
    (``_group``), in the plan's order, and the panels it skipped.

    A panel is a plan target whose ``mosaic_group`` is the group's id and
    nothing else: its name is a label the operator can repeat on another
    block, and a second block called "Veil" would otherwise take this one's
    frames. A block with no group in the plan has no panels, and a target
    of it the plan does hold then goes unclaimed, which
    ``_refuse_a_foreign_plan`` refuses rather than read as nothing banked."""
    gid, group = _group(plan, entry, flow_id=flow_id, node_id=node_id)
    rows = int(entry["mosaic"].get("rows") or 1)
    cols = int(entry["mosaic"].get("cols") or 1)
    # THE PLAN GROUP'S OWN ID (S5, spec 2.6, 5.10): what the run publishes as
    # ``state.group.id`` while it shoots this block, so the run-mode sheet
    # finds its block by it. The group's, never the recomputed id alone: a
    # block whose every panel is skipped has no group, no run will ever
    # publish that id, and null says so.
    block: dict = {"node_id": node_id, "name": name, "kind": "target",
                   "banked": 0, "owed": 0, "total": 0, "panels": [],
                   "grid": {"rows": rows, "cols": cols},
                   "group_id": group.id if group is not None else None}
    for target in plan.targets:
        if group is None or target.mosaic_group != group.id:
            continue
        panel = _panel(target, name, counts,
                       at=(target.panel_row, target.panel_col))
        lock = _locked(session, target)
        if lock is not None:
            panel["locked_angle"] = lock
        starved = _starved(session, target)
        if starved is not None:
            panel["starved"] = starved
        rotating = _rotating(session, target)
        if rotating is not None:
            panel["rotating"] = rotating
        block["panels"].append(panel)
        for field in ("banked", "owed", "total"):
            block[field] += panel[field]
    block["skipped"] = _skipped(plan, gid, group, name, rows, cols, counts,
                                session)
    measured = _measured_angle(session, group)
    if measured is not None:
        block["measured_angle"] = measured
    return block


def _skipped(plan: "SequencePlan", gid: str | None,
             group: "TargetGroup | None", name: str, rows: int, cols: int,
             counts: dict[str, int],
             session: "Session | None") -> list[dict]:
    """The panels a mosaic skips, in grid order, each with what the ledger
    holds on it (spec 2.5: "re-enabling a panel restores its progress").

    WHICH PANELS: the ids the PLAN names for CONTINUE (spec 5.9), so the card
    lists exactly the panels CONTINUE exempts. The group's ``skipped_ids``;
    or, for a block whose every panel is skipped, which has no group, the
    ids of this block's cells in the plan's own ``skipped_ids`` (#335).
    Until #335 that second case read the compile's ``skip`` list, the one
    thing CONTINUE could not see, so the card showed the frames held while
    CONTINUE refused them as dropped. A cell's id is minted the way
    ``to_plan`` mints a panel's, ``identity.target_id(group, row, col)``,
    and row and col come from matching the id against every cell.

    WHAT IS BANKED: the frames whose target id is the panel's, counted by the
    session's count mode (``Session._counts``, one rule with every other
    count here), found by target id as ``plan_replace_report`` finds a
    skipped panel's frames. NOT capped at a step's count, as a live panel's
    are: the plan holds no steps for a skipped panel, so there is no count to
    cap at, and the engine stops a step at its count, so the ledger rarely
    holds more. A frame of the panel on a recipe that has since changed is
    counted too; re-enabling the panel will not bring that one back, and
    CONTINUE asks about it then (``plan_replace_report``)."""
    if gid is None:
        return []
    cell = {identity.target_id(gid, r, c): (r, c)
            for r in range(rows) for c in range(cols)}
    if group is not None:
        ids = list(group.skipped_ids)
    else:
        ids = [tid for tid in plan.skipped_ids if tid in cell]
    on: dict[str, set[str]] = {}
    for f in (session.frames if session is not None else []):
        on.setdefault(f.target_id, set()).add(f.step_id)
    out: list[dict] = []
    for tid in ids:
        row, col = cell.get(tid, (None, None))
        label = f"{row + 1}-{col + 1}" if row is not None else "?"
        out.append({"target_id": tid,
                    "name": f"{name} {label}" if name else label,
                    "row": row, "col": col,
                    "banked": sum(counts.get(sid, 0)
                                  for sid in on.get(tid, ()))})
    out.sort(key=lambda p: (p["row"] is None, p["row"] or 0, p["col"] or 0))
    return out


def _member(*, plan_by_id: dict[str, "Target"], flow_id: str, node_id: str,
            name: str, used: set[str]) -> "Target | None":
    """The plan target a POOL member compiled to, or None when ``to_plan``
    dropped it.

    The occurrence suffix is chosen the way ``to_plan._identify`` chose it:
    the first member key not yet issued in this pool. ``to_plan`` drops a
    member with no coordinates BEFORE keying it, so a miss here issues no key
    either, or every later copy of a name would be looked up one suffix too
    far. The name has to match as well as the id, because a member literally
    named "M31#1" has the same key as the second M31 (``identity.member_key``),
    and when that member is the one dropped the id alone would hand it the
    second M31's frames."""
    occurrence = 0
    while identity.member_key(name, occurrence) in used:
        occurrence += 1
    target = plan_by_id.get(identity.member_id(flow_id, node_id, name,
                                               occurrence))
    if target is None or target.name != name:
        return None
    used.add(identity.member_key(name, occurrence))
    return target


def _panel(target: "Target | None", name: str, counts: dict[str, int], *,
           at: tuple[int | None, int | None]) -> dict:
    """One panel's entry. ``at`` is its ``(row, col)``: ``(0, 0)`` for a
    single target, a mosaic panel's own place, ``(None, None)`` for a pool
    member, which has no place in any grid."""
    steps: list[dict] = []
    for step in (target.steps if target is not None else []):
        # Capped at the count: frames past it are real subs on a live step,
        # but a step cannot owe a negative number, and ``Session.remaining``
        # floors at zero for the same reason.
        banked = min(step.count, counts.get(step.id, 0))
        steps.append({"step_id": step.id, "filter": step.filter,
                      "frame_type": step.frame_type,
                      "exposure_s": step.exposure_s, "count": step.count,
                      "banked": banked, "owed": step.count - banked})
    return {"target_id": target.id if target is not None else None,
            "name": target.name if target is not None else name,
            "row": at[0], "col": at[1],
            "banked": sum(s["banked"] for s in steps),
            "owed": sum(s["owed"] for s in steps),
            "total": sum(s["count"] for s in steps),
            "steps": steps}


def _orphaned(plan: "SequencePlan", session: "Session | None") -> dict:
    """Frames on steps no plan step has, and how many steps they sit on.

    A frame on a SKIPPED panel is not one (S3, spec 5.9): the panel's
    ``skipped`` entry shows it, and re-enabling the panel brings it back.
    It is recognised by its target id, in the set of target ids the plan
    skips, read by ``continuation.plan_skipped_ids``, the function
    ``plan_replace_report`` reads it by, so the card and CONTINUE's
    dropped-steps question agree about which frames are lost by
    construction. That now includes a block whose every panel is skipped,
    which has no group and whose panels the plan names in its own
    ``skipped_ids`` (#335); before, CONTINUE counted that block's frames as
    dropped while this, reading the compile's skip list, showed them held.
    The blocks' ``skipped`` entries list the same ids, so a frame is shown
    in one place, never as held and lost at once. A plan that skips nothing
    reads as it always did."""
    if session is None:
        return {"frames": 0, "steps": 0}
    skipped = plan_skipped_ids(plan)
    live = {s.id for t in plan.targets for s in t.steps}
    lost: dict[str, int] = {}
    for f in session.frames:
        if f.step_id not in live and f.target_id not in skipped:
            lost[f.step_id] = lost.get(f.step_id, 0) + 1
    return {"frames": sum(lost.values()), "steps": len(lost)}
