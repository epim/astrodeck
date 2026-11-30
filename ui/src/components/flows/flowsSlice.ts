// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// flowsSlice.ts — the Flows domain's state and the actions that write it.
//
// It lives in its own module rather than inline in store.ts for one practical
// reason: store.ts is 2200 lines and shared by every surface in the app, and a
// 300-line addition to it is 300 lines of merge surface for anyone else working
// in ui/. store.ts gains one field, one action block and a spread.
//
// THE WRITE DISCIPLINE IS LOAD-BEARING. The README requires that a node-status
// tick re-render ONE node, not the canvas. That holds only because every writer
// below replaces exactly one sub-object and leaves its siblings' identities
// alone — a pan must not change `graph`, and a status tick must not change
// `pan`. Zustand compares a selector's RESULT, so a selector reading
// `s.flows.statuses[id]` returns a string and is exact; one reading
// `s.flows.graph` is exact only because nothing but a graph edit rewrites it.
// A convenience writer that rebuilt the whole `flows` object would silently
// re-render every subscriber and nothing would fail.
import { apiErrorPayload } from "../../lib/apiError";
import type { DisarmedSession } from "../../lib/disarmed";
import { flowsApi } from "../../lib/flowsApi";
import type {
  FlowCard, FlowFolder, FlowProgress, FlowRunFlags, FlowRunSession, FlowUnmapped,
} from "../../lib/flowsApi";
import { runIsLive } from "../../lib/lastSessionFrame";
import { isTransientLoadError, retryTransient, type LoadRetry } from "../../lib/retryLoad";
import type { SequenceState, ToastLevel } from "../../types";
import { isRunPhaseLive, knownSessions, RUN_PHASE_BRIDGE_MS, runLatchEnds } from "./flowRunState";
import { NODE_DEFS, createParams } from "./nodeDefs";
import { fitView, type Rect } from "./geometry";
import {
  flowLoopRefusal, laneMismatchRefusal, portKindOf, SELF_WIRE_REFUSAL,
} from "./flowLoop";
import {
  NEXT_PORT, PASS_PORT, isMultiPanel, laneTail, ownerOf, panelLane, withLoop,
} from "./panelLane";
import { acceptCounts } from "./countsNotice";
import {
  COUNTS_MIGRATION_KEY, FLOW_COALESCE_MS, FLOW_HISTORY_CAP, FLOW_HISTORY_EMPTY,
  FLOW_SETTINGS, RUN_UNSAVED_EXAMPLE_REASON, historyOf,
} from "./flowsTypes";
import type {
  FlowCalHealth, FlowCommitKey, FlowCompileResult, FlowEdgeRec, FlowGraphRec,
  FlowHistory, FlowLogLine, FlowNodeRec, FlowNodeType, FlowPhoneTab,
  FlowReanchored, FlowRecordRec, FlowRunState, FlowScreen, FlowSelection,
  FlowSettingKey, FlowSnapshot, PendingWire, TonightTab,
} from "./flowsTypes";

/** Ring size for the run log. README §"State management" says ~120. */
export const LOG_RING = 120;

/** The fewest milliseconds between two LIVE progress re-reads (#214): the ones
 *  a frame landing on the open flow's run starts. Each read compiles the flow
 *  and scans its session on the server, and a run of 10 s subs would otherwise
 *  ask six times a minute to move a card decoration by one. Thirty seconds
 *  keeps the chip within a frame or two of the ledger at any sub length. The
 *  read when the run ENDS is not held to it: it is the one that makes the
 *  final count right. */
export const LIVE_PROGRESS_MIN_MS = 30_000;

/** The quiet an edit must be followed by before the flow saves itself (#688
 *  part 2, WP-99): 2000 ms after the LAST edit, so a burst (a node dragged, a
 *  param typed into) is one PUT and a pause is what ends it. Never a timer for
 *  a retry: see `autosaveFire`. */
export const AUTOSAVE_QUIET_MS = 2000;

/** The end of the flow-log line an autosave that did not keep the edit says
 *  (`could not autosave: <reason>; <this>`): the ruling that a failed PUT is
 *  retried only on the next edit, never on a timer, so a server 422 does not
 *  loop, stated where the operator reads it. */
export const AUTOSAVE_RETRY_NOTE = "it is tried again after your next edit";

/** The toast title when `flowsOpen` refuses to replace the open flow (#450).
 *  The same words the #/next doors (openFlow.ts `FLOW_OPEN_FAILED`) and the
 *  wizard put on a failed open, so the store's toast model coalesces a
 *  caller's own report of the same press onto this one instead of stacking
 *  two cards about one tap. It says what did NOT happen: the dangerous
 *  reading of a silent refusal is that the other flow opened. */
export const FLOW_NOT_OPENED = "That flow did not open";

/** Why `flowsOpen` refused (#450): the flow open in the editor holds edits
 *  that its save, made first, did not keep, and replacing it would drop them.
 *  The wizard said this first, for its own two doors (`openSaved`); since the
 *  rule moved into the store, every door says it. */
export const FLOW_OPEN_OVER_UNSAVED =
  "The flow open in the editor has edits that did not save, and opening this one would drop them. Save or close that flow first.";

/** Why `flowsRun` refused when the save it made first did not keep the edit
 *  (#688): the PUT failed, or an edit landed while it was out. It follows
 *  `could not start: ` on the flow log, like every other refusal of a start.
 *  An example flow, whose save is never sent, is refused with
 *  `RUN_UNSAVED_EXAMPLE_REASON` instead. */
export const RUN_NOT_SAVED_REFUSAL = "this flow has unsaved changes that did not save";

/** The toast title for a RUN that sent nothing because of what came first
 *  (#688): the save that did not keep the edit, or a flow that was closed
 *  while it was being saved. A refusal on the flow log alone reads as a press
 *  that missed, as `FLOW_NOT_OPENED` says of an open. */
export const RUN_NOT_STARTED = "Run not started";

/** No session known: one shared empty list, so writing it twice is no
 *  change of identity. */
const NO_SESSIONS: readonly string[] = [];

/** `ids` with `sid` added, or `ids` itself, the same array, when `sid` names
 *  no session or is already there: `sessionIds` keeps its identity unless it
 *  learns something, so a selector over it wakes nobody for nothing. */
function withSession(ids: readonly string[], sid: unknown): readonly string[] {
  return typeof sid !== "string" || sid === "" || ids.includes(sid) ? ids : [...ids, sid];
}

export interface FlowsUiState {
  screen: FlowScreen;
  phoneTab: FlowPhoneTab;
  query: string;
  folderChip: "all" | "mine" | "examples";
  /** Independent booleans, not one enum: Overlay owns its own focus trap and
   *  stacking, so "which overlay is open" is not a single-valued question. */
  tonightOpen: boolean;
  tonightTab: TonightTab;
  wizardOpen: boolean;
  /** The one-screen "pick a target, tick the filters, go" sheet. Independent of
   *  `wizardOpen` for the reason above: two overlays are two questions. */
  quickOpen: boolean;
  /** The flow that was just created, so the library that reloads under the
   *  operator can say which row is theirs. Cleared when they open something --
   *  a highlight that outlives the moment it explains becomes decoration. */
  highlightId: string | null;
  paletteOpen: boolean;
  notesOpen: boolean;
  logOpen: boolean;
}

export interface FlowsState {
  // ── library
  cards: FlowCard[];
  folders: FlowFolder[];
  libraryLoaded: boolean;
  /** Why the last OPEN or SAVE failed or was refused (`flowOpenFailure` and
   *  the autosave note read it). Written by `flowsOpen`, `flowsSave` and
   *  `flowsCloseEditor`. The library load never SETS it: the load has its own
   *  field below, so a retrying or failed load can neither hide an open's or a
   *  save's reason nor be reported as one (#877). A load's success only
   *  CLEARS a reason that was already there when it started, and the library
   *  screens' dismiss control clears it (`flowsDismissLibraryError`, #919). */
  libraryError: string | null;
  /** Why the library LOAD failed (`flowsLoadLibrary`), and only that. Cleared
   *  by the load's success; untouched while it retries. */
  libraryLoadError: string | null;
  /** Set while flowsLoadLibrary waits to ask again after a transient failure (#859). */
  libraryRetry: LoadRetry | null;
  /** True from the start of flowsLoadLibrary to its end, waits included. Read
   *  LIVE (getState) by the re-ask gates, so a re-ask never stacks on a load. */
  libraryLoading: boolean;

  // ── the open flow
  record: FlowRecordRec | null;
  graph: FlowGraphRec;
  dirty: boolean;
  /** True while a PUT of the open flow is out, whoever asked for it: the
   *  autosave, a SAVE press, a way out of the editor, TONIGHT or RUN. It is
   *  the SAVING word both editors' pills draw (`saveStateWord`), and it
   *  follows the newest PUT, so two overlapping saves stay SAVING until the
   *  second settles. It says nothing about whether the flow is stored:
   *  that is `dirty`, which a PUT that fails leaves true. */
  saving: boolean;

  // ── selection and editing are SEPARATE, per the README.
  //    On desktop the inspector follows `sel`. On tablet and phone only the
  //    edit glyph sets `editNode`, and only `editNode` opens the sheet. Merging
  //    them would make every tap on the canvas open a sheet over the graph.
  sel: FlowSelection | null;
  editNode: string | null;

  /** What the open flow's edits can be taken back to, and what an undo has
   *  set aside for a redo (#688 part 3, WP-117). Written by `commit`, the one
   *  choke point of an edit, and by `flowsUndo` and `flowsRedo`. Emptied by an
   *  open and a close, and by nothing else: NOT by a save, because the
   *  autosave fires two seconds after the last edit and an undo that stopped
   *  at it would reach back two seconds. A flow made by the wizard arrives
   *  through an open, so its first graph is not undoable. */
  history: FlowHistory;

  // ── viewport, its own sub-object so a pan re-renders no node
  pan: { x: number; y: number };
  zoom: number;

  // ── wiring in flight
  wire: PendingWire | null;
  tapWire: { from: string; fromPort: string } | null;

  // ── run
  statuses: Record<string, string>;
  run: FlowRunState;
  logs: FlowLogLine[];

  // ── server-derived
  /** The newest compile answer in hand, with the graph it describes
   *  (`FlowCompiled.from`), or null before the first; an open clears it, a
   *  close does not (its graph is then the empty one). It can be
   *  STALE: an edit made since that compile started is not in it, so a
   *  reader that must not draw last round's verdict as this one's asks
   *  `compiledIsCurrent`. Written by `flowsCompile`, which runs when a flow
   *  opens, after the modal's DONE or LOOP PANELS, after a successful save
   *  (#356), and when Tonight is read over a graph it was not made from
   *  (#688). */
  compiled: FlowCompiled | null;
  compiling: boolean;
  tonight: Record<string, unknown> | null;
  tonightLoading: boolean;
  tonightError: string | null;
  /** The same as libraryRetry, for flowsFetchTonight's GET. */
  tonightRetry: LoadRetry | null;
  /** True when tonightError came from a transient failure (isTransientLoadError).
   *  Only such an error is re-asked on websocket-up or tab-visible. */
  tonightErrorTransient: boolean;
  calHealth: FlowCalHealth | null;
  /** The OPEN flow's `GET /api/flows/{id}/progress` answer, or null whenever
   *  none is in hand for this record: before the first answer lands, after a
   *  failed read, and from the moment an open, a save or a new run starts a
   *  re-read (`fetchProgress`, private to createFlowsActions). A LIVE re-read,
   *  started by a frame landing on this flow's run (#214), leaves it in place
   *  until its answer lands.
   *  Cards read it only through `progressChip` (flowProgress.ts).
   *
   *  NEVER ASKED WHETHER THE FLOW IS RUNNING (#449). It is a cache of a route
   *  answer that every open, save and RUN blanks for a round trip, and a
   *  failed read leaves blank; whose run the rig is on is a fact about the rig
   *  that holds across all of those. That question is `sessionIds`'. */
  progress: FlowProgress | null;
  /** The session ids known to be the OPEN flow's: the one each progress answer
   *  counted from, and the one `flowsRun`'s answer named. The rig's live run is
   *  this flow's when its session is one of these, which is how the live
   *  refresh (#214), run mode at both Target modal doors, the RUN button and
   *  the run readouts decide it (flowRunState `flowRunLive`, over
   *  `knownSessions`).
   *
   *  A LIST, NOT THE LATEST ONE, because both sources are needed and neither
   *  may overwrite the other. RUN names its session before any answer does
   *  (START OVER, a first night), and a run started elsewhere (ResumeArm on
   *  night two, another browser) is known only by an answer, which a save
   *  clears for the length of one read (#449). A session id is minted once per
   *  session, so every id that was ever this flow's still is.
   *
   *  So nothing within one flow drops an id: not a save, not a failed read,
   *  not a run ending. The list goes when no flow is open (a close, the
   *  sign-out gate's reset of `flows`: a session id is a fact about the rig,
   *  and nothing keeps one behind the login screen) and is replaced, in the
   *  same write as the record, when ANOTHER flow opens: flow A's session
   *  running while flow B is open is not B's run. Readers go through
   *  `knownSessions`, which also answers none while no record is open. */
  sessionIds: readonly string[];
  /** The counts note the server's read carried when the OPEN flow was opened
   *  (`migrated` entry `counts`, spec Revision 2 ruling 2), with the dormant
   *  addendum when the route added it; null when the read carried none.
   *
   *  KEPT, NOT LOGGED (S4 orchestrator ruling 8). It is a standing fact about
   *  the flow, which both editors show as one persistent line
   *  (`countsNotice`), and a log line scrolls away. Read only through
   *  `countsNotice(graph, countsNote)`: the GRAPH decides whether the line
   *  shows, so a save that switches the counts takes it down without a
   *  reopen, and this note adds only the addendum. Replaced on every open,
   *  cleared on close, left alone by a save. */
  countsNote: string | null;

  ui: FlowsUiState;
}

/** A compile answer as the slice keeps it: the server's answer, and `from`,
 *  the graph object the compile request SENT, which is the graph the answer
 *  describes (#356).
 *
 *  THE SENT OBJECT, NOT THE ONE ON SCREEN WHEN THE ANSWER LANDS. An edit
 *  made inside the compile's round trip is not in the answer, and stamping
 *  it with the graph on screen at landing would pass last round's verdict
 *  off as this one's. Identity is enough, for the reason `flowsSave` gives:
 *  every edit replaces the graph object (`touch`), and so does a save that
 *  writes the server's counts switch in.
 *
 *  OPTIONAL only so that a caller that seeds `compiled` by hand (a test's
 *  store, an older fixture) still type-checks; `flowsCompile` always writes
 *  it, and an answer without it is never current. */
