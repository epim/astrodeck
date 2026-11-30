// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// retrySetAside.ts - the press of RETRY SET-ASIDE, and the words about it, shared
// by every control that offers it: the Target modal's PANELS (a mosaic's
// panels, #600, #727) and the pool inspector's candidates (#1245).
//
// LIGHT ON PURPOSE. The classic flows view must not import the framing modules
// (classicFrameHost.test.tsx walks its static imports), and the pool inspector
// is in that view, so what both controls share lives here and imports only the
// api, the store and React.
//
// A STORED SESSION'S RETRY RE-READS THE PROGRESS (#1335). The rows that offer
// the button are the progress route's `set_aside`, and a dormant retry clears
// the session's records on the server, so once it has settled the hook asks the
// store to read the progress again (`flowsRefreshProgress`): the rows that were
// cleared leave the screen and the button goes with them. It reads after a
// refusal too, since "nothing is set aside" says the rows were stale. A live
// run's retry changes no progress answer the rows read (the live group state
// does), so it re-reads nothing. The button stays locked until the re-read is
// done, so a second press cannot be sent at rows that are about to go.
import { useCallback, useEffect, useRef, useState } from "react";
import { flowsApi } from "../../lib/flowsApi";
import { useStore } from "../../store";

/** Why a retry control is locked between a press and the server's answer. */
export const RETRY_IN_FLIGHT = "a retry is on its way to the run";

/** What a retry's answer says, in words (#600): the panels or candidates
 *  queued, which the run takes up at its next selection and judges as any
 *  other's, so one still unfit is set aside again; or, for a stored session,
 *  the ones cleared. The labels are the server's, so it names a panel by its
 *  cell and a candidate by its name. */
export function retryWords(res: { queued?: string[]; cleared?: string[] } | null | undefined): string {
  const q = res?.queued ?? [];
  if (q.length > 0) {
    return `Retry queued for ${q.join(", ")}: the run takes ${q.length === 1 ? "it" : "them"} up at its next selection and sets ${q.length === 1 ? "it" : "them"} aside again if still unfit.`;
  }
  const c = res?.cleared ?? [];
  return c.length > 0 ? `Cleared ${c.join(", ")} for tonight.` : "Nothing was set aside.";
}

export interface RetrySetAside {
  /** A press is out, or its progress re-read is. */
  retrying: boolean;
  /** The labels a LIVE press queued that the run has not taken up yet (#1336).
   *  Local to the control that pressed: closing it forgets them, and a press
   *  at a candidate already queued is harmless (the engine queues one once). */
  queued: readonly string[];
  /** Keep only the queued labels still in `listed`: the run took the others up. */
  forget: (listed: readonly string[]) => void;
  /** What the last press did, in words: the labels queued or cleared, or the
   *  server's refusal. Null before the first press and while one is out. */
  note: string | null;
  /** Retry `group`'s set-aside panels or candidates: `sessionId` null asks the
   *  live run to take them back, a session id clears that stored session's. */
  press: (group: string, sessionId: string | null) => void;
}

export function useRetrySetAside(): RetrySetAside {
  const refresh = useStore((s) => s.flowsRefreshProgress);
  const [retrying, setRetrying] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [queued, setQueued] = useState<readonly string[]>([]);
  // Set in the effect as well as cleared in its cleanup, so a development
  // StrictMode remount (effects run, clean up, run again) leaves it true.
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const press = useCallback((group: string, sessionId: string | null) => {
    if (retrying) return;
    setRetrying(true);
    setNote(null);
    void (async () => {
      try {
        const res = await (sessionId !== null
          ? flowsApi.retrySetAside(group, sessionId)
          : flowsApi.retrySetAside(group));
        if (alive.current) {
          setNote(retryWords(res));
          if (sessionId === null) setQueued(res?.queued ?? []);
        }
      } catch (e) {
        if (alive.current) setNote(`The retry was refused: ${(e as Error)?.message ?? e}`);
      }
      if (sessionId !== null) await refresh();
      if (alive.current) setRetrying(false);
    })();
  }, [retrying, refresh]);

  const forget = useCallback((listed: readonly string[]) => {
    setQueued((was) => {
      const kept = was.filter((q) => listed.includes(q));
      return kept.length === was.length ? was : kept;
    });
  }, []);

  return { retrying, note, queued, forget, press };
}
