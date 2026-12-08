// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// poolSetAsideModel.ts - what a POOL node's set-aside control knows, for both
// of its skins (#1245, #1336): the classic inspector's `PoolSetAside.tsx` and
// the #/next editor's `PoolSetAsideNext.tsx`. A hook, the words, and the row
// shape; no markup, so the new UI may import it (r7Parity.test.ts LOGIC_MODULES)
// without pulling the classic component's Tailwind tree.
//
// The rows have one shape from either source:
//
//   * DORMANT: the open flow's session is dormant and the pool's progress
//     block names candidates (`set_aside`, server `progress._set_aside_tonight`)
//     and the pool's group (`group_id`). A retry clears the stored session's
//     records, and the progress is re-read so the rows leave.
//   * LIVE (#1336, #1355): a run of this flow is live (`flowRunLive`) and the
//     pool is found by its `group_id`, never a name. The rows are the
//     published group's `set_aside` while the scheduler is on this pool
//     (`poolGroupForBlock`), and otherwise this pool's entry of
//     `state.group_set_aside`, which lists every group that holds a set-aside
//     whichever group the scheduler is on (`asideOnlyGroup`; no reason, so
//     the row words carry none). Either way an entry carries the candidate's
//     name and `for_now`. A retry only QUEUES: the run takes the candidates
//     up at its next selection and judges them again, so the rows stay,
//     marked "retry queued", until the run stops listing them. The progress
//     route says nothing of a running session's set-aside, so it is not
//     re-read.
//
// A live run of this flow and a dormant session of it are never both offered:
// while the run is live the control reads the run, and a progress answer left
// over from before it started offers nothing.
//
// "CANDIDATE", NEVER "PANEL". A pool's members are candidates the scheduler
// picks between (`SequenceEngine._member_word`). The two phrases the panels'
// rows use are COPIED here (the classic flows view must not import the framing
// modules, classicFrameHost.test.tsx) and held equal to `PanelsSection`'s by
// w12_3PoolSetAside.test.tsx.
import { useEffect } from "react";
import { useStore } from "../../store";
import { accessPhrase, useCapability } from "../../lib/caps";
import { asideOnlyGroup, flowRunLive, knownSessions, poolGroupForBlock } from "./flowRunState";
import { RETRY_IN_FLIGHT, useRetrySetAside } from "./retrySetAside";

/** PanelsSection's SET_ASIDE_TONIGHT and SET_ASIDE_FOR_NOW, copied. */
export const CANDIDATE_ASIDE_TONIGHT = "set aside tonight";
export const CANDIDATE_ASIDE_FOR_NOW = "set aside for now; tried once more tonight";
/** Appended to a row whose retry the live run has queued and not yet taken up. */
export const CANDIDATE_RETRY_QUEUED = "retry queued";
export const POOL_ASIDE_HEADING = "SET ASIDE TONIGHT";
export const RETRY_SET_ASIDE_CANDIDATES = "RETRY SET-ASIDE CANDIDATES";
/** Why the button is locked for a principal without `control.mount`: a
 *  retried candidate is slewed to by the run. */
export const RETRY_CANDIDATES_NEEDS_ACCESS =
  `retrying set-aside candidates hands them back to the run, which slews to them, and needs ${accessPhrase("control.mount")}`;
/** Why the button is locked while every listed candidate is queued: what a
 *  second press would do, which the rows' "retry queued" does not say. */
export const RETRY_ALREADY_QUEUED =
  "pressing again changes nothing: the run already holds this retry";

export interface PoolRow {
  key: string;
  name: string;
  forNow: boolean;
  /** The live run holds a retry of this candidate it has not taken up yet. */
  queued: boolean;
}

/** The words of a candidate's row: why it is aside, and a queued retry. */
export function candidateRowText(row: PoolRow): string {
  const why = row.forNow ? CANDIDATE_ASIDE_FOR_NOW : CANDIDATE_ASIDE_TONIGHT;
  return `${row.name}: ${why}${row.queued ? `, ${CANDIDATE_RETRY_QUEUED}` : ""}`;
}

export interface PoolSetAsideModel {
  rows: readonly PoolRow[];
  /** What a press asks for, null when nothing is offered: the pool's group,
   *  and the stored session's id or null for the live run. */
  offer: { groupId: string; sessionId: string | null } | null;
  /** Why the button is locked, null when it is not. */
  locked: string | null;
  /** The sentence to DRAW under the button: `locked`, except that the queued
   *  lock is left out while the press's note is on screen, since the note
   *  already says the retry is held and what happens next. The button keeps
   *  its `locked` reason either way. */
  why: string | null;
  /** What the last press did, in words; null before one and while one is out. */
  note: string | null;
  press: () => void;
}

const NO_NAMES: readonly string[] = [];

export function usePoolSetAside(nodeId: string): PoolSetAsideModel {
  const progress = useStore((s) => s.flows.progress);
  const sequence = useStore((s) => s.sequence);
  const record = useStore((s) => s.flows.record);
  const sessionIds = useStore((s) => s.flows.sessionIds);
  const canControlMount = useCapability("control.mount");
  const { retrying, note, queued, forget, press } = useRetrySetAside();

  const block = progress?.blocks?.find((b) => b?.node_id === nodeId) ?? null;
  const pool = block?.kind === "pool" ? block : null;
  const groupId = pool?.group_id ?? null;
  const runLive = flowRunLive(knownSessions({ record, sessionIds }), sequence);
  // The published group while the scheduler is on this pool, else the pool's
  // entry of `group_set_aside`, which lists every group (#1355).
  const liveGroup = runLive ? (poolGroupForBlock(sequence, groupId) ?? asideOnlyGroup(sequence, groupId, "pool")) : null;
  const session = progress?.session ?? null;

  let rows: PoolRow[] = [];
  let sessionId: string | null = null;
  if (liveGroup !== null) {
    rows = (liveGroup.set_aside ?? []).map((a) => ({
      key: a.panel, name: a.panel, forNow: a.for_now === true, queued: queued.includes(a.panel) }));
  } else if (!runLive && pool !== null && session?.status === "dormant") {
    rows = (pool.set_aside ?? []).map((r) => ({
      key: r.target_id, name: r.name, forNow: r.for_now, queued: false }));
    sessionId = session.id;
  }

  // The run took a queued candidate up once the group stops listing it; a
  // candidate set aside again after that is a fresh row, not a queued one.
  const listed = liveGroup !== null ? rows.map((r) => r.name) : NO_NAMES;
  const listedKey = listed.join("\n");
  useEffect(() => { forget(listed); }, [listedKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const offer = rows.length > 0 && groupId !== null ? { groupId, sessionId } : null;
  const allQueued = rows.length > 0 && rows.every((r) => r.queued);
  const locked = !canControlMount ? RETRY_CANDIDATES_NEEDS_ACCESS
    : retrying ? RETRY_IN_FLIGHT : allQueued ? RETRY_ALREADY_QUEUED : null;
  const why = locked === RETRY_ALREADY_QUEUED && note !== null ? null : locked;
  return {
    rows, offer, locked, why, note,
    press: () => { if (offer !== null) press(offer.groupId, offer.sessionId); },
  };
}