export type FlowCompiled = FlowCompileResult & { from?: FlowGraphRec };

/** True when `compiled` is the answer for the graph on screen now: it was
 *  compiled from this very graph object, and no edit has landed since. A
 *  reader of `flows.compiled` that must not show a stale answer (the loop
 *  chip's count, #356) asks this rather than `dirty`, which says whether
 *  the graph is SAVED, not whether it was COMPILED: DONE's compile is of an
 *  unsaved draft, and an edit then SAVE is saved before its compile lands. */
export function compiledIsCurrent(f: Pick<FlowsState, "compiled" | "graph">): boolean {
  return f.compiled != null && f.compiled.from === f.graph;
}

/** The library load FAILED and nothing is asking now (#859): the gate the
 *  three library screens' re-ask (websocket up, tab visible) reads. Callers
 *  pass the LIVE state (`useStore.getState().flows`) at event time, so a
 *  second handler in the same event sees the first one's `libraryLoading`
 *  and does nothing. */
export function libraryFailedIn(f: FlowsState): boolean {
  return !!f.libraryLoadError && !f.libraryLoaded && !f.libraryLoading;
}

export const FLOWS_INIT: FlowsState = {
  cards: [], folders: [], libraryLoaded: false, libraryError: null,
  libraryLoadError: null, libraryRetry: null, libraryLoading: false,
  record: null, graph: { nodes: [], edges: [] }, dirty: false, saving: false,
  sel: null, editNode: null, history: FLOW_HISTORY_EMPTY,
  // The prototype opens at this pan/zoom; a fresh canvas that started at 1.0/0,0
  // shows the first node hard against the corner.
  pan: { x: 24, y: 12 }, zoom: 0.92,
  wire: null, tapWire: null,
  statuses: {},
  run: { phase: "idle", startedAt: null, etaS: null, curStage: "—", frames: 0,
         frameGoal: null, acceptedUnmapped: [] },
  logs: [],
  compiled: null, compiling: false,
  tonight: null, tonightLoading: false, tonightError: null,
  tonightRetry: null, tonightErrorTransient: false,
  calHealth: null,
  progress: null,
  sessionIds: NO_SESSIONS,
  countsNote: null,
  ui: { screen: "library", phoneTab: "flow", query: "", folderChip: "all",
        tonightOpen: false, tonightTab: "timeline", wizardOpen: false,
        quickOpen: false, highlightId: null,
        paletteOpen: false, notesOpen: false, logOpen: false },
};

export interface FlowsActions {
  /** Reads the flow list and folders. A transient failure is asked again by
   *  itself (#859) unless `retry: false`: a reload after a write the operator
   *  already made (a close, a quick flow) asks once, as before, so nothing
   *  that awaits it waits through the retries. */
  flowsLoadLibrary: (options?: { retry?: boolean }) => Promise<void>;
  /** Opens flow `id` into the editor's state, replacing the open record.
   *
   *  A DIRTY OPEN RECORD OF ANOTHER ID IS SAVED FIRST (#450), and when that
   *  save does not keep its edits the open is REFUSED: nothing is read,
   *  nothing is replaced, and the refusal is said (`FLOW_OPEN_OVER_UNSAVED`,
   *  in a toast and in `libraryError`, where `openFlowById`'s callers read
   *  why an open did not land). A read-only Example is not saved first (the
   *  server refuses it) and is replaced as a close replaces it, and a SAVE
   *  already out carrying exactly the graph on screen is neither sent again
   *  nor waited on (#215's stale completion covers its answer).
   *
   *  Resolves once the record is in, or once the open failed or was refused,
   *  having written `libraryError` either way; it never rejects. */
  flowsOpen: (id: string) => Promise<void>;
  /** Takes down the "could not open or save a flow" line the library screens
   *  draw from `libraryError` (#919). Nothing else clears it between opens: a
   *  failed open's or save's text otherwise sits under a healthy list until
   *  the next open that reaches a read. */
  flowsDismissLibraryError: () => void;
  flowsCloseEditor: () => Promise<void>;
  flowsSave: () => Promise<void>;

  /** Adds a node of `type` at `at`, created with `createParams`, and returns
   *  its new id, so a palette drop can select the node it made or open the
   *  TARGET modal on it (spec 2.1). */
  flowsAddNode: (type: FlowNodeType, at: { x: number; y: number }) => string;
  flowsMoveNode: (id: string, x: number, y: number) => void;
  flowsSetParam: (id: string, key: string, raw: string) => void;
  /** The TARGET modal's DONE (spec 2.5): every param in `patch`, coerced as
   *  `flowsSetParam` coerces, and the block's loop wire placed (`true`),
   *  lifted (`false`) or left (`undefined`) by `withLoop`, in ONE graph
   *  write with one dirty flip, then ONE compile. Resolves when that compile
   *  has answered, which is when the block's card may say it is valid; at
   *  once, with nothing written or compiled, when the node is gone or DONE
   *  changed nothing. */
  flowsApplyFraming: (
    id: string, patch: Readonly<Record<string, string | number>>, loop?: boolean,
  ) => Promise<void>;
  /** Writes one flow-level setting (spec 1.6, `FlowGraph.settings`), keeping
   *  every other key. False, and nothing written, for a key or a value
   *  `FLOW_SETTINGS` does not offer. */
  flowsSetSetting: (key: FlowSettingKey, value: string) => boolean;
  flowsDeleteSel: () => void;
  flowsConnect: (from: string, fromPort: string, to: string, toPort: string) => void;
  flowsSetName: (name: string) => void;
  /** Takes the last edit back (#688 part 3): the graph AND the flow's name go
   *  to what they were before it, the flow is marked edited (so the autosave
   *  sends it), and a compile of the restored graph is asked for. A selection,
   *  edit sheet or half-made wire that names something the restored graph does
   *  not have is cleared. Nothing, not even a write, when there is nothing to
   *  undo. `flowsRedo` is the other direction: what an undo set aside, until
   *  the next edit. Neither is a way to leave the flow's saved state: a save
   *  keeps the history. */
  flowsUndo: () => void;
  flowsRedo: () => void;

  flowsSelect: (sel: FlowSelection | null) => void;
  flowsSetEditNode: (id: string | null) => void;

  flowsSetPan: (pan: { x: number; y: number }) => void;
  flowsSetZoom: (zoom: number, pan?: { x: number; y: number }) => void;
  flowsFit: (rect: Rect) => void;

  flowsBeginWire: (w: PendingWire) => void;
  flowsMoveWire: (to: { x: number; y: number }) => void;
  flowsEndWire: (drop: { nodeId: string; portId: string } | null) => void;
  flowsTapPort: (nodeId: string, portId: string, dir: "in" | "out") => void;

  /** Compiles the graph on screen as a draft into `compiled`, stamped with
   *  that graph (`FlowCompiled.from`). Kept only while newer than the answer
   *  in hand and while its flow is still the one open. Never rejects. */
  flowsCompile: () => Promise<void>;
  /** Reads Tonight for the open flow into `tonight`, AFTER saving the canvas
   *  and waiting for a compile of it (#688): `GET /tonight` describes the
   *  STORED flow, so the edit has to be stored first, and PLAN is the compile,
   *  which must be of the graph on screen. The answer in hand is cleared first
   *  when the flush is about to replace the flow it describes. An answer for
   *  a flow that is no longer open, or that a newer read has superseded, is
   *  dropped. Never rejects.
   *
   *  `{ flush: false }` is a PURE READ: it saves nothing and waits for no
   *  compile, and it keeps the answer in hand, so it describes the flow as
   *  last STORED. For a caller that wants one line from the stored flow and
   *  is not Tonight (the Target modal's campaign line): a READ must not save
   *  (WP-86 ruling), or opening a modal over an edited flow would PUT it and
   *  raise the re-anchor toast outside any Tonight or RUN action. Defaults to
   *  true, which is what Tonight and RUN's doors want. */
  flowsFetchTonight: (options?: { flush?: boolean }) => Promise<void>;
  flowsFetchCalHealth: () => Promise<void>;
  /** Re-read the open flow's progress, keeping the answer in hand until the
   *  new one lands (the live refresh's read, not the clearing one). For a
   *  control that changes what the progress describes without a save or a
   *  frame: the dormant RETRY SET-ASIDE press clears a stored session's
   *  records, and the rows that offered it must follow the server (#1335).
   *  Never rejects. */
  flowsRefreshProgress: () => Promise<void>;
  /** Post the run with `flags` (none by default), AFTER saving the canvas:
   *  the run route runs the STORED flow, and a start that read it before the
   *  edit was stored would run a graph the operator had just replaced (#688).
   *  Null when the run started, or when the refusal has already been written
   *  to the flow log (the edit did not save, or the flow was closed while it
   *  was saving: nothing was posted); otherwise the server's QUESTION,
   *  carrying the flags this request sent so the answer can be re-posted with
   *  `nextRunFlags`. */
  flowsRun: (flags?: FlowRunFlags) => Promise<FlowRunAnswer | null>;

  flowsAppendLog: (msg: string, tone?: FlowLogLine["tone"]) => void;
  flowsSetUi: (patch: Partial<FlowsUiState>) => void;
}

// ─────────────────────────────────────────────── the run route's questions
//
// A 409 from `POST /api/flows/{id}/run` is sometimes a refusal and sometimes a
// QUESTION: the server stating what running would do and waiting for a yes.
// Two kinds of question exist. `unmapped` is about the graph (parts of it the
// engine will not honour). The four below are CONTINUE's (#189 S1, spec 5.9):
// since S1, Run continues the flow's own dormant session, and it asks before
// continuing changes what that session's ledger counts; since #179 it also
// asks before it reopens a finished one.

/** The four CONTINUE questions, in the server's order (`_continue_flow_session`):
 *
 *  - `adopt`: the session was saved before flows kept their step ids, so no
 *    step id is shared; ADOPT re-keys the frames that match exactly one step.
 *  - `recount`: the compile's count mode differs from the session's, and the
 *    ledger is counted by the plan's mode, so every banked frame recounts.
 *  - `dropped_steps`: steps that hold frames are gone from the flow.
 *  - `reopen` (#179): the flow's newest session is COMPLETE and the flow was
 *    edited to owe more; yes reopens it and carries on with what it banked,
 *    START OVER starts a fresh one beside it.
 *
 *  NOT `session_changed`. That 409 says the session moved under the request
 *  (ResumeArm started it) and to press Run again; no flag answers it, so it is
 *  a refusal and goes to the log with the rest. */
export type FlowContinueCode = "adopt" | "dropped_steps" | "recount" | "reopen";
const CONTINUE_CODES: readonly string[] = ["adopt", "dropped_steps", "recount", "reopen"];

export interface FlowContinueQuestion {
  code: FlowContinueCode;
  /** The server's sentence, VERBATIM. It carries the numbers (how many subs,
   *  both totals) the operator is deciding on, and a paraphrase of it would be
   *  the UI claiming something the server did not compute. */
  detail: string;
  /** The session the question is about, or null if the server named none. */
  sessionId: string | null;
}

/** A question from the run route. `flags` is what the request that drew it
 *  SENT, so an answer re-posts `nextRunFlags(answer.flags, yes)` and nothing
 *  already accepted is lost on the way. */
export type FlowRunAnswer =
  | { kind: "unmapped"; unmapped: FlowUnmapped[]; flags: FlowRunFlags }
  | { kind: "continue"; question: FlowContinueQuestion; flags: FlowRunFlags }
  /** Not a question - the run already started. Returned instead of `null`
   *  only when the response named a non-empty `disarmed` list (#643, W5
   *  integration): `flowsRun` used to discard that list on every successful
   *  start, so `flowRunControls.tsx` had no way to show D-04's warning for
   *  `POST /api/flows/{id}/run`, the one `disarmed`-carrying route
   *  `NowEmpty.tsx`'s WP-65 fix could not reach (it does not own this
   *  file). `runAnsweringQuestions` below returns this straight back out as
   *  `RunOutcome.disarmed` rather than treating it as a question to answer. */
  | { kind: "started"; disarmed: DisarmedSession[] };

/** What the operator said yes to: RUN ANYWAY on the graph question, one of the
 *  CONTINUE questions, or START OVER (`fresh`). */
export type FlowRunAcceptance = "unmapped" | FlowContinueCode | "fresh";

const FLAG_FOR: Record<FlowRunAcceptance, keyof FlowRunFlags> = {
  unmapped: "acceptUnmapped",
  adopt: "adopt",
  dropped_steps: "acceptDropped",
  recount: "acceptRecount",
  reopen: "acceptReopen",
  fresh: "fresh",
};

/** The next request's flags: everything `asked` already carried, plus `yes`.
 *
 *  THE ACCUMULATION IS THE POINT. The server asks one question per request
 *  and lifts each only with its own flag, so ADOPT followed by a dropped-steps
 *  CONTINUE must send both: a re-post that carried only the latest answer
 *  would be asked ADOPT again, and one that lost `acceptUnmapped` would be
 *  refused on the graph a second time (`run_flow` asks the graph question
 *  before it looks for a session). Both callers build every re-post here. */
export function nextRunFlags(asked: FlowRunFlags, yes: FlowRunAcceptance): FlowRunFlags {
  return { ...asked, [FLAG_FOR[yes]]: true };
}

/** The CONTINUE question in a 409's payload, or null when it is not one.
 *
 *  The sentence is read off the payload rather than the ApiError's message:
 *  the message has been through `forHumans`, and the question promises the
 *  server's words. A payload with no sentence falls back to the message, so a
 *  malformed 409 still asks rather than turning into "could not start". */
function continueQuestion(
  code: string | undefined, payload: Record<string, unknown> | null, message: string,
): FlowContinueQuestion | null {
  if (!code || !CONTINUE_CODES.includes(code)) return null;
  const detail = typeof payload?.detail === "string" && payload.detail.trim() !== ""
    ? payload.detail : message;
  // `adopt` names its session inside its own block; the other two at the top.
  const adopt = payload?.adopt as { session_id?: unknown } | undefined;
  const sid = payload?.session_id ?? adopt?.session_id;
  return {
    code: code as FlowContinueCode,
    detail,
    sessionId: typeof sid === "string" ? sid : null,
  };
}

const count = (n: number, one: string, many = `${one}s`) =>
  `${n} ${n === 1 ? one : many}`;
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

/** The success answer's `session` block as one flow-log line, or null when
 *  there is nothing to say (an older server sends no block).
 *
 *  Said because CONTINUE is new and silent otherwise: an operator who pressed
 *  Run expecting a fresh night should read that it went into night 3 of an
 *  existing ledger, and how much of that ledger this compile still counts. */
