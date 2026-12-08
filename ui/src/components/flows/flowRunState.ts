// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// flowRunState.ts - what a flow's run is doing, read off what the run-mode
// surfaces hold (#189 S5, #449, #451; spec 2.6 run mode, 5.8 holds, 5.9
// CONTINUE, 5.10 published state, 6.9 privacy).
//
// WHAT IT READS. The sessions known to be the open flow's (the slice's
// `flows.sessionIds`: every session a progress answer counted from and the
// one RUN's answer named) say which runs are this flow's; the sequence state
// (`GET /api/sequence/state` and the WS `sequence` event, server
// `SequenceEngine._set_state`) says what the rig is doing now; the progress
// route's answer (`flowsApi.progress`, server `flows/progress.py`) says what
// the flow has banked and which group is a block's. The run-mode sheet, the
// Run button and the run readouts join them, and every join is one of the
// readers below, so the rule for WHEN a run is this flow's, WHICH group is a
// block's and WHAT a panel is doing lives once.
//
// WHEN, FROM THE KNOWN SESSIONS, NEVER FROM THE PROGRESS ANSWER (#449). The
// answer is a cache that every open, save and RUN blanks for a round trip
// (the slice clears it before each re-read), and a failed read leaves blank.
// Run mode read off it let go of a running flow for a round trip after every
// save made during the run, offering DONE over a night in progress, and never
// engaged at all behind a read that failed (422, or a server older than S1).
// The known sessions are kept across all of those.
//
// Pure: no store, no fetch, no React, no clock. Each answers from its
// arguments alone. `flowRunLive` answers a boolean and `groupForBlock` the
// published group itself or null, so a store selector over either wakes a
// component only when the answer changes; `panelStateOf` builds a small
// record per call, so a selector over it should compare its fields (`kind`,
// and `reason` or `run` and `hold`).
//
// IDENTITY, NEVER NAMES. A run is this flow's by SESSION ID: the session the
// engine writes (`state.session.id`) is one the slice knows as the flow's,
// learned from the progress route (`progress.session.id`, server
// `current_for_flow`, the session CONTINUE starts the engine on) or from
// RUN's answer. A live group is a block's by GROUP ID: the block's
// `group_id` (server `progress._mosaic`) is the id the plan minted and the
// engine publishes (`state.group.id`). A name is a label an operator can
// repeat: two TARGET blocks may both be called "M31", and a run of one must
// never light up the other's panels.
import { runIsLive } from "../../lib/lastSessionFrame";
import type { SequenceGroupState, SequenceState } from "../../types";

/** No session known. Shared, so a selector that answers it twice answers the
 *  same object. */
const NONE: readonly string[] = [];

/** The sessions known to be the OPEN flow's, from the flows state: its
 *  `sessionIds` while a record is open, and none while none is (a list left
 *  behind by a write that cleared only the record belongs to no flow).
 *
 *  The one way every reader asks, so the store's list is read the same at
 *  both Target modal doors, the RUN button, the readouts and the slice's
 *  own live refresh. Structural, so this module takes no import from the
 *  slice; `sessionIds` is optional so a hand-built state without it reads
 *  as knowing none. */
export function knownSessions(
  flows: { record: unknown; sessionIds?: readonly string[] } | null | undefined,
): readonly string[] {
  if (!flows || !flows.record) return NONE;
  return Array.isArray(flows.sessionIds) ? flows.sessionIds : NONE;
}

/** Is the rig's run this flow's run, and live?
 *
 *  True only when the sequence state is a live run (`runIsLive`: running,
 *  paused, holding for cloud or winding down from an abort, each of which is
 *  still the run) AND the session that run writes is one of `known`, the
 *  sessions known to be this flow's (`knownSessions`). Another flow's run, a
 *  run that has ended, a flow with no session known (never run, or not yet
 *  answered for) and an empty id are all false: an empty id names no
 *  session, so finding one in the list would say nothing. */
export function flowRunLive(known: readonly string[] | null | undefined,
                            sequence: SequenceState | null | undefined): boolean {
  const running = sequence?.session?.id;
  if (typeof running !== "string" || running === "") return false;
  return runIsLive(sequence) && Array.isArray(known) && known.includes(running);
}

