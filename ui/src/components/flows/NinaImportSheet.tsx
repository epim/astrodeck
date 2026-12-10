// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// NinaImportSheet.tsx -- IMPORT NINA SEQUENCE: a NINA Advanced Sequencer file
// as a flow, reviewed before it is saved (#766, docs/flows/nina-import.md).
//
// THE SERVER DOES THE TRANSLATION. This file picks the file, sends its text and
// shows what comes back; the mapping, the angle and every warning's wording are
// `server/astrodeck/flows/nina_import.py`'s, so there is one translation and
// none in TypeScript.
//
// A DRAFT, NOT A SAVE. The server stores nothing on import. The sheet lists
// what did not carry over, the ones that need a look (WARN) before the ones the
// run does anyway (NOTE), and SAVE FLOW posts the draft through the ordinary
// `POST /api/flows`, which applies the save rules and runs the doctor, then opens
// the flow in the editor. CANCEL leaves nothing behind.
import { useMemo, useRef, type CSSProperties, type RefObject } from "react";
import { Overlay } from "../Overlay";
import { HonestButton } from "../ui";
import type { NinaImportResult } from "../../lib/flowsApi";
import {
  NINA_IMPORT_FAILED, NINA_IMPORT_LABEL, NINA_SAVE_FAILED, orderWarnings,
  reviewHeading, ninaTypeName, useNinaImport,
} from "../../lib/ninaImport";

// The logic lives in lib/ninaImport.ts (the #/next library shares it); the
// names stay importable from here.
export {
  NINA_IMPORT_FAILED, NINA_IMPORT_LABEL, NINA_SAVE_FAILED, ninaTypeName,
  orderWarnings, reviewHeading, useNinaImport,
};

interface SheetProps {
  result: NinaImportResult | null;
  fileName: string;
  saving: boolean;
  /** Why SAVE FLOW is blocked, or null. */
  saveReason: string | null;
  onSave: () => void;
  onCancel: () => void;
  onExplain: (reason: string) => void;
}

/** The review sheet. Presentational: it holds no state of its own, so the
 *  test can render it with any result. */
export function NinaImportSheet(p: SheetProps) {
  const { result } = p;
  const rows = useMemo(() => (result ? orderWarnings(result.warnings) : []),
    [result]);
  return (
    <Overlay
      open={result !== null}
      variant="center"
      label="Import NINA sequence"
      onClose={p.onCancel}
      surfaceStyle={{ "--ov-max-h-frac": "0.9", "--ov-max-h-gap": "0px" } as CSSProperties}
      head={(
        <header data-nina-import
          className="flex items-center justify-between gap-3 px-[18px] py-[13px]">
          <span className="font-display font-semibold text-[11px] tracking-[0.22em]">
            {NINA_IMPORT_LABEL}
          </span>
          <button type="button" aria-label="Close the import sheet" onClick={p.onCancel}
            className="flex-none min-w-[40px] min-h-[34px] rounded-lg border border-line2
              bg-transparent text-dim hover:text-accent hover:border-accent
              transition-colors cursor-pointer">
            <span aria-hidden>{"\u2715"}</span>
          </button>
        </header>
      )}
      foot={(
        <footer className="flex flex-wrap gap-2.5 px-[18px] py-[13px]">
          <HonestButton reason={p.saveReason} onClick={p.onSave} onExplain={p.onExplain}
            className="flex-1 min-w-[110px] min-h-[46px] rounded-[10px] border border-accent2
              bg-accent-fill text-accent font-display font-semibold text-[12px]
              tracking-[0.14em] cursor-pointer hover:border-accent">
            {p.saving ? "SAVING" : "SAVE FLOW"}
          </HonestButton>
          <button type="button" onClick={p.onCancel} data-nina-cancel
            className="flex-none min-h-[46px] px-4 rounded-[10px] border border-line2
              bg-transparent text-dim font-display font-semibold text-[12px]
              tracking-[0.14em] cursor-pointer hover:border-accent hover:text-accent">
            CANCEL
          </button>
        </footer>
      )}
    >
      {result && (
        <div className="px-[18px] py-3 flex flex-col gap-3">
          <div>
            <div className="font-display font-semibold text-[13px]" data-nina-name>
              {result.flow.name}
            </div>
            <div className="font-mono text-[10.5px] text-faint mt-0.5">{p.fileName}</div>
            {result.summary.lines.map((line) => (
              <p key={line} className="mt-1 text-[12px] text-dim">{line}</p>
            ))}
          </div>
          <h3 data-nina-heading
            className="font-display font-semibold text-[9.5px] tracking-[0.18em] text-dim">
            {reviewHeading(result)}
          </h3>
          <ul className="flex flex-col gap-2" data-nina-warnings>
            {rows.map((w, i) => (
              <li key={`${w.code}-${w.type}-${i}`} data-nina-level={w.level}
                className="rounded-lg border border-line2 px-3 py-2 text-[12px]">
                <div className="flex flex-wrap items-baseline gap-x-2 font-mono text-[10px]">
                  <span className={w.level === "warn" ? "text-warn" : "text-faint"}>
                    {w.level === "warn" ? "WARN" : "NOTE"}
                  </span>
                  {w.type && <span className="text-dim">{ninaTypeName(w.type)}</span>}
                  {w.path && <span className="text-faint">{w.path}</span>}
                </div>
                <p className="mt-0.5 text-ink">{w.text}</p>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Overlay>
  );
}

/** The file picker, hidden; `open` presses it. Shared so both libraries read
 *  one file the same way (`.json`, one file, reset so the same file can be
 *  chosen again). */
export function NinaFileInput(
  { inputRef, onFile }: { inputRef: RefObject<HTMLInputElement>; onFile: (f: File) => void },
) {
  return (
    <input ref={inputRef} type="file" accept=".json,application/json" hidden tabIndex={-1}
      aria-label="NINA sequence file to import" data-nina-file
      onChange={(e) => {
        const file = e.target.files?.[0];
        e.target.value = "";
        if (file) onFile(file);
      }} />
  );
}

/** The classic library's IMPORT NINA SEQUENCE control: the button, the file
 *  picker and the review sheet. */
export default function NinaImport({ className }: { className: string }) {
  const n = useNinaImport();
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <HonestButton reason={n.importReason} onExplain={n.explain} className={className}
        onClick={() => input.current?.click()}>
        {NINA_IMPORT_LABEL}
      </HonestButton>
      <NinaFileInput inputRef={input} onFile={(f) => { void n.pick(f); }} />
      <NinaImportSheet result={n.result} fileName={n.fileName} saving={n.saving}
        saveReason={n.saveReason} onSave={() => { void n.save(); }} onCancel={n.cancel}
        onExplain={n.explain} />
    </>
  );
}
