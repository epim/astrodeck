// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// planFile.ts — plan-library import-file parsing (sessions spec §7). The
// server does the real schema validation (POST /api/plans/import → 422 with
// version_too_new/invalid codes); this only guards the obvious non-files so
// the user gets an instant, friendly error without a round-trip.
export function parsePlanFile(text: string): Record<string, unknown> {
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    throw new Error("not a JSON file");
  }
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error("not an AstroDeck plan file");
  }
  return raw as Record<string, unknown>;
}

/** What the plan door says to a NINA Advanced Sequencer file (#766). A NINA
 *  sequence becomes a flow, not a plan, and there is one translation, in
 *  Flows, so this door names it rather than failing with "not an AstroDeck
 *  plan file". */
export const NINA_FILE_POINTER =
  "This is a NINA sequence file, which imports as a flow. Open Flows and "
  + "choose IMPORT NINA SEQUENCE.";

/** Is this parsed file a NINA sequencer container (a whole sequence, a saved
 *  target or a template)? Read from the root `$type` the way the server reads
 *  it, never from the file name. */
export function isNinaSequence(raw: Record<string, unknown>): boolean {
  const t = raw["$type"];
  return typeof t === "string"
    && t.split(",")[0].trim().startsWith("NINA.Sequencer.Container.");
}

/** The filename GET /api/plans/{id}/export sends as Content-Disposition
 *  (server: `app.py::export_plan`) — mirrored here ONLY so the export toast
 *  (R2-PLN-03) can name the actual downloaded file; the server's sanitizing
 *  is canonical and this never rides a request. */
export function planExportFilename(name: string): string {
  const safe = Array.from(name)
    .map((c) => (/[\p{L}\p{N}_ -]/u.test(c) ? c : "_"))
    .join("")
    .trim() || "plan";
  return `${safe}.astroplan.json`;
}
