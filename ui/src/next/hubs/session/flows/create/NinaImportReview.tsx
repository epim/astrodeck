// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// NinaImportReview.tsx -- the review of an imported NINA sequence, in the
// #/next library (#766, docs/flows/nina-import.md).
//
// The classic library reviews in an overlay built from legacy components, which
// this tree may not mount (r7Parity). The draft is not a route either (it is
// unsaved and holds a whole flow), so the review is a card in the Flows screen
// above the list, in the rebuilt primitives. The logic is the classic sheet's:
// `lib/ninaImport.ts` orders the warnings, sends the file and saves the draft
// through the ordinary `POST /api/flows`.
import type { JSX } from "react";
import type { NinaImportResult } from "../../../../../lib/flowsApi";
import { NINA_IMPORT_LABEL, ninaTypeName, orderWarnings, reviewHeading }
  from "../../../../../lib/ninaImport";
import { ActionButton, Card, Label, Mono } from "../../../../ui";

export function NinaImportReview({ result, fileName, saving, saveReason, onSave, onCancel, onExplain }: {
  result: NinaImportResult;
  fileName: string;
  saving: boolean;
  saveReason: string | null;
  onSave: () => void;
  onCancel: () => void;
  onExplain: (reason: string) => void;
}): JSX.Element {
  return (
    <Card tone="accent" data-testid="flows-nina-review">
      <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <Label>{NINA_IMPORT_LABEL}</Label>
        <div style={{ fontSize: 14 }} data-nina-name>{result.flow.name}</div>
        <Mono>{fileName}</Mono>
        {result.summary.lines.map((line) => (
          <div key={line} style={{ fontSize: 12 }}>{line}</div>
        ))}
        <div data-nina-heading><Label>{reviewHeading(result)}</Label></div>
        <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex",
                     flexDirection: "column", gap: 8 }} data-nina-warnings>
          {orderWarnings(result.warnings).map((w, i) => (
            <li key={`${w.code}-${w.type}-${i}`} data-nina-level={w.level}>
              <Mono>
                {w.level === "warn" ? "WARN" : "NOTE"}
                {w.type ? ` ${ninaTypeName(w.type)}` : ""}
                {w.path ? ` ${w.path}` : ""}
              </Mono>
              <div style={{ fontSize: 12 }}>{w.text}</div>
            </li>
          ))}
        </ul>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <ActionButton kind="primary" lockedReason={saveReason} onExplain={onExplain}
            onPress={onSave} busy={saving} data-testid="flows-nina-save">
            {saving ? "SAVING" : "SAVE FLOW"}
          </ActionButton>
          <ActionButton kind="ghost" onPress={onCancel} data-testid="flows-nina-cancel">
            CANCEL
          </ActionButton>
        </div>
      </div>
    </Card>
  );
}
