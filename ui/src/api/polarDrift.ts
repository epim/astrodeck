// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// polarDrift.ts - the DRIFT method of polar alignment (#1449), shared by the
// classic Align screen and the `#/next` Polar sheet.
//
// For a mount that cannot turn its RA axis on its own, so three-point alignment
// has no clean arc to fit. The server points the mount at two fields, holds
// still while it tracks, solves each field twice and reads the polar axis off
// the drift. The answer is WORDS and a coarse size per axis, written by the
// server (`polar/drift_method.py`); this file carries them and the copy around
// them, and never works a direction out for itself.
import { api } from "../api";
import type { PolarDrift } from "../types";

/** The hold between a field's two solves. A minute reads a big error, a quarter
 *  of an hour a small one; three minutes is the default the server also uses. */
export const DRIFT_HOLDS: ReadonlyArray<{ seconds: number; label: string }> = [
  { seconds: 120, label: "2 minutes" },
  { seconds: 180, label: "3 minutes" },
  { seconds: 300, label: "5 minutes" },
  { seconds: 480, label: "8 minutes" },
];
export const DEFAULT_DRIFT_HOLD_S = 180;

export const startPolarDrift = (seconds: number): Promise<{ started: boolean; method: string; seconds: number }> =>
  api.post("/api/polar/drift/start", { seconds });

/** The whole run is about two holds plus two gotos and four solves. */
export const driftTotalMinutes = (holdSeconds: number): number =>
  Math.round((2 * holdSeconds + 240) / 60);

export const DRIFT_TITLE = "Drift method";

export const driftIntro = (holdSeconds: number): string =>
  "For a mount that cannot turn its RA axis alone, where the three-point run "
  + "gives no number. The mount points at two fields, holds still while it "
  + "tracks, and reads the polar axis from how each field drifts. About "
  + `${driftTotalMinutes(holdSeconds)} minutes, and coarse: it reads to about `
  + "a quarter of a degree. Stop guiding first, and leave the mount alone.";

/** A polar event that belongs to a drift run: its error numbers mean nothing. */
export const isDriftRun = (p: { method?: string | null }): boolean => p.method === "drift";

/** The finished answer, or null while there is none. */
export function driftAnswer(
  p: { state: string; method?: string | null; drift?: PolarDrift | null },
): PolarDrift | null {
  if (!isDriftRun(p) || p.state !== "done") return null;
  const d = p.drift;
  return d && d.stage === "done" && d.az && d.alt ? d : null;
}
