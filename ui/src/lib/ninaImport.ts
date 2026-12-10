// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// ninaImport.ts -- the logic of IMPORT NINA SEQUENCE (#766), apart from how it
// looks. The classic library's sheet (components/flows/NinaImportSheet.tsx) and
// the #/next library's inline review both use it, so the two entries order the
// warnings, send the file, and save the draft the same way. The translation is
// the server's (server/astrodeck/flows/nina_import.py); nothing here maps NINA.
import { useState } from "react";
import { accessPhrase, useCanControlCapture } from "./caps";
import { effectiveOptics } from "./effective";
import { fovFromOptics } from "./framing";
import {
  flowsApi, type NinaImportResult, type NinaOptics, type NinaWarning,
} from "./flowsApi";
import { useStore } from "../store";

export const NINA_IMPORT_LABEL = "IMPORT NINA SEQUENCE";
export const NINA_IMPORT_FAILED = "Could not import the NINA sequence";
export const NINA_SAVE_FAILED = "Could not save the imported flow";

/** The warnings in the order the sheet lists them: everything that changed or
 *  was dropped first, then the notes, each group in the file's own order. */
export function orderWarnings(warnings: readonly NinaWarning[]): NinaWarning[] {
  return [
    ...warnings.filter((w) => w.level === "warn"),
    ...warnings.filter((w) => w.level !== "warn"),
  ];
}

/** The class a warning is about, without its namespace: "CoolCamera". */
export function ninaTypeName(type: string): string {
  return type.slice(type.lastIndexOf(".") + 1);
}

/** The heading over the list: how many need a look and how many are notes. */
export function reviewHeading(result: Pick<NinaImportResult, "summary">): string {
  const { warn, note } = result.summary;
  const w = `${warn} to check`;
  const n = `${note} note${note === 1 ? "" : "s"}`;
  return `${w}, ${n}`;
}

/** Everything the IMPORT NINA SEQUENCE control does, apart from how it looks:
 *  pick a file, ask the server, hold the unsaved draft, save it. Local state:
 *  nothing about an unsaved draft belongs in the store, and closing the sheet
 *  drops it. The classic library and the #/next library both use it, so the
 *  two entries cannot drift apart. */
export function useNinaImport() {
  const canSave = useCanControlCapture();
  const flowsOpen = useStore((s) => s.flowsOpen);
  const loadLibrary = useStore((s) => s.flowsLoadLibrary);
  const enqueueToast = useStore((s) => s.enqueueToast);
  const config = useStore((s) => s.config);
  const statusOptics = useStore((s) => s.status?.optics ?? null);
  const [result, setResult] = useState<NinaImportResult | null>(null);
  const [fileName, setFileName] = useState("");
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);

  const explain = (reason: string) => enqueueToast({ level: "warning", title: reason });

  /** The rig's camera field, so an imported mosaic can say how much its panels
   *  overlap. Null when the optics are unknown: the server then says to frame
   *  the block. */
  const rigOptics = (): NinaOptics | null => {
    const optics = effectiveOptics(config, config?.optics ?? null,
      statusOptics ?? config?.optics_computed ?? null);
    const f = optics ? fovFromOptics(optics) : null;
    return f && f.fov_x_deg > 0 && f.fov_y_deg > 0
      ? { fov_x_deg: f.fov_x_deg, fov_y_deg: f.fov_y_deg, from: "the rig's camera at import" }
      : null;
  };

  const pick = async (file: File) => {
    setBusy(true);
    try {
      const text = await file.text();
      const got = await flowsApi.importNina(text, rigOptics());
      setFileName(file.name);
      setResult(got);
    } catch (e) {
      enqueueToast({
        level: "error", title: NINA_IMPORT_FAILED,
        detail: e instanceof Error ? e.message : String(e),
      });
    } finally {
      setBusy(false);
    }
  };

  const cancel = () => { if (!saving) setResult(null); };

  const save = async () => {
    if (!result) return;
    setSaving(true);
    try {
      const rec = (await flowsApi.create(result.flow)) as { id?: string };
      if (!rec?.id) throw new Error("the server returned a flow with no id");
      setResult(null);
      await loadLibrary({ retry: false });
      await flowsOpen(rec.id);
    } catch (e) {
      enqueueToast({
        level: "error", title: NINA_SAVE_FAILED,
        detail: e instanceof Error ? e.message : String(e),
      });
    } finally {
      setSaving(false);
    }
  };

  const importReason = !canSave
    ? `Importing a flow needs ${accessPhrase("control.capture")}.`
    : busy ? "Reading the file. One moment." : null;
  const saveReason = !canSave
    ? `Saving a flow needs ${accessPhrase("control.capture")}.`
    : saving ? "Already saving the flow. One moment." : null;

  return { result, fileName, saving, importReason, saveReason, explain, pick, save, cancel };
}