export function sessionLogLine(raw: unknown): string | null {
  if (!raw || typeof raw !== "object") return null;
  const s = raw as Partial<FlowRunSession>;
  const night = num(s.night);
  const kept = num(s.kept);
  const added = num(s.new);
  const dropped = num(s.dropped);
  if (s.continued === false) {
    return added === null
      ? "started a new session"
      : `started a new session: ${count(added, "step")}`;
  }
  if (s.continued !== true || night === null || kept === null || added === null) {
    return null;
  }
  // A reopened FINISHED session says so (#179): the operator who pressed
  // Run on a complete flow should read that it went back into the old ledger.
  let line = `${s.reopened === true ? "reopened the finished session, night" : "continued night"} ${night}: ${count(kept, "step")} kept, ${added} new`;
  if (dropped) line += `, ${dropped} dropped (their subs stay on disk)`;
  const matched = num(s.adopted?.matched);
  if (matched !== null) {
    line += `; adopted ${count(matched, "sub")} from the earlier session`;
    const rest = Array.isArray(s.adopted?.unmatched)
      ? s.adopted!.unmatched.reduce((n, u) => n + (num(u?.frames) ?? 0), 0)
      : 0;
    if (rest > 0) line += `, ${rest} left as they were`;
  }
  return line;
}

/** What this slice's own `get()` can see.
 *
 *  The actions are part of it because several of them call each other -
 *  flowsOpen compiles, flowsCloseEditor saves then reloads - and going through
 *  `get()` rather than closing over a local reference is what makes those calls
 *  hit the LIVE action, including anything a test has replaced. Kept to these
 *  two members so the slice can be exercised without building the whole
 *  AppState. */
export interface FlowsHost extends FlowsActions {
  flows: FlowsState;
  /** The store's ONE toast model (store.ts `enqueueToast`), which the slice
   *  reaches through `get()` like its own actions. OPTIONAL so a miniature
   *  store built without one still runs every action: it gets the flow-log
   *  line alone. The real store always has it. */
  enqueueToast?: (input: FlowToast) => void;
}

/** The part of store.ts's `EnqueueInput` the slice sends. */
export interface FlowToast {
  level: ToastLevel;
  title: string;
  detail?: string;
  source?: string;
}

type SetFn = (fn: (s: FlowsHost) => Partial<FlowsHost>) => void;
type GetFn = () => FlowsHost;

/** The part of the store the live progress refresh watches (#214): the open
 *  flow, and the run the rig is on. `sequence` is optional so a miniature
 *  store without one still type-checks; it simply never sees a run. */
export interface FlowsWatch {
  flows: FlowsState;
  sequence?: SequenceState;
}

/** The one member of zustand's store api the slice uses: the third argument a
 *  state creator is handed. store.ts passes it; a store that does not (every
 *  miniature store built before #214) gets no live refresh and nothing else
 *  changes. */
export interface FlowsStoreApi {
  subscribe(listener: (s: FlowsWatch, prev: FlowsWatch) => void): () => void;
}

/** The session id of the run `seq` describes while that run is live, or null.
 *  Live is `runIsLive`'s: a cloud hold and an abort's wind-down are still the
 *  run, and taking either for its end would spend the end read early. */
function liveSessionOf(seq: SequenceState | undefined): string | null {
  const id = seq?.session?.id;
  return runIsLive(seq) && typeof id === "string" && id !== "" ? id : null;
}

/** `frames_done` when it is a finite number, else null. */
function framesOf(seq: SequenceState | undefined): number | null {
  const n = seq?.progress?.frames_done;
  return typeof n === "number" && Number.isFinite(n) ? n : null;
}

let edgeSeq = 0;
let nodeSeq = 0;
let logSeq = 0;

/** Ids are minted client-side and are only ever local handles — the server
 *  treats a graph as opaque and re-validates edges by id, so a collision with
 *  a server-minted id would silently rewire the graph. Prefixed to make that
 *  impossible rather than unlikely. */
const nextNodeId = () => `n${++nodeSeq}_${Date.now().toString(36)}`;
const nextEdgeId = () => `e${++edgeSeq}_${Date.now().toString(36)}`;

