// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// lib/polarStale.ts - how old the polar error on screen is, as words (#1474's
// sibling finding: the native engine publishes `stale_age_s` with every
// `stale_updates` count).
//
// The number on a polar panel is greyed while `stale_updates` is above zero, and
// this is the line that says HOW stale: the seconds since the reading it shows
// was solved. Null while the engine published no age (a reading with no
// timestamp), in which case only the grey and the warning say it.

/** "42 s old", "3 min old", or null when no age was published. */
export function staleAgeLabel(ageS: number | null | undefined): string | null {
  if (ageS == null || !Number.isFinite(ageS) || ageS < 0) return null;
  const s = Math.round(ageS);
  if (s < 120) return `${s} s old`;
  return `${Math.round(s / 60)} min old`;
}
