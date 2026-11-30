// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// PoolSetAside.tsx - a POOL node's set-aside candidates, and the button that
// takes them back (#1245; backlog wave 12, WP 12.3; #600 RETRY SET-ASIDE).
//
// WHY THE POOL INSPECTOR. The retry route clears a pool's candidates as it
// clears a mosaic's panels, and the Target modal draws that control for the
// panels, but a pool opens no modal (the door is a TARGET's) and the modal's
// PANELS section is a grid of cells. The one place the operator already edits a
// pool is its inspector, beside "Candidates", so the control stands here, in
// `FlowInspector`'s pool block. The #/next editor's mount is #1336.
//
// WHAT IT DRAWS. Only when the open flow's session is DORMANT and the pool's
// progress block names candidates (`set_aside`, server `progress.
// _set_aside_tonight`) and the pool's group (`group_id`, the group the retry
// names: with no group the route would retry every mosaic as well): one row
// per candidate, "set aside tonight", or "set aside for now" with the tail the
// panels' rows carry, and RETRY SET-ASIDE CANDIDATES. The press is the shared
// hook's (`retrySetAside.ts`): it sends the group and the session, says what
// was cleared, and re-reads the progress so the rows leave. What the press did
// stays on screen after they have gone. No reason text is shown: the route
// sends none, only the candidate and whether it may still expire tonight.
//
// "CANDIDATE", NEVER "PANEL". A pool's members are candidates the scheduler
// picks between (`SequenceEngine._member_word`).
//
// LIGHT ON PURPOSE: this is imported by the classic flows view, which must not
// pull in the framing modules (classicFrameHost.test.tsx), so the two phrases
// the panels' rows use are COPIED here and held equal to `PanelsSection`'s by
// w12_3PoolSetAside.test.tsx, as FlowInspector holds its copied sentences.
import type { JSX } from "react";
import { useStore } from "../../store";
import { accessPhrase, useCapability } from "../../lib/caps";
import { HonestButton } from "../ui";
import { RETRY_IN_FLIGHT, useRetrySetAside } from "./retrySetAside";

/** PanelsSection's SET_ASIDE_TONIGHT and SET_ASIDE_FOR_NOW, copied. */
export const CANDIDATE_ASIDE_TONIGHT = "set aside tonight";
export const CANDIDATE_ASIDE_FOR_NOW = "set aside for now; tried once more tonight";
export const POOL_ASIDE_HEADING = "SET ASIDE TONIGHT";
export const RETRY_SET_ASIDE_CANDIDATES = "RETRY SET-ASIDE CANDIDATES";
/** Why the button is locked for a principal without `control.mount`: a
 *  retried candidate is slewed to by the run. */
export const RETRY_CANDIDATES_NEEDS_ACCESS =
  `retrying set-aside candidates hands them back to the run, which slews to them, and needs ${accessPhrase("control.mount")}`;

const BTN =
  "font-display font-semibold text-[10.5px] tracking-[0.12em] rounded-[10px] " +
  "border border-accent2 bg-accent-fill text-accent px-3 py-2 cursor-pointer";

export default function PoolSetAside({ nodeId }: { nodeId: string }): JSX.Element | null {
  const progress = useStore((s) => s.flows.progress);
  const canControlMount = useCapability("control.mount");
  const { retrying, note, press } = useRetrySetAside();

  const block = progress?.blocks?.find((b) => b?.node_id === nodeId) ?? null;
  const session = progress?.session ?? null;
  const rows = block?.kind === "pool" && session?.status === "dormant" ? block.set_aside ?? [] : [];
  const groupId = block?.group_id ?? null;
  const offer = rows.length > 0 && groupId !== null && session !== null
    ? { groupId, sessionId: session.id } : null;
  if (offer === null && note === null) return null;

  const locked = !canControlMount ? RETRY_CANDIDATES_NEEDS_ACCESS : retrying ? RETRY_IN_FLIGHT : null;
  return (
    <div className="flex flex-col gap-1.5" data-testid="pool-set-aside">
      {offer !== null && (
        <>
          <div className="font-display font-semibold text-[10.5px] tracking-[0.12em]">{POOL_ASIDE_HEADING}</div>
          <ul className="flex flex-col gap-1 text-[11.5px] text-dim">
            {rows.map((r) => (
              <li key={r.target_id} data-testid="pool-set-aside-row" data-candidate={r.name}>
                {r.name}: {r.for_now ? CANDIDATE_ASIDE_FOR_NOW : CANDIDATE_ASIDE_TONIGHT}
              </li>
            ))}
          </ul>
          <div data-testid="pool-set-aside-retry">
            <HonestButton className={BTN} reason={locked}
              onClick={() => press(offer.groupId, offer.sessionId)}
              // The reason is already on screen in the line below the button,
              // so a locked press has nothing more to say.
              onExplain={() => {}}>
              {RETRY_SET_ASIDE_CANDIDATES}
            </HonestButton>
          </div>
          {locked && <div className="text-[11px] text-dim" data-testid="pool-set-aside-why">{locked}</div>}
        </>
      )}
      {note !== null && (
        <div className="text-[11.5px] text-dim" role="status" data-testid="pool-set-aside-note">{note}</div>
      )}
    </div>
  );
}
