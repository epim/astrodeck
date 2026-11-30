// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// PoolSetAsideNext.tsx - a POOL stage's set-aside candidates and the button
// that takes them back, in the #/next editor (#1336).
//
// The same control the classic inspector draws (`components/flows/
// PoolSetAside.tsx`, WP 12.3), and the same model: `usePoolSetAside` supplies
// the rows, the retry on offer, why the button is locked and what the last
// press did, whether the candidates come from a dormant session's progress
// block or from a running session's published group. This file only draws it
// with this editor's primitives, and takes every word and testid from the
// shared model, so the two cannot drift. Drawn in the docked column and in the
// stage sheet alike, since both render `FlowNodeEditor`.

import type { JSX } from "react";

import {
  POOL_ASIDE_HEADING, RETRY_SET_ASIDE_CANDIDATES, candidateRowText, usePoolSetAside,
} from "../../../../../components/flows/poolSetAsideModel";
import { ActionButton, Label } from "../../../../ui";
import type { FlowFieldVariant } from "./FlowFieldRow";

export function PoolSetAsideNext({ nodeId, variant = "column" }: {
  nodeId: string;
  variant?: FlowFieldVariant;
}): JSX.Element | null {
  const { rows, offer, locked, why, note, press } = usePoolSetAside(nodeId);
  if (offer === null && note === null) return null;

  return (
    <div className="nx-flowins-group" data-testid="pool-set-aside">
      {offer !== null && (
        <>
          <Label size={10}>{POOL_ASIDE_HEADING}</Label>
          <ul className="nx-flowins-desc" style={{ margin: 0, paddingLeft: 0, listStyle: "none" }}>
            {rows.map((r) => (
              <li key={r.key} data-testid="pool-set-aside-row" data-candidate={r.name}>
                {candidateRowText(r)}
              </li>
            ))}
          </ul>
          <div data-testid="pool-set-aside-retry">
            <ActionButton kind="secondary" size={variant === "sheet" ? "lg" : "md"} full
              onPress={press} lockedReason={locked}
              // The reason is on screen in the line below the button, so a
              // locked press has nothing more to say.
              onExplain={() => {}}>
              {RETRY_SET_ASIDE_CANDIDATES}
            </ActionButton>
          </div>
          {why && <p className="nx-flowins-desc" data-testid="pool-set-aside-why">{why}</p>}
        </>
      )}
      {note !== null && (
        <p className="nx-flowins-desc" role="status" data-testid="pool-set-aside-note">{note}</p>
      )}
    </div>
  );
}