/** How long `flows.run.phase`'s optimistic guess is trusted ON ITS OWN, past
 *  the moment `flowsRun` stamped `startedAt` (#647). Past this window the
 *  display defers to the server's own answer alone, whether or not
 *  `flowsSlice.ts`'s own `onSequence` clear has already landed - belt and
 *  braces, since that clear fires only once the server has actually reported
 *  the run over, and a dropped or delayed publish must not leave a STOP
 *  label live forever either.
 *
 *  THE ONE DEFINITION (#716). Both the RUN button (`flowRunControls.tsx`) and
 *  the autosave's "is a run of this flow live" read (`flowsSlice.ts`) believe
 *  the latch for this long; this module is the one both can import without a
 *  cycle, so the number lives here and nowhere else
 *  (wp15uBridgeConstant.test.ts pins that). Not imported from `NowEmpty.tsx`'s
 *  `RUN_PHASE_GRACE_MS`: that constant answers a different question (divert
 *  navigation to Now), and importing a next/ screen's module into this shared
 *  classic code would couple the two for no reason beyond sharing a number. */
export const RUN_PHASE_BRIDGE_MS = 20_000;

/** True while the engine still owns the rig, from `flows.run.phase` (the
 *  client's own OPTIMISTIC latch, never the server's own answer - that is
 *  `flowRunLive` above).
 *
 *  `stopping` counts: the engine publishes "aborting" the moment teardown
 *  starts and only says stopped once the rig has, so a button that flipped
 *  back to RUN here would offer to start over a moving mount.
 *
 *  LIVES HERE, NOT IN `flowRunControls.tsx` (moved at W5 integration, #647):
 *  `flowsSlice.ts`'s own `onSequence` needs it too, to clear a finished run's
 *  `phase` back to idle the moment the server reports the run over, and this
 *  module is the one both can import without a cycle (`flowRunControls.tsx`
 *  imports FROM `flowsSlice.ts`). Re-exported from `flowRunControls.tsx` so
 *  every existing import of it keeps resolving. */
export function isRunPhaseLive(phase: string): boolean {
  return phase === "running" || phase === "holding" || phase === "stopping";
}

/** Did this write of the sequence state END a live run, whoever's it was?
 *
 *  True when the run was live (`runIsLive`: running, paused, holding for cloud or
 *  winding down from an abort) in `prev` and is not in `next`. NOT a question
 *  about flows: no session, no open record and no `knownSessions` are read, which
 *  is the point (#717). `onSequence`'s own test of a run's end asks whether the
 *  ended session is one the OPEN flow knows, and `knownSessions` answers none
 *  while no flow is open, so a run that ended with the editor closed (or with
 *  another flow open) never reached the latch.
 *
 *  Only a live-to-not-live write counts. A write inside a run (a frame, a hold
 *  starting, paused to aborting), the engine's first publish (idle to running)
 *  and a terminal state that nothing live preceded (a reconnect's snapshot of
 *  last night's run) end nothing: each of those can arrive just after
 *  `flowsRun` set a latch for a start the engine has not published yet, which
 *  is the very window the latch exists to bridge. */
export function liveRunEnded(prev: SequenceState | null | undefined,
                             next: SequenceState | null | undefined): boolean {
  return runIsLive(prev) && !runIsLive(next);
}

/** Should the client's optimistic `flows.run.phase` be let go for this write of
 *  the sequence state (#717)? `phase` is the latch now, `ownFlowRunEnded` the
 *  slice's long-standing test (the ended run's session is one the OPEN flow
 *  knows), `prev` and `next` the sequence before and after the write.
 *
 *  The latch is `flowsRun`'s guess, written the instant its POST returns and
 *  never confirmed by anything server-side, and four readers take it raw with
 *  no bridge of their own (`FlowEditor`, `FlowWireLayer`, `FlowWires`,
 *  `FlowCanvasToolbar`): a stale 'running' draws a flow with no run as one with
 *  its wires marching. So it ends when the open flow's own run ended (as before)
 *  OR when any live run ended (`liveRunEnded`), with a flow open or not.
 *
 *  An already-idle latch answers false, so a subscription that runs on every
 *  sequence write does not rewrite `flows.run` on every status tick. */
