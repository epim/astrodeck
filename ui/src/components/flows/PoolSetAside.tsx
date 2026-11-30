// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// PoolSetAside.tsx - a POOL node's set-aside candidates, and the button that
// takes them back, in the classic inspector (#1245; backlog wave 12, WP 12.3;
// #600 RETRY SET-ASIDE; #1336 the running session and the #/next editor).
//
// WHY THE POOL INSPECTOR. The retry route clears a pool's candidates as it
// clears a mosaic's panels, and the Target modal draws that control for the
// panels, but a pool opens no modal (the door is a TARGET's) and the modal's
// PANELS section is a grid of cells. The one place the operator already edits a
// pool is its inspector, beside "Candidates", so the control stands here, in
// `FlowInspector`'s pool block, and in the #/next editor's
// (`next/.../inspector/PoolSetAsideNext.tsx`).
//
// This file only DRAWS the model (`poolSetAsideModel.ts`: dormant or live rows,
// the retry, why it is locked, what the last press did). No reason text is
// shown: the route sends none, only the candidate and whether it may still
// expire tonight.
//
// LIGHT ON PURPOSE: this is imported by the classic flows view, which must not
// pull in the framing modules (classicFrameHost.test.tsx).
import type { JSX } from "react";
import { HonestButton } from "../ui";
import {
  POOL_ASIDE_HEADING, RETRY_SET_ASIDE_CANDIDATES, candidateRowText, usePoolSetAside,
} from "./poolSetAsideModel";

// The words stay importable from here, where WP 12.3 put them.
export {
  CANDIDATE_ASIDE_TONIGHT, CANDIDATE_ASIDE_FOR_NOW, CANDIDATE_RETRY_QUEUED, POOL_ASIDE_HEADING,
  RETRY_SET_ASIDE_CANDIDATES, RETRY_CANDIDATES_NEEDS_ACCESS, RETRY_ALREADY_QUEUED,
  candidateRowText, usePoolSetAside,
} from "./poolSetAsideModel";
export type { PoolRow, PoolSetAsideModel } from "./poolSetAsideModel";

const BTN =
  "font-display font-semibold text-[10.5px] tracking-[0.12em] rounded-[10px] " +
  "border border-accent2 bg-accent-fill text-accent px-3 py-2 cursor-pointer";

export default function PoolSetAside({ nodeId }: { nodeId: string }): JSX.Element | null {
  const { rows, offer, locked, why, note, press } = usePoolSetAside(nodeId);
  if (offer === null && note === null) return null;

  return (
    <div className="flex flex-col gap-1.5" data-testid="pool-set-aside">
      {offer !== null && (
        <>
          <div className="font-display font-semibold text-[10.5px] tracking-[0.12em]">{POOL_ASIDE_HEADING}</div>
          <ul className="flex flex-col gap-1 text-[11.5px] text-dim">
            {rows.map((r) => (
              <li key={r.key} data-testid="pool-set-aside-row" data-candidate={r.name}>
                {candidateRowText(r)}
              </li>
            ))}
          </ul>
          <div data-testid="pool-set-aside-retry">
            <HonestButton className={BTN} reason={locked}
              onClick={press}
              // The reason is already on screen in the line below the button,
              // so a locked press has nothing more to say.
              onExplain={() => {}}>
              {RETRY_SET_ASIDE_CANDIDATES}
            </HonestButton>
          </div>
          {why && <div className="text-[11px] text-dim" data-testid="pool-set-aside-why">{why}</div>}
        </>
      )}
      {note !== null && (
        <div className="text-[11.5px] text-dim" role="status" data-testid="pool-set-aside-note">{note}</div>
      )}
    </div>
  );
}