/** Replace one sub-object of `flows`, leaving every sibling's identity alone. */
function patch(s: FlowsHost, next: Partial<FlowsState>): Partial<FlowsHost> {
  return { flows: { ...s.flows, ...next } };
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/** The entries of a record's `migrated` that carry a sentence, as `{key,
 *  note}`, in order. An older server sends no such key, and an entry with no
 *  sentence in it is skipped: printed, it would be a warn line reading
 *  "undefined", which looks like the rig saying something it did not. */
function migrationEntries(rec: FlowRecordRec): { key: unknown; note: string }[] {
  const list = rec.migrated as unknown;
  if (!Array.isArray(list)) return [];
  return list
    .map((m) => (m && typeof m === "object"
      ? { key: (m as { key?: unknown }).key, note: (m as { note?: unknown }).note } : null))
    .filter((m): m is { key: unknown; note: string } =>
      m !== null && typeof m.note === "string" && m.note !== "");
}

/** The sentences a read's `migrated` puts on the flow log, in order: every
 *  one but the counts note, which `countsNoteOf` keeps instead (S4
 *  orchestrator ruling 8). A standing fact logged on every open is noise
 *  beside the persistent line both editors draw for it. */
function migrationNotes(rec: FlowRecordRec): string[] {
  return migrationEntries(rec)
    .filter((m) => m.key !== COUNTS_MIGRATION_KEY)
    .map((m) => m.note);
}

/** The read's counts note (the first, if a server ever sent two), or null. */
function countsNoteOf(rec: FlowRecordRec): string | null {
  return migrationEntries(rec).find((m) => m.key === COUNTS_MIGRATION_KEY)?.note ?? null;
}

/** A param value coerced by the TYPE OF ITS DEFAULT, the rule `flowsSetParam`
 *  and `flowsApplyFraming` share (see flowsSetParam for why). A numeric
 *  default takes a FINITE number, read with `parseFloat` from text, and falls
 *  back to the default on anything else: NaN, and plus or minus Infinity too;
 *  a text default takes text, so a select's value keeps matching its string
 *  options; a key with no default (`angle`, derived, or one this build does
 *  not know) is kept as given.
 *
 *  FINITE, NOT MERELY "NOT NaN" (#358). `parseFloat` reads "Infinity",
 *  "-Infinity" and "1e999" as an infinity, which is not NaN, and
 *  `JSON.stringify` writes an infinity as null: the node showed what was
 *  typed while the save and every compile sent null, which the server reads
 *  as its missing-key default or refuses. */
export function coerceParam(
  base: string | number | undefined, raw: string | number,
): string | number {
  if (typeof base === "number") {
    const v = typeof raw === "number" ? raw : parseFloat(raw);
    return Number.isFinite(v) ? v : base;
  }
  if (typeof base === "string") return String(raw);
  return raw;
}

/** `node`'s params with `patch` coerced into them, or `node.params` itself,
 *  the same object, when no value changes. */
function patchedParams(
  node: FlowNodeRec, patch: Readonly<Record<string, string | number>>,
): FlowNodeRec["params"] {
  const defaults = NODE_DEFS[node.type]?.params ?? {};
  let params = node.params;
  for (const [key, raw] of Object.entries(patch)) {
    const v = coerceParam(defaults[key], raw);
    if (params[key] === v) continue;
    if (params === node.params) params = { ...node.params };
    params[key] = v;
  }
  return params;
}

// ───────────────────────────────────────────────── what a save's answer says
//
// Two things a save can do to the counts that nothing on the canvas shows
// (#189; spec 3.3 and Revision 2, rulings 2 and 3). The server does both in
// `_persist_flow`, so every writer converges, and names them in its answer:
//
//   - `migrated` carries a `counts` entry when the save switched the flow's
//     TARGETs and POOLs to counting accepted subs only. Before the save both
//     editors said it would ("saving this flow switches it"); after it, the
//     log says it did.
//   - `reanchored` lists every block whose framing moved too far for its
//     counts to carry: a raw field edit in the inspector (a nudged RA, a
//     changed field of view) restarts a campaign's counts, and the operator
//     who typed it would otherwise meet that first as CONTINUE's
//     dropped-steps question (5.9), nights later.
//
// One line each, on the flow log both editors draw. Nothing for an answer
// without them: an older server's, and every save that changed neither. A
// re-anchor is also a toast (`reanchorToast`), and the counts switch is also
// written into the graph the editor holds (`acceptCounts`), so the canvas and
// the counts line (`countsNotice`) show what the server now stores.

/** The line for the counts switch. The ruling fixes the UI's words ("now
 *  counts accepted subs only"); the rest says what that changes. */
export const COUNTS_SWITCHED_LINE =
  "this flow now counts accepted subs only; rejected subs no longer count toward any step";

/** Degrees as the arcminutes the modal and the spec speak in: `14.8'`. */
const arcmin = (deg: number): string => `${(deg * 60).toFixed(1)}'`;

/** Why a block re-anchored, in words, from the server's numbers or its reason.
 *  A reason this build does not know gets the one thing every re-anchor has
 *  in common, rather than a guess. */
function reanchorWhy(r: FlowReanchored): string {
  const move = num(r.max_move_deg);
  const limit = num(r.threshold_deg);
  // "Framing", not "panels": a single target re-anchors too (its one panel's
  // corners move when it turns), and "its panels" would misname it.
  if (move !== null && limit === 0) {
    // No camera field recorded means no measure of "a little" (spec 3.3), and
    // "a move under 0.0'" would read as a broken number.
    return `its framing moved ${arcmin(move)}, and with no camera field recorded no move carries counts over`;
  }
  if (move !== null && limit !== null) {
    return `its framing moved ${arcmin(move)}, and its grid carries counts over only for a move under ${arcmin(limit)}`;
  }
  switch (r.reason) {
    case "grid": return "its rows or columns changed";
    case "angle": return "its angle changed between any angle and a set one";
    case "identity": return "it now names a different object";
    default: return "its framing changed";
  }
}

/** True when a save's answer says it switched the counts: a `migrated` entry
 *  keyed `counts`, in either spelling (the spec's bare "counts", or the
 *  record model's MigrationNote object). */
function answerSwitchedCounts(saved: FlowRecordRec): boolean {
  const migrated = saved.migrated as unknown;
  return Array.isArray(migrated) && migrated.some((m) => m === COUNTS_MIGRATION_KEY
    || (m && typeof m === "object" && (m as { key?: unknown }).key === COUNTS_MIGRATION_KEY));
}

/** The flow-log lines a save's answer asks for, in order: the counts switch
 *  (once, however many entries say it), then one line per re-anchored block.
 *  `graph` names the blocks: the saved graph, whose node ids the answer
 *  uses. Read defensively, as `migrationNotes` is: the answer is the network's. */
export function saveAnswerLines(
  saved: FlowRecordRec, graph: FlowGraphRec,
): { msg: string; tone: FlowLogLine["tone"] }[] {
  const lines: { msg: string; tone: FlowLogLine["tone"] }[] = [];
  if (answerSwitchedCounts(saved)) {
    lines.push({ msg: COUNTS_SWITCHED_LINE, tone: "info" });
  }
  const reanchored = saved.reanchored as unknown;
  if (Array.isArray(reanchored)) {
    const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
    for (const r of reanchored as FlowReanchored[]) {
      if (!r || typeof r !== "object") continue;
      // WARN: the operator's banked subs stop counting toward this block.
      lines.push({
        msg: `${blockName(nodes, r.node_id)} starts counting from zero: ${reanchorWhy(r)}. The subs it captured stay on disk.`,
        tone: "warn",
      });
    }
  }
  return lines;
}

/** How the save's announcements name a block: by its TARGET name, or as one
 *  with no name. */
function blockName(nodes: readonly FlowNodeRec[], id: unknown): string {
  const node = nodes.find((n) => n.id === id);
  const name = String(node?.params?.name ?? "").trim();
  return name ? `TARGET "${name}"` : "a TARGET with no name";
}

/** The ONE warn toast a save's answer asks for when it re-anchored any block
 *  (S4 orchestrator ruling 8; spec 3.3: "a raw field edit in the inspector
 *  that restarts counts is announced by a toast"), or null when it
 *  re-anchored none: an older server's answer, and every save that moved no
 *  block too far.
 *
 *  A TOAST AS WELL AS THE LOG LINE, because the log is a strip the operator
 *  opens and the restart is the one thing a save does that costs nights: the
 *  RA they nudged in the inspector is why a campaign's counts start again,
 *  and unsaid they meet it as CONTINUE's dropped-steps question. The log line
 *  (`saveAnswerLines`) keeps each block's reason; the toast names the blocks
 *  once each, however many rows name them. */
export function reanchorToast(saved: FlowRecordRec, graph: FlowGraphRec): FlowToast | null {
  const rows = saved.reanchored as unknown;
  if (!Array.isArray(rows)) return null;
  const nodes = Array.isArray(graph?.nodes) ? graph.nodes : [];
  const ids: unknown[] = [];
  for (const r of rows as FlowReanchored[]) {
    if (r && typeof r === "object" && !ids.includes(r.node_id)) ids.push(r.node_id);
  }
  if (ids.length === 0) return null;
  const names = ids.map((id) => blockName(nodes, id));
  const one = names.length === 1;
  const who = one ? names[0]
    : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return {
    level: "warning",
    title: `${who} ${one ? "starts" : "start"} counting from zero`,
    // Not "moved too far": a changed grid, angle or object restarts counts
    // too, and the log line has each block's own reason.
    detail: `The subs ${one ? "it" : "they"} captured stay on disk. The flow log says what changed.`,
    source: "flows",
  };
}

// ───────────────────────────────────────── the panel loop follows the tail
//
// Spec 1.5 item 6 and 1.4 ("when the wire is added"). A mosaic rotates through
// its loop wire, `<tail>.pass -> <target>.next`, and that wire is only the
// loop while it leaves the LAST stage of the block's panel lane: from an
// earlier stage it is M12, a danger, because every stage after it would be
// shot once per panel with nothing to say when. Appending a stage after the
// last one (an Ha pass added to every panel) would therefore leave the loop
// mid-lane without a word, so the connect that appends the stage carries it.
//
// It MOVES a wire the lane already has and never adds one (1.4: the wire "is
// never added as a side effect of connecting something else"). No move for a
// 1x1 block (nothing to rotate between), for a lane with no loop wire (the
// operator chose panel-first), for a wire from anything but the tail, or when
// the new tail is a stage with no `pass` output to give (legacy SLEW, the one
// lane type left without it: the doctor names that lane instead).
//
// THE WIRE IT MOVES IS ANY PASS WIRE INTO THE BLOCK'S `next` FROM A STAGE OF
// ITS LANE, not only the pre-connect tail's (#331). Until AUTOFOCUS and GUIDE
// had a `pass` output, appending one after a looped FILTER CYCLE left the
// loop behind on the cycle, mid-lane (M12), and the next stage appended after
// the AUTOFOCUS did not carry it either, because the tail it was drawn from
// held no loop wire: the mosaic stayed unrunnable until the operator rewired
// it by hand. Flows saved in that state still open with the wire stranded, so
// the next append carries it home. A pass wire from mid-lane has no meaning
// the operator could have wanted: the compile refuses it (M12).

/** `edges` (the graph after the connect) with the lane's pass wires into the
 *  block's `next` carried to the lane's new tail when the wire just drawn out
 *  of `from` appended a stage to a multi-panel block's lane; otherwise `edges`
 *  itself, the same array. `graph` is the graph BEFORE the connect: the tail
 *  is the one the operator drew from, and the lane is the lane it ended. */
function carryLoopWire(
  graph: FlowGraphRec, edges: FlowEdgeRec[], from: string,
): FlowEdgeRec[] {
  const owner = ownerOf(graph, from);
  if (!owner || !isMultiPanel(owner)) return edges;
  if (laneTail(graph, owner.id)?.id !== from) return edges;
  const lane = new Set(panelLane(graph, owner.id).map((n) => n.id));
  const loops = new Set(graph.edges.filter((e) => e.fromPort === PASS_PORT
    && lane.has(e.from) && e.to === owner.id && e.toPort === NEXT_PORT));
  if (loops.size === 0) return edges;
  const tail = laneTail({ nodes: graph.nodes, edges }, owner.id);
  if (!tail || tail.id === from
      || !NODE_DEFS[tail.type]?.outs.some((p) => p.id === PASS_PORT)) return edges;
  // A new tail the operator already looped (its pass wire drawn before it was
  // wired in) keeps its own wire, and the lane's go: two loop wires into one
  // `next` is the doctor's "one is enough", not a better loop.
  const looped = edges.some((e) => e.from === tail.id && e.fromPort === PASS_PORT
    && e.to === owner.id && e.toPort === NEXT_PORT);
  return looped
    ? edges.filter((e) => !loops.has(e))
    // The same wire, re-sourced: its id survives, so a selected loop wire
    // stays selected, and every other edge keeps its identity.
    : edges.map((e) => (loops.has(e) ? { ...e, from: tail.id } : e));
}
// Exported for panelLane.test.ts, which grades it against the fixture's
// `carry_cases`, the graphs test_flows_panel_lane.py holds to compile.py. A
// separate statement, so the declaration above stays the plain `function`
// test_mosaic_spec_claims.py reads.
export { carryLoopWire };

// ──────────────────────────────────────────────────────────── undo and redo
//
// (#688 part 3, WP-117.) An edit is any write that replaces the graph or the
// flow's name, and every one of them goes through `commit` below, the way
// every graph write already went through `touch`. Two actions wrote around
// `touch`, `flowsDeleteSel` and `flowsSetName`; both go through `commit` now,
// because a write that bypasses it is an edit nobody can take back, and an
// undo that silently skips a delete is worse than none.

/** What `commit` may join an edit to: the sort of write, the thing written and
 *  the field, as `FlowCommitKey` without its clock. */
type CommitJoin = Pick<FlowCommitKey, "kind" | "id" | "key">;

/** `past` with the oldest entries dropped down to the cap. The NEWEST are the
 *  ones kept: an undo walks back from the latest edit, so the edits it can
 *  still reach are the recent ones. */
function capped(past: readonly FlowSnapshot[]): readonly FlowSnapshot[] {
  return past.length > FLOW_HISTORY_CAP ? past.slice(-FLOW_HISTORY_CAP) : past;
}

/** `h` with the server's counts switch written into every graph it holds, as
 *  `flowsSave` writes it into the graph on screen (`acceptCounts`). The switch
 *  is a fact about the STORED flow, not an edit the operator made: an undo
 *  that took it back would put "every sub taken" on the canvas again, and the
 *  next save would switch it and say so a second time. Graphs that count
 *  accepted subs already are kept as the same objects. */
function withCountsAccepted(h: FlowHistory): FlowHistory {
  if (h.past.length === 0 && h.future.length === 0) return h;
  const one = (e: FlowSnapshot): FlowSnapshot => {
    const graph = acceptCounts(e.graph);
    return graph === e.graph ? e : { ...e, graph };
  };
  return { ...h, past: h.past.map(one), future: h.future.map(one) };
}

export function createFlowsActions(
  set: SetFn, get: GetFn, api?: FlowsStoreApi,
): FlowsActions {
  const touch = (s: FlowsHost, graph: FlowGraphRec) =>
    patch(s, { graph, dirty: true });

  /** THE ONE CHOKE POINT OF AN EDIT (#688 part 3): writes `graph` as `touch`
   *  does, and first puts what it replaces, the graph AND the name, on the
   *  history's `past`, drops the oldest past the cap, and empties `future`
   *  (an edit made after an undo is a new branch: the redo is gone).
   *
   *  `join` names what a write of this kind is, for COALESCING: a node dragged
   *  writes once per pointer move and a field typed into once per keystroke,
   *  and fifty entries of one drag would leave nothing to undo into. A write
   *  whose `join` equals the last write's, no later than `FLOW_COALESCE_MS`
   *  after it, adds no entry: the entry already there holds the state before
   *  the whole gesture. The clock slides with each write that joins, so a slow
   *  drag with no pause that long in it is one entry. Every write without a
   *  `join` (add, delete, wire, DONE, a setting) ends a burst and is an entry
   *  of its own.
   *
   *  `extra` is whatever else the same write changes (a delete clears the
   *  selection; a rename writes the record), in the ONE write, so no render
   *  sees the new graph beside the old selection. */
  const commit = (
    s: FlowsHost, graph: FlowGraphRec, join?: CommitJoin, extra: Partial<FlowsState> = {},
  ): Partial<FlowsHost> => {
    const f = s.flows;
    const h = historyOf(f);
    const now = Date.now();
    const last = h.lastCommit;
    const joins = join !== undefined && last !== null
      && last.kind === join.kind && last.id === join.id && last.key === join.key
      && now - last.at <= FLOW_COALESCE_MS;
    // `future` is emptied either way: when a write joins a burst it is already
    // empty (the burst's first write emptied it, and an undo or a redo ends
    // the burst), so this only matters for a state written by hand.
    const future = h.future.length === 0 ? h.future : [];
    const history: FlowHistory = joins && last !== null
      ? { past: h.past, future, lastCommit: { ...last, at: now } }
      : {
        past: capped([...h.past, { graph: f.graph, name: f.record?.name ?? "" }]),
        future,
        lastCommit: join ? { ...join, at: now } : null,
      };
    return patch(s, { ...extra, graph, dirty: true, history });
  };

  /** One step through the history, in `dir`'s direction: false, and nothing
   *  written, when there is nothing to step to. The state it leaves behind is
   *  an edit like any other (`dirty`, so the autosave sends it), and it ends
   *  a burst (`lastCommit: null`), so the next write is an entry of its own.
   *
   *  WHAT NAMES SOMETHING THE RESTORED GRAPH LACKS IS CLEARED, and only that:
   *  the selection and the edit sheet follow a block or wire that is still
   *  there, and a half-made wire from a block that is gone would otherwise
   *  draw from nothing. Left as the same objects when they stand. */
  const stepHistory = (dir: "undo" | "redo"): boolean => {
    let stepped = false;
    set((s) => {
      const f = s.flows;
      const h = historyOf(f);
      const from = dir === "undo" ? h.past : h.future;
      if (from.length === 0) return {};
      const to = from[from.length - 1];
      const here: FlowSnapshot = { graph: f.graph, name: f.record?.name ?? "" };
      const rest = from.slice(0, -1);
      const history: FlowHistory = dir === "undo"
        ? { past: rest, future: [...h.future, here], lastCommit: null }
        : { past: capped([...h.past, here]), future: rest, lastCommit: null };
      const nodes = new Set(to.graph.nodes.map((n) => n.id));
      const edges = new Set(to.graph.edges.map((e) => e.id));
      stepped = true;
      return patch(s, {
        graph: to.graph,
        ...(f.record && f.record.name !== to.name
          ? { record: { ...f.record, name: to.name } } : {}),
        dirty: true,
        history,
        sel: f.sel !== null && (f.sel.kind === "node" ? nodes.has(f.sel.id) : edges.has(f.sel.id))
          ? f.sel : null,
        editNode: f.editNode !== null && nodes.has(f.editNode) ? f.editNode : null,
        wire: f.wire !== null && nodes.has(f.wire.from) ? f.wire : null,
        tapWire: f.tapWire !== null && nodes.has(f.tapWire.from) ? f.tapWire : null,
      });
    });
    return stepped;
  };

  // THE NEWEST PROGRESS READ WINS, not the last one to arrive. Open, save, a
  // started run and a frame on a live run each start a read, and two for the
  // same flow can land out of order: the read after a save arriving after the
  // read after a RUN would put the pre-run session's counts back on the card.
  // Per store rather than per module, so two stores (the tests' miniature
  // ones) cannot supersede each other's reads.
  let progressTicket = 0;

  // AN OLDER COMPILE ANSWER NEVER REPLACES A NEWER ONE (#356). Open, DONE and
  // a save each start a compile, and since the save does, DONE followed by
  // SAVE before DONE's answer lands puts two in flight, of two graphs: DONE's
  // answer arriving last would undo the refresh the save asked for. So each
  // compile takes a ticket, and an answer is kept only when it is newer than
  // the one in hand. An older answer that lands FIRST is kept (it is still
  // newer than what it replaces), and `from` says which graph it describes.
  // Per store, like the progress ticket.
  let compileStarted = 0;
  let compileKept = 0;

  /** Is `sid` one of the OPEN flow's sessions (`FlowsState.sessionIds`)? A
   *  live run is this flow's when it is (#214).
   *
   *  THE STATE, NOT A PRIVATE COPY (#449). This closure kept the set to
   *  itself, so the live refresh knew across a save which run was the flow's
   *  while both Target modal doors, reading the progress answer the save had
   *  just blanked, did not. One list in the store, and one reader of it
   *  (`knownSessions`), is what keeps the refresh and the doors agreeing. */
  const openFlowOwns = (sid: string | null): boolean =>
    sid !== null && knownSessions(get().flows).includes(sid);

  /** When the last live read started, for LIVE_PROGRESS_MIN_MS. Reset when a
   *  flow opens, so one flow's reads never hold back another's. */
  let liveReadAt = -Infinity;

  /** The PUT `flowsSave` has out now: the flow, and the graph object and name
   *  it sent. `flowsOpen` reads it (#450): a save already carrying exactly
   *  what is on screen is not sent a second time. Cleared when that PUT
   *  settles, unless a later save has replaced it meanwhile. */
  let saving: { id: string; graph: FlowGraphRec; name: string } | null = null;

  /** `flowsSave`'s OWN promise for the in-flight PUT `saving` describes
   *  (#500 residual): never rejects (the catch below is inside it), so
   *  awaiting it is always safe. `flowsOpen`'s carried-save branch awaits
   *  THIS, instead of calling `flowsSave()` a second time, which would send
   *  a redundant PUT for a save already carrying what is on screen (the
   *  reason the first version of this fix did not wait at all). Cleared in
   *  the same `finally` as `saving`, and only when the two still agree -- a
   *  newer save's promise must never be dropped by an older one settling. */
  let savingPromise: Promise<void> | null = null;

  /** THE NEWEST TONIGHT READ WINS (#688), like the progress and compile
   *  tickets above. The flush before a read makes the window in which the
   *  flow can be closed or replaced as long as a PUT, and two doors ask
   *  (the Tonight surface and the Target modal's campaign line), so an
   *  answer is written only by the read that is still the newest. */
  let tonightTicket = 0;
  /** THE NEWEST LIBRARY LOAD WINS (#859). A load that is still retrying is
   *  superseded by a newer one: it writes nothing more and asks no more. */
  let libraryGen = 0;
  /** EVERY WRITE OF `libraryError`, COUNTED (#921). Its text cannot say
   *  whether it was written again: an open that fails twice with the same
   *  words, or a save that fails the way the last open did, leaves a value
   *  equal to the one a load captured when it started, and a load that decides
   *  by comparing them reads that fresh failure as "nothing changed" and wipes
   *  it. The load captures this count instead and clears only if it is
   *  unchanged. Every write goes through `writeLibraryError`, the clears and
   *  the dismissal included. */
  let libraryErrorWrites = 0;
  const writeLibraryError = (text: string | null): void => {
    libraryErrorWrites++;
    set((s) => patch(s, { libraryError: text }));
  };

  /** SAVE THE CANVAS BEFORE ANYTHING READS THE STORED FLOW (#688).
   *
   *  The canvas and the stored flow are two graphs from the first edit until a
   *  save, and the editor has no autosave. `GET /tonight` (STORY, TIMELINE and
   *  CAMPAIGN) describes the stored one, `POST /run` runs it, and PLAN renders
   *  `compiled`, which is refreshed on open, on DONE and after a save - so
   *  after deleting a block and adding two others, all three still described
   *  the flow as it was last stored, and leaving the flow and opening it
   *  again was the only way to see the new one.
   *
   *  PRIVATE, not a store action, as `fetchProgress` is: its two callers are
   *  inside this closure, and a public action is one more store member the
   *  sign-out gate (lib/authGate.ts) would have to be told about.
   *
   *  A SAVE ALREADY OUT IS WAITED FOR, THEN ASKED AGAIN. `flowsSave` is
   *  race-safe for the edit that lands inside its PUT (#215), but two PUTs in
   *  flight at once can answer out of order. Waiting on `savingPromise`
   *  (which never rejects) first serialises them, and the `flowsSave` after
   *  it sends only if the graph is still dirty: the edit made during the
   *  first PUT, or the PUT that failed, which is tried once more because the
   *  operator asked for a read just now, not because a timer did.
   *
   *  IT DOES NOT COMPILE. `flowsSave`'s own compile is deliberately not
   *  awaited (a close saves first and must not wait on it), so PLAN needs a
   *  wait of its own, and that is Tonight's alone (`flowsFetchTonight`): the
   *  run route compiles the STORED record on the server, so a client compile
   *  of the canvas would give RUN nothing but a round trip on the press.
   *
   *  It does not say whether the save kept the edit: the caller reads `dirty`,
   *  the one test `flowsOpen` and `flowsCloseEditor` read too. A read-only
   *  Example is never sent (`flowsSave` returns at once), so it stays dirty
   *  and the caller must not run or describe it as the canvas. */
  const saveBeforeRead = async (): Promise<void> => {
    if (savingPromise) await savingPromise;
    await get().flowsSave();
  };

  // ───────────────────────────────────────────────────────────────── AUTOSAVE
  //
  // THE EDITOR SAVES ITSELF (#688 part 2, WP-99). Before it, the canvas and the
  // stored flow were two graphs from the first edit until a SAVE press or a way
  // out, and the classic editor has no SAVE press at all. Part 1 made the
  // readers of the stored flow (Tonight, RUN) save first; this makes the
  // standing state a short window.
  //
  // DRIVEN OFF THE STORE'S OWN WRITES, not off the actions: every edit
  // replaces the graph object (`touch`) or the record's name, and a write that
  // came some other way (the TARGET modal's DONE, a hand-built state) is an
  // edit just the same. `onFlowsWrite` below is the one place that decides.
  //
  //   - 2000 ms of quiet, then ONE PUT per burst (`AUTOSAVE_QUIET_MS`): an edit
  //     moves the deadline, it does not add a save.
  //   - Never for a read-only Example: `flowsSave` declines one by itself, so
  //     the guard is what keeps a timer, and a log line, from existing.
  //   - NEVER WHILE A RUN OF THIS FLOW IS LIVE: a save re-anchors the counts of
  //     banked blocks (`saveAnswerLines`, `reanchorToast`), and an unattended
  //     timer must not do that to a night in progress. The edit is HELD and
  //     saved a moment after the run ends, or by a way out, or by TONIGHT.
  //   - A FAILED PUT IS RETRIED ONLY ON THE NEXT EDIT, never on a timer: a
  //     server 422 on a graph the operator has stopped touching would
  //     otherwise loop for the rest of the night. Said once on the flow log.
  //   - ONE SAVE IN FLIGHT AT A TIME, the rule `saveBeforeRead` states.

  /** The pending autosave's timer, or null. One at most: scheduling again
   *  takes the old one down first. */
  let autosaveTimer: ReturnType<typeof setTimeout> | null = null;

  /** An edit the autosave wanted to save and a live run held back. The run's
   *  end (`onFlowsWrite`) schedules it; any other way the autosave is
   *  cancelled, or scheduled afresh, drops it. */
  let heldByRun = false;

  /** The newest sequence state the subscription has seen. Every write of
   *  `sequence`, the snapshot a reconnect lands included, passes through it,
   *  so this is the rig's state as of the last store write; `flows` itself
   *  does not carry it. */
  let seqSeen: SequenceState | undefined;

  const cancelAutosave = (): void => {
    if (autosaveTimer !== null) clearTimeout(autosaveTimer);
    autosaveTimer = null;
    heldByRun = false;
  };

  /** An open, writable flow with edits the rig does not hold. */
  const autosaveEligible = (f: FlowsState): f is FlowsState & { record: FlowRecordRec } =>
    f.record !== null
    && !f.record.readonly
    && f.dirty;

  /** Is a run of the OPEN flow live? Read as the RUN button reads it
   *  (`useFlowRunControls`' `running`): the rig's live run is one of this
   *  flow's sessions, or the client's own optimistic `phase` says a start has
   *  just been posted and the engine has not published yet.
   *
   *  THE PHASE ALONE IS BELIEVED ONLY INSIDE ITS BRIDGE WINDOW (#647). A run
   *  that ends while ANOTHER flow is open never clears the latch (`onSequence`
   *  clears it for the open flow's own sessions), and an unbounded read would
   *  then hold every later flow's autosave for the rest of the page's life.
   *  A latch with no stamp is believed: `flowsRun` always stamps one, so it
   *  is a state nothing real writes, and the safe way to read it. */
  const runLive = (): boolean => {
    const f = get().flows;
    const bridging = isRunPhaseLive(f.run.phase)
      && (f.run.startedAt === null || Date.now() - f.run.startedAt < RUN_PHASE_BRIDGE_MS);
    return bridging
      || openFlowOwns(liveSessionOf(seqSeen));
  };

  /** The timer's work: save, if the flow still wants it and may have it.
   *  Every condition is read again NOW, not carried from when the edit was
   *  made: the flow may have been saved by a press, closed, replaced, or a
   *  run may have started in the two seconds. */
  const autosaveFire = async (): Promise<void> => {
    autosaveTimer = null;
    const id = get().flows.record?.id;
    // THE PUT OUT NOW, if any, and what it carried: a save the operator asked
    // for, or the burst's own earlier PUT. WAITED FOR, not sent beside
    // (`saveBeforeRead`).
    const out = saving;
    if (savingPromise) await savingPromise;
    const f = get().flows;
    if (!autosaveEligible(f) || f.record.id !== id) return;
    if (runLive()) { heldByRun = true; return; }
    // THE PUT WE WAITED ON CARRIED EXACTLY WHAT IS ON SCREEN, and the flow is
    // still dirty, so it failed. That PUT was this graph's one attempt: only
    // an edit earns the next (a failed PUT is retried only on the next edit).
    const carried = out !== null && out.id === id
      && out.graph === f.graph && out.name === f.record.name;
    if (carried) return;
    await get().flowsSave();
    const now = get().flows;
    // STILL DIRTY, STILL THE SAME GRAPH AND NAME, STILL THIS FLOW: the PUT
    // failed (its catch wrote `libraryError`). An edit that landed inside the
    // PUT, a close, an open and a save that worked are all different.
    if (now.record?.id === id && now.dirty
        && now.graph === f.graph && now.record.name === f.record.name) {
      get().flowsAppendLog(
        `could not autosave: ${now.libraryError ?? "the server did not accept it"}; ${AUTOSAVE_RETRY_NOTE}`,
        "warn",
      );
    }
  };

  const scheduleAutosave = (): void => {
    cancelAutosave();
    autosaveTimer = setTimeout(() => { void autosaveFire(); }, AUTOSAVE_QUIET_MS);
  };

  /** What the subscription does with one store write. Called on EVERY write
   *  in the app (status ticks every 2 s), so the first line is the one
   *  comparison that lets nearly all of them go. */
  const onFlowsWrite = (s: FlowsWatch, prev: FlowsWatch): void => {
    const f = s.flows;
    const p = prev.flows;
    if (f === p && s.sequence === prev.sequence) return;
    // No flow open: nothing to save, and a timer left armed would fire into
    // whatever opens next. A close and the sign-out gate's reset both land
    // here (the gate waits for nothing).
    if (!f.record) { cancelAutosave(); return; }
    // AN EDIT is the graph object or the name changing; the answer to a save
    // (the server's record, a counts switch written into the graph) is not one
    // unless an edit landed inside the PUT, in which case `dirty` says so.
    const edited = f.graph !== p.graph
      || f.record.name !== p.record?.name;
    if (edited && autosaveEligible(f)) { scheduleAutosave(); return; }
    // THE RUN ENDED (or its latch was cleared) with an edit held back: it is
    // now the same as an edit made just now, so it gets its quiet window.
    if (heldByRun && (s.sequence !== prev.sequence || f.run !== p.run)
        && autosaveEligible(f) && !runLive()) {
      scheduleAutosave();
    }
  };

  /** Re-read the open flow's progress into `flows.progress` (#189 S1 item 9).
   *  Never rejects. Callers inside this closure start it without awaiting it.
   *
   *  PRIVATE: open, save, a started run and the live run re-read from inside
   *  this closure. The one reason outside it is a dormant RETRY SET-ASIDE
   *  press, which reaches the live read through the store action
   *  `flowsRefreshProgress` (#1335) and awaits it; the sign-out gate's test
   *  (lib/__tests__/authGate.test.ts) lists that action.
   *
   *  `live` is the frame-driven refresh (#214), and the only read that does
   *  not clear first. */
  const fetchProgress = async (live = false): Promise<void> => {
    const id = get().flows.record?.id;
    const ticket = ++progressTicket;
    // CLEARED FIRST, except on a live refresh. Open, save and a new run start
    // a read because what the last answer described has just changed -
    // another flow opened, a save moved step ids, a run may have started a new
    // session - so until the new answer lands the old one is a count of
    // something else, and no chip is drawn from it.
    //
    // A live refresh is the opposite case: same flow, same saved graph, same
    // session, and a count that only grows while the run shoots. The answer
    // in hand is still true of this flow, a frame behind, and blanking it for
    // a round trip on every frame would make the chip blink all night.
    if (!live) set((s) => patch(s, { progress: null }));
    if (!id) return;
    try {
      const progress = await flowsApi.progress(id);
      // Kept only while it is still the newest read AND its flow is still the
      // one open: the editor can close, or open another flow, while a read is
      // in flight.
      if (ticket !== progressTicket || get().flows.record?.id !== id) return;
      // THE ANSWER'S SESSION IS KNOWN FROM THE SAME WRITE (#449): no render
      // sees an answer naming a session the list lacks. It stays known after
      // the next clearing read blanks the answer, which is the point.
      set((s) => patch(s, {
        progress, sessionIds: withSession(s.flows.sessionIds, progress?.session?.id),
      }));
    } catch {
      // Left as it was, and SILENT: null after a clearing read, the previous
      // answer after a live one. A server older than S1 answers 404 for every
      // flow, and a saved graph that cannot become a plan answers 422, which
      // the compile's own doctor already reports. A missing chip claims
      // nothing; a log line on every open would be noise about a decoration.
      // `sessionIds` is left too: a read that failed says nothing about which
      // sessions were this flow's, so a live run stays this flow's (#449).
    }
  };

  // THE LIVE REFRESH (#214). Before it the chip was read on open, save and RUN
  // and never again, so an operator who left the canvas open through the
  // night saw the count the run started with - and the chip carries no time,
  // so a frozen count read as a current one. "212/315 subs" decides whether a
  // target gets another night.
  //
  // Driven by the run's own clock rather than by anything the operator does:
  // every write of `sequence` (store.ts's `sequence` case, and the snapshot a
  // reconnect lands) passes through this one subscription. The rig saves the
  // session ledger BEFORE it publishes the new `frames_done`
  // (engine.py `_record_frame`), so a read started by the publish sees the
  // frame that caused it.
  //
  //   - A frame landing on the open flow's run re-reads, at most once per
  //     LIVE_PROGRESS_MIN_MS. Leading edge only: a trailing timer would be one
  //     more thing to cancel on close and on sign-out, and the next frame
  //     after the window brings the count up to date anyway.
  //   - The run ending re-reads once more, outside the window, because the
  //     frames that landed inside the last window are otherwise never counted.
  //   - Nothing for another flow's run: its frames are not on this ledger.
  //   - Nothing while the graph is dirty: the chip is hidden over an unsaved
  //     edit (progressChip), and the save that ends the edit re-reads.
  const onSequence = (prev: SequenceState | undefined,
                      next: SequenceState | undefined): void => {
    const was = liveSessionOf(prev);
    const now = liveSessionOf(next);
    const ended = was !== null && was !== now && openFlowOwns(was);
    // #647: THE OPTIMISTIC `phase` IS CLEARED HERE, NOT LEFT TO EXPIRE.
    // `flowsRun` sets `flows.run.phase` to a live value the instant its POST
    // returns, before the engine's first publish - a guess
    // the RUN button bridges for only `RUN_PHASE_BRIDGE_MS` (`flowRunState.ts`), but
    // nothing ever wrote it back once that window had nothing to confirm or
    // deny it, and besides `useFlowRunControls` three OTHER files read
    // `flows.run.phase` directly (`FlowEditor.tsx`, `FlowWireLayer.tsx`,
    // `FlowCanvasToolbar.tsx`/`FlowWires.tsx`'s own selectors) with no bridge
    // of their own at all. Cleared unconditionally the moment the server
    // reports the OPEN flow's run has ended, regardless of `dirty` or
    // whether a progress re-read below is warranted: the stale STOP this
    // fixes (label, action and confirm disagreeing on a flow's run that is
    // actually over) is not a progress-chip concern, and must not wait on
    // one. Guarded on `isRunPhaseLive` so an already-idle `phase` (the common
    // case: this subscription fires on every sequence write, not just this
    // flow's) is not rewritten on every unrelated tick.
    //
    // #717: NOT ONLY THE OPEN FLOW'S RUN. `ended` needs the ended session to be
    // one the open flow knows, and `knownSessions` answers none while no flow
    // is open, so a run that ended with the editor closed (or another flow
    // open) left the latch up for the four raw readers to draw as marching
    // wires. `runLatchEnds` (flowRunState.ts) also ends it when any live run
    // ended, whichever flow is open.
    if (runLatchEnds(get().flows.run.phase, ended, prev, next)) {
      set((s) => patch(s, { run: { ...s.flows.run, phase: "idle", startedAt: null } }));
    }
    const wasFrames = framesOf(prev);
    const nowFrames = framesOf(next);
    const advanced = now !== null && now === was && openFlowOwns(now)
      && wasFrames !== null && nowFrames !== null && nowFrames > wasFrames;
    if (!ended && !advanced) return;
    const f = get().flows;
    if (!f.record || f.dirty) return;
    const t = Date.now();
    if (!ended && t - liveReadAt < LIVE_PROGRESS_MIN_MS) return;
    liveReadAt = t;
    void fetchProgress(true);
  };

  // Called on EVERY store write in the app (status ticks every 2 s, log
  // lines, previews), so it does one comparison before anything else. It
  // used to drop the private session set when no flow was open; the list is
  // state now, dropped by the writes that close the record (#449).
  //
  // The second job is the autosave's (`onFlowsWrite`). `seqSeen` is taken
  // FIRST, so the live-run test an edit's own write triggers reads the
  // sequence that write carries.
  api?.subscribe((s, prev) => {
    seqSeen = s.sequence;
    if (s.sequence !== prev.sequence) onSequence(prev.sequence, s.sequence);
    onFlowsWrite(s, prev);
  });

  return {
    // ────────────────────────────────────────────────────────────── library
    flowsLoadLibrary: async (options) => {
      // A TRANSIENT FAILURE IS ASKED AGAIN BY ITSELF (#859): a timeout, a
      // network error or a proxy's 502/503/504 waits 2 s, 5 s, 15 s and asks
      // again, with `libraryRetry` set meanwhile, so the screen says it is
      // retrying instead of showing the error. `libraryLoadError` is not
      // touched while it retries, so the screen never flickers between error
      // and empty. A newer call supersedes this one: it then writes nothing,
      // which is what keeps it from clearing the newer call's `libraryLoading`.
      // `!== false`, as flowsFetchTonight's flush: an event handed in as
      // `options` reads as the default.
      const gen = ++libraryGen;
      const mine = () => gen === libraryGen;
      // THIS LOAD SETS `libraryLoadError` AND NEVER SETS `libraryError`
      // (#877). `libraryError` is an open's or a save's reason, and up to 82 s
      // of retries is long enough for either to fail meanwhile: a load that
      // wrote its own failure there would hide that reason behind it, or have
      // its own failure read as the open's (`flowOpenFailure`).
      //
      // It still CLEARS, on success, what `libraryError` held when it started
      // (#859 N5): nothing else takes a failed open's or save's text down, so
      // without this the "could not open or save" line stayed under a library
      // that had just loaded - after a failed save was followed by one that
      // worked, say - until some later open. A failure another action wrote
      // while this load was out is kept, and "wrote" is a COUNT of writes
      // (`libraryErrorWrites`), not a comparison of text (#921): the same
      // words written again are still a new failure.
      const writesAtStart = libraryErrorWrites;
      set((s) => patch(s, { libraryLoading: true }));
      const load = () => Promise.all([flowsApi.list(), flowsApi.folders()]);
      try {
        const [cards, folders] = options?.retry === false ? await load() : await retryTransient(
          load,
          {
            stop: () => !mine(),
            onRetry: (r) => { if (mine()) set((s) => patch(s, { libraryRetry: r })); },
          },
        );
        if (!mine()) return;
        set((s) => patch(s, {
          cards, folders, libraryLoaded: true, libraryLoadError: null,
          libraryError: libraryErrorWrites === writesAtStart ? null : s.flows.libraryError,
          libraryRetry: null, libraryLoading: false,
        }));
      } catch (e) {
        if (!mine()) return;
        // libraryLoaded stays FALSE on an error. A failed load that flipped it
        // true would render "no flows yet" over a library the server has and
        // the client could not reach - which reads as data loss.
        set((s) => patch(s, {
          libraryLoadError: errText(e), libraryRetry: null, libraryLoading: false,
        }));
      }
    },

    flowsOpen: async (id) => {
      // THE PENDING AUTOSAVE IS TAKEN DOWN: this open saves the flow it leaves
      // itself, just below, and the timer must not fire into the save it makes.
      // An edit that lands during that save arms a new one (`onFlowsWrite`),
      // which is what keeps a refused open's flow from sitting unsaved.
      cancelAutosave();
      // EVERY WAY OUT SAVES FIRST, AND AN OPEN IS A WAY OUT (#450). The rule
      // lived on the exits that are components (the canvas host's BACK and
      // its stranded-route effect, the Flows screen's, the stage sheet's,
      // each through openFlow.ts `leaveFlowEditor`), and #/next renders only
      // the active hub: a hub switch unmounts all of them at once, leaving
      // the edited graph in the store with `dirty` set, and the next open
      // from another hub (the Sky's quick flow, its flow card's deep link,
      // Tonight, RUN on a Now row) replaced it without a word. So the save
      // belongs to the store, where every caller, present and future, passes
      // through it. The wizard's own copy of this rule (`openSaved`) is now
      // this.
      //
      // A read-only Example is left to be replaced, as a close replaces it:
      // the server refuses its save, and refusing the open over it would
      // trap the operator in an Example they cannot keep. A clean record is
      // asked too, and `flowsSave` sends nothing for it; `dirty` after the
      // save is the one test, so there is no second one before it to drift.
      //
      // A SAVE ALREADY CARRYING WHAT IS ON SCREEN is not sent a SECOND time
      // (#500 residual, W2 integration): the operator pressed SAVE, its PUT
      // holds this very graph and name, and sending another would hold the
      // open for a round trip that stores nothing new. Instead this AWAITS
      // that same PUT's own promise (`savingPromise`), and #215's stale
      // completion (that PUT answering after this open, writing nothing onto
      // the flow now open) is still the race the slice already handles --
      // `flowsSave`'s own stale-completion check (`cur.id !== record.id`)
      // runs whether anyone is awaiting its promise or not. If the carried
      // PUT fails, this folds the PUT's OWN error text into the refusal
      // (the generic FLOW_OPEN_OVER_UNSAVED alone said nothing a corrupted-
      // store or validation failure actually gave) -- ONLY for the carried
      // branch: the non-carried refusal below is `hubSwitchSavesFlow.test
      // .tsx`'s own pin (its mutant "a refusal leaves libraryError" grades
      // the bare sentence exactly), and this fix's own files do not include
      // that test.
      const leaving = get().flows.record;
      const carried = saving !== null && leaving !== null && saving.id === leaving.id
        && saving.graph === get().flows.graph && saving.name === leaving.name;
      if (leaving && leaving.id !== id && !leaving.readonly) {
        const was = leaving.id;
        if (carried) {
          if (savingPromise) await savingPromise;
        } else {
          await get().flowsSave();
        }
        const now = get().flows;
        // STILL DIRTY IS REFUSED, WHATEVER THE REASON: the PUT failed (its
        // catch wrote `libraryError`), or an edit landed inside its round
        // trip (flowsSave keeps `dirty` for it, #215). Either way the graph
        // on screen is not the one stored, and replacing it is the loss this
        // exists to prevent. A record that is no longer `was` means another
        // open landed meanwhile and made its own save; this one goes on.
        if (now.record?.id === was && now.dirty) {
          // THE PUT'S OWN REASON, read before it is overwritten below, and
          // folded in ONLY for the carried-save case (see the comment above
          // this branch): `flowsSave`'s catch already wrote it to
          // `libraryError` when the PUT itself failed; an edit that merely
          // raced the round trip (#215) leaves it null, and the generic
          // sentence alone is the whole story then, carried or not.
          const own = now.libraryError;
          const detail = carried && own && own !== FLOW_OPEN_OVER_UNSAVED
            ? `${FLOW_OPEN_OVER_UNSAVED} (${own})` : FLOW_OPEN_OVER_UNSAVED;
          // In `libraryError` because that is where `openFlowById`'s callers
          // (openFlow.ts `flowOpenFailure`) and the wizard read why an open
          // did not land; in a toast because the callers that open from an
          // effect (the Sky's flow card, Tonight, the canvas host) report
          // nothing of their own, and a refusal nobody sees reads as a tap
          // that missed.
          writeLibraryError(detail);
          get().enqueueToast?.({
            level: "error", title: FLOW_NOT_OPENED, detail, source: "flows",
          });
          return;
        }
      }
      // CLEARED HERE, not before the refusal check above (#555). That check
      // either returns early having written ITS OWN `libraryError`
      // (FLOW_OPEN_OVER_UNSAVED) or falls through here, meaning this open is
      // really going to try a read. Clearing right before the read - rather
      // than trusting `flowOpenFailure`'s old text comparison against a value
      // captured before this call - is what lets a caught failure below be
      // told apart from a stale leftover: whatever `libraryError` holds once
      // this function returns, it is this attempt's, never an earlier one's,
      // even when the server gives the identical reason twice in a row (the
      // repeated "no flow named <id>" case #555 found unproven).
      writeLibraryError(null);
      try {
        const rec = (await flowsApi.get(id)) as FlowRecordRec;
        set((s) => patch(s, {
          record: rec,
          graph: rec.graph ?? { nodes: [], edges: [] },
          dirty: false, sel: null, editNode: null,
          // A FLOW JUST OPENED HAS NOTHING TO UNDO (#688 part 3): in the same
          // write as the record, so no render sees this flow beside the last
          // flow's history. Only a SUCCESSFUL open reaches here; a refused one
          // returned above and leaves the open flow's history alone. A flow the
          // wizard made arrives through here too, so its first graph is not
          // undoable, and reopening the open flow starts it afresh.
          history: FLOW_HISTORY_EMPTY,
          compiled: null, tonight: null, calHealth: null,
          // IN THE SAME WRITE AS THE RECORD, not left to the read below: node
          // ids are not unique across flows (the wizard mints n1, n2, ... in
          // every flow it generates), so for as long as the previous flow's
          // answer sat beside this record its counts would land on this
          // flow's cards.
          progress: null,
          // So are the sessions known to be the open flow's (#449), for a
          // stronger reason: another flow's session running while this one is
          // open would read as THIS flow's run, and freeze its Target modal
          // and turn its RUN into a STOP over someone else's night. The same
          // flow opened again keeps its own.
          sessionIds: s.flows.record?.id === rec.id ? s.flows.sessionIds : NO_SESSIONS,
          // Kept for the counts line both editors draw, in the same write as
          // the record it is about (see FlowsState.countsNote).
          countsNote: countsNoteOf(rec),
          // The highlight has done its job the moment a flow is opened, and it
          // would otherwise still be ringing a card on the next visit.
          ui: { ...s.flows.ui, screen: "editor", highlightId: null },
        }));
        // WHAT THE SERVER'S READ CHANGED, said on the log both editors draw
        // (#150). FLOW_SCHEMA 3 turns a stored rotation of 23.4 - the old
        // palette default, a real PA to the compiler - into "any angle", which
        // changes what this saved flow does; a change nobody is told about is
        // the "semantics flip needs a migration" defect again. Warn tone, once
        // per open: the file keeps its 23.4 until it is next saved, so every
        // GET carries the note again and every open says it exactly once. A
        // RUN does not write it away - `touch_run` edits last_run in the raw
        // file and leaves the version alone - which is why `run_flow` puts the
        // same sentence on the server log on every run until a save.
        //
        // Every note but the counts note, which is kept above instead (S4
        // orchestrator ruling 8): that one is a standing fact, shown as a
        // persistent line for as long as it is true, not once per open.
        for (const note of migrationNotes(rec)) get().flowsAppendLog(note, "warn");
        // The TARGET cards' chips (#189 S1 item 9). Not awaited here, nor after
        // a save or a RUN: the read compiles the flow and scans the session
        // files on the server, and a card decoration must not hold the editor
        // open, the save before a close, or the RUN press.
        liveReadAt = -Infinity;
        void fetchProgress();
        await get().flowsCompile();
      } catch (e) {
        writeLibraryError(errText(e));
      }
    },

    flowsDismissLibraryError: () => { writeLibraryError(null); },

    flowsSave: async () => {
      const { record, graph, dirty } = get().flows;
      if (!record || record.readonly || !dirty) return;
      const sent = { id: record.id, graph, name: record.name };
      saving = sent;
      // THE SAVING WORD (`flows.saving`): written with the PUT, before it, so
      // no render sees a PUT out under a pill that says SAVED or UNSAVED
      // EDITS. Cleared by the `finally` below, which follows `saving` itself.
      set((s) => patch(s, { saving: true }));
      // #500 residual: this call's own completion, exposed as `savingPromise`
      // so `flowsOpen`'s carried-save branch can await THIS exact PUT rather
      // than firing a second one. Wrapped rather than just awaiting `flowsSave()`
      // itself recursively, because the try/catch/finally below must still run
      // (and still clear `saving`) whether a caller is awaiting the promise or
      // not -- the IIFE is the PUT's lifetime, `savingPromise` a handle onto it.
      const run = (async () => {
      try {
        const saved = (await flowsApi.save(record.id,
          { ...record, graph })) as FlowRecordRec;
        // WHAT WAS SENT IS WHAT WAS SAVED, and nothing after it (#215). This
        // wrote `dirty: false` unconditionally, so an edit made inside the
        // PUT's round trip - a param, a drag, a wire, a rename - was marked
        // saved while the canvas still showed it. The next SAVE then sent
        // nothing, `flowsCloseEditor`'s save declined on `!dirty`, and every
        // way out of the editor dropped the edit without a word; meanwhile the
        // TARGET chip, hidden only while `dirty`, drew the saved flow's count
        // beside an unsaved recipe.
        //
        // So `dirty` stays true when the canvas is no longer what was sent.
        // Identity is enough for the graph: every edit replaces the graph
        // object (`touch`), and a false positive costs one redundant PUT while
        // a false negative loses an edit. The name lives on the record, which
        // the server's answer replaces, so an in-flight rename is carried onto
        // that answer or the next PUT would send the old name back.
        const cur = get().flows.record;
        // A STALE COMPLETION: another flow was opened while this PUT was in
        // flight. Its answer belongs to a record no longer open, and writing
        // it would put this flow's id under the other flow's graph - which
        // the check below would then call an unsaved edit, so the next close
        // would PUT that graph into this flow's file. The other flow's open
        // has already read its own progress.
        if (!cur || cur.id !== record.id) return;
        const renamed = cur.name !== record.name;
        const edited = get().flows.graph !== graph;
        // THE NOTES ARE THE ANSWER'S, NOT THE FLOW'S. They are said once below,
        // and the record kept here is what the next SAVE sends back. The
        // server's model takes `migrated` as MigrationNote objects and refuses
        // the bare "counts" the spec writes, so a note kept here would make
        // every later save a 422, and a close, which does not wait for its
        // save to succeed, would then drop the edit.
        const kept: FlowRecordRec = { ...saved };
        delete kept.migrated;
        delete kept.reanchored;
        const switched = answerSwitchedCounts(saved);
        set((s) => patch(s, {
          record: renamed ? { ...kept, name: cur.name } : kept,
          dirty: edited || renamed,
          // THE SWITCH REACHES THE CANVAS (ruling 2). The server stored every
          // TARGET and POOL counting accepted subs; the graph here still says
          // what was sent. Written in, as the server wrote it, into whatever
          // graph is on screen now: the counts line (`countsNotice`) reads
          // this graph and so comes down, the draft compile counts what the
          // stored flow counts, and the next save does not switch it again.
          // Not an edit: `dirty` was decided above, from what was sent.
          // The history too (`withCountsAccepted`): an undo must not take the
          // server's switch back.
          ...(switched
            ? { graph: acceptCounts(s.flows.graph), history: withCountsAccepted(historyOf(s.flows)) }
            : {}),
        }));
        // What the save did to the counts, said once (`saveAnswerLines`).
        // AFTER the stale check above: an answer for a flow no longer open
        // would land on another flow's log, and CONTINUE's dropped-steps
        // question still guards that flow's ledger when it next runs.
        for (const line of saveAnswerLines(saved, saved.graph ?? graph)) {
          get().flowsAppendLog(line.msg, line.tone);
        }
        // A restart is also said where the operator is looking (S4
        // orchestrator ruling 8): one toast through the store's one toast
        // model, naming every block the save re-anchored.
        const toast = reanchorToast(saved, saved.graph ?? graph);
        if (toast) get().enqueueToast?.(toast);
        // What the server counts is the STORED graph, and the save just
        // changed it: a new exposure is a new step id with nothing banked.
        void fetchProgress();
        // AND THE COMPILE ANSWER IS REFRESHED (#356). It was asked for only
        // on open and on DONE, so after any other edit and its save it
        // described the graph as opened, and every reader of it went stale:
        // the loss marks, the checks pill, the PLAN tab, and the loop chip,
        // whose one unguarded case was exactly this one (a skip-list edit,
        // then SAVE, which clears `dirty` and leaves the grid alone).
        //
        // OF THE GRAPH THE STORE HOLDS NOW, after the write above: the graph
        // this save stored, with the server's counts switch written in as
        // the server wrote it, so the answer is current the moment it lands.
        // Were an edit made inside the PUT's round trip, it is on screen and
        // `dirty` says so, and the answer describes what is on screen, which
        // is what every reader of `compiled` draws it beside.
        //
        // Only here: a refused PUT stored nothing new (the catch below), and
        // a save with nothing to send, or one answered after another flow
        // opened, returned above. NOT AWAITED, for the reason the progress
        // read is not: a close saves first, and a compile must not hold the
        // editor open for its round trip. `flowsCompile` keeps the answer
        // only while its flow is still the one open.
        void get().flowsCompile();
      } catch (e) {
        writeLibraryError(errText(e));
      } finally {
        if (saving === sent) { saving = null; savingPromise = null; }
        // THE WORD FOLLOWS THE NEWEST PUT, not this one: while a later save is
        // out `saving` is still set (only the save that is current clears it
        // above), so an older PUT settling does not put SAVING out under it.
        // A failed PUT lands here too: `dirty` is then still true, and the
        // pill falls back to UNSAVED EDITS. Written only when it changes, so a
        // reset of `flows` (sign-out) is not written over for nothing.
        if (get().flows.saving !== (saving !== null)) {
          set((s) => patch(s, { saving: saving !== null }));
        }
      }
      })();
      savingPromise = run;
      await run;
    },

    flowsCloseEditor: async () => {
      // As `flowsOpen`: the close saves for itself, below, and an edit that
      // lands inside that save arms a new autosave.
      cancelAutosave();
      await get().flowsSave();
      // A SAVE THAT FAILED MUST NOT BE CLEARED AWAY (#500). `dirty` once the
      // save above has settled is the same test `flowsOpen`'s own refusal
      // reads (#450): the PUT failed (its catch wrote `libraryError`), or an
      // edit landed inside its round trip (`flowsSave` keeps `dirty` for that,
      // #215). Either way the graph on screen is not the one the server
      // holds, and clearing it here would be worse than `flowsOpen`'s
      // refusal: this close then reloads the library below, and a successful
      // `flowsLoadLibrary` clears `libraryError` too (#555), so the save's own
      // failure text would be gone along with the edit - the operator finding
      // out only on the next reopen, or when a night runs the stale graph.
      //
      // `!record?.readonly` is the same carve-out `flowsOpen` makes for an
      // Example (#450): the server refuses to save one at all, so
      // `flowsSave` returns at once and `dirty` never clears on its own -
      // refusing the close for it would trap the operator in an Example they
      // cannot keep, for good.
      const now = get().flows;
      if (now.dirty && !now.record?.readonly) {
        // In `libraryError` and a toast for the same reason `flowsOpen`'s
        // refusal uses both: callers that read the door's outcome (a future
        // `leaveFlowEditor`) read `libraryError`, and the callers that close
        // from an effect, with nothing of their own to show, need the toast.
        writeLibraryError(FLOW_OPEN_OVER_UNSAVED);
        get().enqueueToast?.({
          level: "error", title: FLOW_NOT_OPENED, detail: FLOW_OPEN_OVER_UNSAVED, source: "flows",
        });
        return;
      }
      set((s) => patch(s, {
        record: null, graph: { nodes: [], edges: [] }, dirty: false,
        sel: null, editNode: null, wire: null, tapWire: null,
        // The history belongs to the flow that closed (#688 part 3).
        history: FLOW_HISTORY_EMPTY,
        // An answer belongs to the open record and goes with it, and so do
        // the note its read carried and the sessions known to be its (#449).
        progress: null,
        sessionIds: NO_SESSIONS,
        countsNote: null,
        ui: { ...s.flows.ui, screen: "library", paletteOpen: false },
      }));
      // ONE ASK, NOT THE RETRIES (#859): `leaveFlowEditor` (openFlow.ts) holds
      // this close as its one-at-a-time promise until it settles, and a close
      // held through 82 s of retries would hand that stale promise to the
      // NEXT flow's close. The library screen's own re-ask and RETRY cover a
      // failure here.
      await get().flowsLoadLibrary({ retry: false });
    },

    // ─────────────────────────────────────────────────────────── graph edits
    flowsAddNode: (type, at) => {
      // THE ID IS MINTED HERE, OUTSIDE THE WRITE, so it can be returned (spec
      // 2.1): a TARGET dropped from the palette opens its modal at once, and
      // a caller that had to guess the id of the node it just made would
      // guess from the graph, where a second drop in the same frame, or a
      // duplicated id in a hand-built file, hands it the wrong node.
      const id = nextNodeId();
      set((s) => {
        // A DROP IS A CREATION, so the node is written with `createParams`:
        // the missing-key defaults overlaid with the type's "Created as"
        // column (spec 3.1). The defaults alone are what a SAVED node lacking
        // a key is read as, and they keep each key's old meaning: a TARGET
        // built from them counted rejected subs and carried M31's name and
        // coordinates, so one renamed M16 and run slewed to Andromeda, #190's
        // defect through the palette's door. Both editors' palettes drop
        // through here.
        const node = {
          id, type, x: at.x, y: at.y,
          params: createParams(type),
        };
        return commit(s, { ...s.flows.graph,
                          nodes: [...s.flows.graph.nodes, node] });
      });
      return id;
    },

    flowsMoveNode: (id, x, y) => set((s) => {
      const g = s.flows.graph;
      const graph = { ...g, nodes: g.nodes.map((n) => (n.id === id ? { ...n, x, y } : n)) };
      // A MOVE THAT GOES NOWHERE (a block that is gone, a drag that came back
      // to the exact spot) is written as it always was, but it is not an edit
      // to take back: an undo that changed nothing on screen would read as a
      // broken button.
      const node = g.nodes.find((n) => n.id === id);
      if (!node || (node.x === x && node.y === y)) return touch(s, graph);
      // One entry per drag: a write per pointer move joins the one before it.
      return commit(s, graph, { kind: "move", id, key: "xy" });
    }),

    flowsSetParam: (id, key, raw) => set((s) => {
      const node = s.flows.graph.nodes.find((n) => n.id === id);
      if (!node) return {};
      // COERCION KEYS OFF THE TYPE OF THE DEFAULT, exactly as the prototype
      // does. That is why capture's `bin` stays the string "1" - it is a select
      // whose options are strings - while every numeric field keeps only a
      // FINITE number and reverts to its default on anything else, rather
      // than becoming NaN or Infinity. A NaN here reaches the compiler as a
      // step with no exposure, and an Infinity reaches it as null (#358). One
      // rule for this action and the modal's DONE (`coerceParam`), so the two
      // cannot drift.
      const v = coerceParam(NODE_DEFS[node.type].params[key], raw);
      const graph = { ...s.flows.graph,
        nodes: s.flows.graph.nodes.map((n) =>
          n.id === id ? { ...n, params: { ...n.params, [key]: v } } : n) };
      // A value written as it already is (a field left by blur or Enter
      // unchanged) is no edit to take back, as a move that goes nowhere is not.
      if (node.params[key] === v) return touch(s, graph);
      // One entry per burst on one field: a keystroke joins the one before it.
      return commit(s, graph, { kind: "param", id, key });
    }),

    flowsApplyFraming: (id, framing, loop) => {
      // ONE WRITE, ONE COMPILE (spec 2.5). The modal changes a handful of
      // params at once (name, coordinates, grid, overlap, angle, field) and
      // perhaps the loop wire. Through `flowsSetParam` that is one graph
      // write per key, and every write between the first and the last is a
      // block nobody framed: a 3x2 grid on the old coordinates, a new field
      // of view on the old grid. The compile, the doctor chip and the draft
      // progress read whichever of those they catch, and a compile started
      // per key has N answers racing to be the chip. So every param and the
      // wire land in one write, and one compile follows it.
      let wrote = false;
      set((s) => {
        const g = s.flows.graph;
        const node = g.nodes.find((n) => n.id === id);
        if (!node) return {};
        const params = patchedParams(node, framing);
        const nodes = params === node.params
          ? g.nodes : g.nodes.map((n) => (n === node ? { ...n, params } : n));
        // THE LOOP IS JUDGED ON THE FRAMED BLOCK, not the one the modal
        // opened on: DONE that turns a 1x1 into a 3x2 and asks for the loop
        // gets it, and one that turns a 3x2 into a 1x1 gets no NEW wire
        // (spec 1.4: "when the block becomes multi-panel and owns a stage").
        // The loop wire leaving the TAIL is lifted only by `false`: `true`
        // keeps it, and since #410 lifts only a pass wire stranded mid-lane
        // (M12), moving the first to the tail when the tail has none (#429
        // corrected this comment, which said `true` never lifts). So a DONE
        // that makes a looped mosaic a single target must send `false`: left
        // in place, the wire is a pass wire into a 1x1 block, which the
        // compile CONSUMES as a note from the doctor (M4) rather than
        // refusing or rotating anything on it -- no rule, no loss, and Run
        // asks nothing about it (S4 orchestrator ruling 3, spec 1.4 "As
        // built", #349; #397 item 4 corrected this comment, which had left
        // that consequence unsaid).
        const edges = withLoop({ ...g, nodes }, id, loop, nextEdgeId);
        if (nodes === g.nodes && edges === g.edges) return {};
        wrote = true;
        // ONE entry however many params DONE wrote: one undo takes DONE back.
        return commit(s, { ...g, nodes, edges });
      });
      // Nothing written, nothing to check: the compile in hand is still the
      // answer for this graph. Otherwise the promise is the compile's, so the
      // modal marks the card valid only once the compiler has answered.
      return wrote ? get().flowsCompile() : Promise.resolve();
    },

    flowsSetSetting: (key, value) => {
      // REFUSED, NOT COERCED, when FLOW_SETTINGS does not offer it. The
      // engine reads a value it does not know as the default
      // (`resolve_setting`), so a stored typo would show one behaviour in the
      // editor and run another. The editors draw their choices from the same
      // table, so only a caller's mistake reaches this, and it says so with
      // `false` rather than on the flow log, which is the rig's voice.
      //
      // OWN KEYS ONLY. A plain index would find `toString` or `constructor`
      // on the table's prototype, and the `options` read on it threw where
      // the contract says `false`.
      const spec = Object.hasOwn(FLOW_SETTINGS, key)
        ? (FLOW_SETTINGS as Record<string, { options: readonly string[] }>)[key] : undefined;
      if (!spec || !spec.options.includes(value)) return false;
      set((s) => {
        const g = s.flows.graph;
        if (g.settings?.[key] === value) return {};
        // EVERY OTHER KEY IS KEPT: a flow saved by a newer build can carry a
        // setting this one does not know, and a save that dropped it would
        // change what that build runs.
        return commit(s, { ...g, settings: { ...g.settings, [key]: value } });
      });
      return true;
    },

    flowsDeleteSel: () => set((s) => {
      const sel = s.flows.sel;
      if (!sel) return {};
      const g = s.flows.graph;
      const graph = sel.kind === "edge"
        ? { ...g, edges: g.edges.filter((e) => e.id !== sel.id) }
        // Deleting a node takes its wires with it. An edge left pointing at a
        // node that is gone is exactly what FlowGraph.validation_errors()
        // refuses, so the graph would stop compiling and the operator would be
        // told their graph is broken by an action they took on purpose.
        // `...g` as the edge arm has it: the graph also carries the flow's
        // own settings (spec 1.6), which a rebuilt `{ nodes, edges }` dropped.
        : { ...g, nodes: g.nodes.filter((n) => n.id !== sel.id),
            edges: g.edges.filter((e) => e.from !== sel.id && e.to !== sel.id) };
      // THROUGH `commit`, not around it as this write used to go (#688 part 3):
      // a delete that left no entry is the one edit an operator most needs to
      // take back.
      return commit(s, graph, undefined, {
        sel: null,
        editNode: s.flows.editNode === sel.id ? null : s.flows.editNode,
      });
    }),

    flowsConnect: (from, fromPort, to, toPort) => {
      // THE SELF-WIRE AND LANE CHECKS RUN HERE TOO (#197), not only in the two
      // drop resolvers, for the same reason the loop check below does:
      // tap-to-wire (`flowsTapPort`) reaches this action without passing
      // through any resolver, so a check that lived only in `resolveWireDrop`
      // (classic `FlowCanvas`) and its canvasModel.ts copy (#/next) would
      // never see a tap. A drag never trips either branch below — both
      // resolvers refuse the same two cases before they ever call
      // `flowsConnect` — so in practice these are tap's own gates.
      //
      // SELF-WIRE gets a TOAST, not a log line, and that is the one place tap
      // and drag still disagree on purpose: a drag that ends where it started
      // is usually a mis-grab (refused silently), while tapping a second port
      // on the stage just armed is a choice an operator made and gets told
      // about (`flowLoop.SELF_WIRE_REFUSAL`).
      if (from === to) {
        get().enqueueToast?.({ level: "warning", title: SELF_WIRE_REFUSAL, source: "flows" });
        return;
      }
      const { nodes, edges } = get().flows.graph;
      // LANE MISMATCH, the same sentence `resolveWireDrop` toasts on a drag
      // (`flowLoop.laneMismatchRefusal`): into the flow log here, as the loop
      // refusal below already is, since tap has no toast wired for either.
      const lane = laneMismatchRefusal(
        portKindOf(nodes, from, fromPort, "out"), portKindOf(nodes, to, toPort, "in"),
      );
      if (lane) {
        get().flowsAppendLog(lane, "warn");
        return;
      }
      // NO FLOW LOOPS (#149). A flow wire that closes a circle makes the
      // compiler drop every stage on it, and none of them shoots a frame. So
      // the graph is left exactly as it was and the server's own sentence
      // goes to the flow log: a refusal that said nothing would read as a tap
      // or a drop that missed.
      const loop = flowLoopRefusal(nodes, edges, { from, fromPort, to, toPort });
      if (loop) {
        get().flowsAppendLog(loop, "warn");
        return;
      }
      set((s) => {
        const g = s.flows.graph;
        // ONE WIRE PER FLOW INPUT, enforced by REPLACING on drop. models.py
        // names this as the invariant the server relies on: it refuses a graph
        // with two wires into one flow input, so an editor that appended there
        // would produce a graph that saves and then will not load.
        //
        // AN EVENT INPUT FANS IN, and replacing there is data loss (#152): the
        // server allows many wires into one event input (models.py:149-167) and
        // the campaign example needs it - CLOUD WATCH "clouds in" AND PARK +
        // CLOSE "closed" both feed CALIBRATION QUEUE "do". Filtering on every
        // input silently deleted the first feed when the second was drawn, and
        // nothing said so. An input whose lane cannot be resolved is not a flow
        // input, so it is never cleared either.
        const flowInput = portKindOf(g.nodes, to, toPort, "in") === "flow";
        const edges = g.edges
          .filter((e) => !(flowInput && e.to === to && e.toPort === toPort))
          .concat([{ id: nextEdgeId(), from, fromPort, to, toPort }]);
        // IN THE SAME WRITE as the wire that caused it: one graph edit, one
        // dirty/compile cycle, and no moment at which the compile sees a
        // mosaic whose loop leaves a stage in the middle of its lane.
        return commit(s, { ...g, edges: carryLoopWire(g, edges, from) });
      });
    },

    flowsSetName: (name) => set((s) => {
      const record = s.flows.record;
      if (!record) return {};
      const renamed = { ...record, name };
      // The same name written again is no edit to take back.
      if (name === record.name) return patch(s, { record: renamed, dirty: true });
      // THROUGH `commit` (#688 part 3), the graph unchanged: a rename is an
      // edit. The name is typed into an input, one write per keystroke, so
      // the characters of one word are one entry.
      return commit(s, s.flows.graph, { kind: "name", id: record.id, key: "name" },
        { record: renamed });
    }),

    flowsUndo: () => { if (stepHistory("undo")) void get().flowsCompile(); },
    flowsRedo: () => { if (stepHistory("redo")) void get().flowsCompile(); },

    // ──────────────────────────────────────────────── selection and editing
    flowsSelect: (sel) => set((s) => patch(s, { sel })),
    flowsSetEditNode: (id) => set((s) => patch(s, { editNode: id })),

    // ───────────────────────────────────────────────────────────── viewport
    flowsSetPan: (pan) => set((s) => patch(s, { pan })),
    flowsSetZoom: (zoom, pan) => set((s) =>
      patch(s, pan ? { zoom, pan } : { zoom })),
    flowsFit: (rect) => set((s) => {
      // null on an empty graph. Leaving the viewport alone is the right answer
      // there - "fit nothing" has no meaningful pan, and defaulting to 0,0/1.0
      // would yank the canvas out from under an operator who pressed FIT before
      // adding a node.
      const fit = fitView(s.flows.graph.nodes, rect, NODE_DEFS, "desktop");
      return fit ? patch(s, { pan: fit.pan, zoom: fit.zoom }) : {};
    }),

    // ────────────────────────────────────────────────────────────── wiring
    flowsBeginWire: (w) => set((s) => patch(s, { wire: w })),
    flowsMoveWire: (to) => set((s) => (s.flows.wire
      ? patch(s, { wire: { ...s.flows.wire, to } }) : {})),
    flowsEndWire: (drop) => {
      const w = get().flows.wire;
      set((s) => patch(s, { wire: null }));
      if (w && drop) get().flowsConnect(w.from, w.fromPort, drop.nodeId, drop.portId);
    },

    flowsTapPort: (nodeId, portId, dir) => {
      const armed = get().flows.tapWire;
      if (!armed) {
        // Only an OUTPUT arms. Tapping an input first would leave the operator
        // holding a wire with no source and no way to say what it carries.
        if (dir === "out") {
          set((s) => patch(s, { tapWire: { from: nodeId, fromPort: portId } }));
        }
        return;
      }
      set((s) => patch(s, { tapWire: null }));
      if (dir === "in") get().flowsConnect(armed.from, armed.fromPort, nodeId, portId);
    },

    // ────────────────────────────────────────────────────────────── server
    flowsCompile: async () => {
      const { graph, record } = get().flows;
      const ticket = ++compileStarted;
      set((s) => patch(s, { compiling: true }));
      // Still the flow this compile was asked for. A close saves first, so a
      // save's compile can outlive its editor, and the sign-out gate
      // (lib/authGate.ts) resets `flows` without waiting for anything in
      // flight: an answer written after it would put the rig's plan, its
      // targets and filters, behind the login screen.
      const ours = () => get().flows.record?.id === record?.id;
      // Only the newest compile STARTED settles the checking flag: while a
      // newer one is out, the flow is still being checked.
      const newest = () => ticket === compileStarted;
      try {
        const answer = await flowsApi.compileDraft(graph, record?.name ?? "");
        const keep = ticket > compileKept && ours();
        if (keep) compileKept = ticket;
        if (!keep && !newest()) return;
        set((s) => patch(s, {
          // `from` is the graph this request SENT, captured before the
          // await, never the graph on screen now (see FlowCompiled).
          ...(keep ? { compiled: { ...answer, from: graph } } : {}),
          ...(newest() ? { compiling: false } : {}),
        }));
      } catch (e) {
        // The compile is advisory - it drives the doctor chip, not the run - so
        // a failure leaves the LAST GOOD result in place rather than blanking
        // the chip. A chip that vanished on a dropped request would read as
        // "no problems found".
        if (newest()) set((s) => patch(s, { compiling: false }));
        // Said only while its flow is open: the log is one strip for
        // whichever flow is, and "could not check this flow" on it would be
        // about another one.
        if (!ours()) return;
        get().flowsAppendLog(`could not check this flow: ${errText(e)}`, "warn");
      }
    },

    flowsRefreshProgress: () => fetchProgress(true),

    flowsFetchTonight: async (options) => {
      // `!== false`, not truthiness: a caller that hands this action straight
      // to an event handler passes an event as `options`, and that must read
      // as the default (flush), not as a request for a pure read.
      const flush = options?.flush !== false;
      const start = get().flows;
      const id = start.record?.id;
      if (!id) return;
      const ticket = ++tonightTicket;
      set((s) => patch(s, {
        tonightLoading: true, tonightError: null,
        tonightRetry: null, tonightErrorTransient: false,
        // THE ANSWER IN HAND IS ABOUT THE FLOW AS LAST SAVED, and an edited
        // flow is about to replace that flow (#688). Left on screen while the
        // PUT is out it is last round's story under this round's title: the
        // very symptom this flush exists for, for as long as a round trip
        // takes. An example's edits are never saved, so nothing replaces its
        // flow and its answer stays. A read that does not flush replaces
        // nothing, so it keeps the answer too.
        ...(flush && start.dirty && !start.record?.readonly ? { tonight: null } : {}),
      }));
      // STILL THIS READ'S TO WRITE? A newer read owns the flag and the answer;
      // a flow that was closed or replaced during the flush has no use for
      // one, and nobody else would clear the flag it left set.
      const superseded = (): boolean => {
        if (ticket !== tonightTicket) return true;
        if (get().flows.record?.id === id) return false;
        set((s) => patch(s, { tonightLoading: false, tonightRetry: null }));
        return true;
      };
      try {
        if (flush) {
          // SAVE THE CANVAS BEFORE THE ROUTE READS THE FLOW (#688): see
          // `saveBeforeRead`. It never rejects.
          await saveBeforeRead();
          if (superseded()) return;
          // AND PLAN IS A COMPILE OF THE CANVAS. `flowsSave`'s own compile is
          // not awaited and has not landed when its PUT returns; a flow whose
          // edit could not be saved (an Example, a refused PUT) never had one.
          // So when the compile in hand is not for the graph on screen, ask
          // for one and wait: the PLAN tab draws `compiled`, and last round's
          // plan under this round's title is the report this fixes. A clean
          // flow that is already compiled asks for nothing.
          if (!compiledIsCurrent(get().flows)) await get().flowsCompile();
          if (superseded()) return;
        }
        // ONLY THE GET IS ASKED AGAIN (#859). The save and the compile above
        // are a PUT and a POST, and run once.
        const tonight = await retryTransient(() => flowsApi.tonight(id), {
          stop: () => ticket !== tonightTicket || get().flows.record?.id !== id,
          onRetry: (r) => {
            if (ticket === tonightTicket && get().flows.record?.id === id) {
              set((s) => patch(s, { tonightRetry: r }));
            }
          },
        });
        if (superseded()) return;
        set((s) => patch(s, { tonight, tonightLoading: false, tonightRetry: null }));
      } catch (e) {
        if (superseded()) return;
        set((s) => patch(s, {
          tonightLoading: false, tonightError: errText(e), tonightRetry: null,
          tonightErrorTransient: isTransientLoadError(e),
        }));
      }
    },

    flowsFetchCalHealth: async () => {
      const id = get().flows.record?.id;
      try {
        const calHealth = (await flowsApi.calibrationHealth(id)) as FlowCalHealth;
        set((s) => patch(s, { calHealth }));
      } catch {
        // Left null, which the matrix renders as "could not read the library" -
        // NOT as an empty matrix. An empty matrix means "nothing is planned",
        // and the two must never look alike.
        set((s) => patch(s, { calHealth: null }));
      }
    },

    flowsRun: async (flags = {}) => {
      const id = get().flows.record?.id;
      if (!id) return null;
      // RUN RUNS THE STORED FLOW, so the canvas is stored first (#688). The
      // classic editor posted the run with whatever the last save left, and an
      // edit made since - the block the operator had just swapped - was not in
      // it: the night started on the graph that had been replaced, with the
      // edit on screen to say otherwise. Every door passes through here
      // (`useFlowRunControls`, the Sky flow sheet, Send-to-Wizard), so none
      // can forget. No compile is waited for: see `saveBeforeRead`.
      await saveBeforeRead();
      const after = get().flows;
      if (after.record?.id !== id) {
        // The operator left the flow while its save was out. Starting a night
        // from a screen that is gone is the wrong default, and the flow log
        // now belongs to whichever flow is open, so this one says it as a toast.
        get().enqueueToast?.({
          level: "warning", title: RUN_NOT_STARTED, source: "flows",
          detail: "That flow was closed while it was saving, so nothing was started.",
        });
        return null;
      }
      if (after.dirty) {
        // THE EDIT IS STILL NOT STORED, whatever the reason: the PUT failed
        // (its catch wrote `libraryError`), an edit landed inside its round
        // trip (`flowsSave` keeps `dirty` for that, #215), or the flow is an
        // Example, which the server refuses to save at all and `flowsSave`
        // therefore never sends. The same single test `flowsOpen` and
        // `flowsCloseEditor` refuse on. Posting now would run the stored flow
        // beside an edit on screen that the operator believes went with it.
        const detail = after.record?.readonly ? RUN_UNSAVED_EXAMPLE_REASON : RUN_NOT_SAVED_REFUSAL;
        get().flowsAppendLog(`could not start: ${detail}`, "bad");
        get().enqueueToast?.({
          level: "error", title: RUN_NOT_STARTED, detail, source: "flows",
        });
        return null;
      }
      try {
        const res = await flowsApi.run(id, flags);
        set((s) => patch(s, {
          // `startedAt` stamps THIS optimistic belief (#647): read by
          // `flowRunState.ts`'s `RUN_PHASE_BRIDGE_MS` window, so a label
          // that leans on this guess stops doing so once the bridge has had
          // long enough to hear from the engine either way.
          run: { ...s.flows.run, phase: "running", startedAt: Date.now(),
                 frames: 0, frameGoal: res.frames,
                 acceptedUnmapped: flags.acceptUnmapped ? (res.unmapped ?? []) : [] },
          // The session this run went into is this flow's, known from this
          // moment: the live refresh (#214) recognizes the run's frames by
          // it, and run mode, the RUN button and the readouts the run itself
          // (#449), before any progress answer has named it, and through the
          // clearing read started below. Only while the flow that was run is
          // still the one open: another flow's list is not this one's.
          ...(s.flows.record?.id === id
            ? { sessionIds: withSession(s.flows.sessionIds, res.session?.id) } : {}),
        }));
        // Which ledger the night went into, in words - "continued night 3: 7
        // steps kept, 0 new". Without it a CONTINUE is indistinguishable from
        // a fresh start on every surface that shows the log.
        const line = sessionLogLine(res.session);
        if (line) get().flowsAppendLog(line, "info");
        // The run may have gone into a NEW session (START OVER, or the first
        // night), whose counts are not the ones the cards are showing.
        void fetchProgress();
        // #643 (W5 integration): `disarmed`, present only when non-empty -
        // the codebase's own convention (`below_horizon`) - names every
        // session this start's SINGLETON (`SequenceEngine.start`) turned
        // auto-resume off for (#595, D-04). `FlowRunResult` does not declare
        // the field (it belongs to a route `NowEmpty.tsx`'s WP-65 fix does
        // not call), so it is read off the parsed response exactly as that
        // file's own two call sites do, not through a widened type.
        const disarmed = (res as unknown as { disarmed?: DisarmedSession[] }).disarmed;
        return disarmed && disarmed.length > 0 ? { kind: "started", disarmed } : null;
      } catch (e) {
        // A 409 carrying `unmapped` is not a failure - it is the server asking
        // whether the operator accepts running a flow that will not honour part
        // of their graph. Handing the list back lets the caller show it and
        // ask; swallowing it would turn a question into an error.
        //
        // THIS READ WAS DEAD FOR AS LONG AS IT EXISTED. It looked for
        // `err.unmapped` and `err.body?.unmapped`; ApiError carried NEITHER
        // (it kept message/status/code/id and dropped the decoded body), and
        // the server nests the payload under `detail` anyway. So the guard
        // could never be true, every flow with a loss fell through to the log
        // line below, and RUN silently did nothing — on a rig where almost
        // every flow has a loss. `apiErrorPayload` is the one place that knows
        // which of the two shapes FastAPI used.
        const err = e as { code?: string; body?: unknown };
        const payload = apiErrorPayload(err.body);
        const list = payload?.unmapped as FlowCompileResult["unmapped"] | undefined;
        if (err.code === "unmapped" && list) return { kind: "unmapped", unmapped: list, flags };
        // CONTINUE's questions, the same kind of 409 (#189 S1): the server
        // saying what continuing the flow's session would do to its ledger,
        // and waiting for a yes. Before this branch they fell to the line
        // below, so Run on any flow with a pre-S1 session printed "could not
        // start" and offered no way forward - the dead guard above, again.
        const question = continueQuestion(err.code, payload, errText(e));
        if (question) return { kind: "continue", question, flags };
        get().flowsAppendLog(`could not start: ${errText(e)}`, "bad");
        return null;
      }
    },

    // ──────────────────────────────────────────────────────────────── misc
    flowsAppendLog: (msg, tone = "info") => set((s) => patch(s, {
      logs: [...s.flows.logs,
             { id: ++logSeq, ts: Date.now(), msg, tone }].slice(-LOG_RING),
    })),

    flowsSetUi: (p) => set((s) => patch(s, {
      ui: { ...s.flows.ui, ...p },
      // Leaving the phone FLOW tab CANCELS a half-made wire (§C.15: "switching
      // tabs clears tapWire"). An arm is a half-finished sentence only that tab
      // can finish; carried across to MONITOR it means the next port touched,
      // minutes later, silently completes a wire the operator forgot starting.
      // Done here rather than in the tab bar so the CANVAS tab's own drag
      // wiring and any future caller inherit it.
      ...(p.phoneTab !== undefined && p.phoneTab !== s.flows.ui.phoneTab
        ? { tapWire: null }
        : {}),
    })),
  };
}