export function runLatchEnds(phase: string, ownFlowRunEnded: boolean,
                             prev: SequenceState | null | undefined,
                             next: SequenceState | null | undefined): boolean {
  return isRunPhaseLive(phase) && (ownFlowRunEnded || liveRunEnded(prev, next));
}

/** The published group of the block whose `group_id` is `groupId`, or null.
 *
 *  The engine publishes `state.group` only while the target it is on belongs
 *  to a group (spec 5.10), so this is the group a live run is shooting, and
 *  it is the block's only when its id IS the block's `group_id`. Never by
 *  name (see the header). Null when the run is not live: the last publish of
 *  a finished run still carries the group it ended on, and a panel that
 *  group names is not being shot. Null too for a block with no plan group
 *  (`group_id` null: every panel skipped) and for a single target's block
 *  (no `group_id` at all), neither of which any run publishes. A POOL's
 *  state is no mosaic block's: its candidates are no panels. */
export function groupForBlock(sequence: SequenceState | null | undefined,
                              groupId: string | null | undefined): SequenceGroupState | null {
  if (typeof groupId !== "string" || groupId === "") return null;
  if (!runIsLive(sequence)) return null;
  const group = sequence?.group;
  if (!group || typeof group !== "object" || group.kind === "pool") return null;
  return group.id === groupId ? group : null;
}

/** The published group of the POOL block whose `group_id` is `groupId`, or
 *  null (#1336): `groupForBlock`'s counterpart for the one kind it refuses.
 *
 *  Same rules: live run only, by id and never by name, null for an empty id.
 *  It answers only a group of kind "pool", so a mosaic's state is never a
 *  pool's, as a pool's is never a mosaic's. The engine publishes `state.group`
 *  only while the scheduler is on one of the group's members, so a pool that
 *  is not the active group has none here. */
export function poolGroupForBlock(sequence: SequenceState | null | undefined,
                                  groupId: string | null | undefined): SequenceGroupState | null {
  if (typeof groupId !== "string" || groupId === "") return null;
  if (!runIsLive(sequence)) return null;
  const group = sequence?.group;
  if (!group || typeof group !== "object" || group.kind !== "pool") return null;
  return group.id === groupId ? group : null;
}

/** The set-aside of the group of kind `kind` whose id is `groupId`, read from
 *  `state.group_set_aside` and so whichever group the scheduler is on (#1355),
 *  as a group carrying those rows and nothing else; null when there is none.
 *
 *  `groupForBlock` and `poolGroupForBlock` answer only for the ACTIVE group
 *  and keep that contract; a caller that must also show a group the scheduler
 *  is not on asks this one when they answer null. Same rules: live run only,
 *  by id and kind, never by name, null for an empty id. The rows carry no
 *  reason (the list holds none, spec 6.9), and `panel` is null, so
 *  `panelStateOf` answers a set-aside state for a listed member and nothing
 *  else: no shooting or current state is invented for a group the run is not
 *  on. */
export function asideOnlyGroup(sequence: SequenceState | null | undefined,
                               groupId: string | null | undefined,
                               kind: "mosaic" | "pool"): SequenceGroupState | null {
  if (typeof groupId !== "string" || groupId === "") return null;
  if (!runIsLive(sequence)) return null;
  const entry = sequence?.group_set_aside?.find((e) => e.id === groupId && e.kind === kind);
  if (!entry) return null;
  return {
    id: entry.id, name: "", kind, mode: "sequential", panel: null,
    visit_elapsed_s: 0, panels_done: 0, panels_total: 0,
    set_aside: entry.set_aside.map((a) => ({ reason: "", ...a })),
    skipped: [], meridian_wait: false,
  };
}

/** The live run states in which the group's panel is the current one and no
 *  exposure of it is being made: `runIsLive`'s three states besides
 *  "running". */
export type HeldRun = "paused" | "holding" | "aborting";

/** What a panel is doing in the live run, when that is something to draw.
 *
 *  CURRENT is the panel the group is on while the run is paused, holding or
 *  winding down from an Abort (#451): it is still the panel the visit is on,
 *  so it is drawn as the current one, and nothing is exposing it, so it is
 *  never worded as shot. `run` is the run's state, and `hold` the engine's
 *  reason for a hold ("clouds") while `run` is "holding", null otherwise.
 *
 *  `forNow` (#573, #534 follow-up, backlog ruling D-07) is `panelStateOf`'s
 *  read of the record's `for_now`: true for a centring set-aside that may
 *  still expire tonight, false for one that lasts the rest of the night.
 *  OPTIONAL HERE, not on the wire (`SequenceGroupState.set_aside` always
 *  carries it): a `PanelRunState` built by hand, by a caller that predates
 *  #573, carries none, and reads as not for now, PANELS' wording before
 *  this change. */
export type PanelRunState =
  | { kind: "shooting" }
  | { kind: "current"; run: HeldRun; hold: string | null }
  | { kind: "set_aside"; reason: string; forNow?: boolean };

/** What `panelStateOf` reads of the run: the sequence state's `state` and,
 *  for a hold, its `hold`. The sequence state itself is one. */
export type PanelRunSource = Pick<SequenceState, "state" | "hold">;

/** What the panel labelled `label` ("<row>-<col>", counted from 1, the
 *  engine's label) is doing in `group`, or null when it is doing nothing to
 *  draw (waiting its turn, done, or no group). `run` is what the run is
 *  doing (the sequence state the group came from).
 *
 *  SET ASIDE first, with the engine's reason in its own words: a panel set
 *  aside stays set aside, whatever else the group or the run is doing (spec
 *  6.7). `forNow` carries the record's `for_now` (#573, #534 follow-up,
 *  backlog ruling D-07): true for a centring set-aside that may still
 *  expire tonight, false for one that lasts the rest of the night. PANELS
 *  words the two differently; this reader only passes the flag through.
 *
 *  Then the panel the group names as current (`group.panel`), and never
 *  while the group waits on the meridian rule (`meridian_wait`). The panel
 *  a waiting group names is the last one it shot, or the one it is hopping
 *  to at the crossing, and neither is being shot. The answer is then the
 *  same for an operator, who is served that panel, and a viewer, who is
 *  not (spec 5.10: `panel` and `pass` are withheld across the wait), so the
 *  reader adds nothing to what either is allowed to see.
 *
 *  THE CURRENT PANEL IS SHOOTING ONLY WHILE THE RUN IS "running" (#451).
 *  The engine publishes the group through a pause, a cloud hold and an
 *  Abort's wind-down (each is still the run, `runIsLive`), and the panel it
 *  names is the visit's; but a paused run lets the frame it has open end
 *  and then waits at the frame boundary, a hold takes unsaved check frames
 *  and darks, never a sub of the panel, and an Abort is ending the
 *  exposure. So those three answer CURRENT with the
 *  run's state, worded by the state and never by `hold`: an Abort pressed
 *  in a cloud hold publishes "aborting" with the hold's `hold: "clouds"`
 *  still riding it (#513), and that run is stopping. Any other state (a
 *  run that has ended, or none) shoots nothing: null.
 *
 *  `run` IS REQUIRED. Until the S7 integration it could be left out, and a
 *  caller that did got S5's `shooting` for the current panel: framingModel
 *  `runPanelsOf`, which draws the Target modal's panels, asked that way, so
 *  the modal still said "shooting now" through a pause, a cloud hold and an
 *  Abort's wind-down. It passes the sequence state now and draws CURRENT with
 *  the corner ticks (`panelDrawState`), and a caller that forgets the state
 *  is a type error rather than a panel worded as shot. A `run` given as null
 *  is a run nobody knows, which shoots nothing. */
export function panelStateOf(label: string,
                             group: SequenceGroupState | null | undefined,
                             run: PanelRunSource | null): PanelRunState | null {
  if (!group || typeof group !== "object") return null;
  const aside = Array.isArray(group.set_aside)
    ? group.set_aside.find((a) => a && a.panel === label)
    : undefined;
  if (aside) {
    return { kind: "set_aside", reason: typeof aside.reason === "string" ? aside.reason : "",
             forNow: aside.for_now === true };
  }
  if (group.meridian_wait) return null;
  if (typeof group.panel !== "string" || group.panel !== label) return null;
  const state = run?.state;
  if (state === "running") return { kind: "shooting" };
  if (state === "paused" || state === "aborting") return { kind: "current", run: state, hold: null };
  if (state === "holding") {
    return { kind: "current", run: state, hold: typeof run?.hold === "string" && run.hold ? run.hold : null };
  }
  return null;
}
