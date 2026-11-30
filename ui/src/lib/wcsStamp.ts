// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// wcsStamp.ts — the only non-render logic behind the per-frame-WCS Settings
// panel (spec §4.3). Kept pure and out of the .tsx so it is testable without a
// DOM: the panel itself is a thin shell.
import type { WcsStampConfig } from "../types";

/** The sentence both Settings surfaces say about the master option (#826, owner
 *  ruling D-I; #1311): what it is now and why. `enabled` is the value the run
 *  uses (the server reports that, not the stored one), so while the option
 *  follows the plate solver it also says which way the solver resolves it. */
export const wcsStampState = (enabled: boolean, byHand: boolean): string => {
  if (byHand) {
    return enabled
      ? "On, set by you. It stays on whether or not a plate solver is installed."
      : "Off, set by you. Photos save without sky position even if a plate solver is installed.";
  }
  return enabled
    ? "On because a plate solver is installed. Removing it turns this off."
    : "Off because no plate solver was found. Installing one turns this on by itself.";
};

/** The control that hands the option back to the solver. Shown only once the
 *  option has been changed by hand, since before that it already follows. */
export const WCS_FOLLOW_AGAIN = "Follow the plate solver again";

/** Whether the operator has chosen the option either way
 *  (`AppConfig.solve_saved_lights_by_hand`). Absent on a server that predates
 *  it, which is "not by hand". */
export const wcsChosenByHand = (
  cfg: { solve_saved_lights_by_hand?: boolean } | null | undefined,
): boolean => cfg?.solve_saved_lights_by_hand === true;

/** Every field at its server default (config.py WcsStampConfig). Used as the
 *  fallback when an old WS `hello` bootstrap predates the block. */
export const DEFAULT_WCS_STAMP: WcsStampConfig = {
  solver: "auto",
  downsample: 0,
  min_stars: 0,
  queue_max: 4,
};

/** Downsample factors the server accepts (`WCS_DOWNSAMPLE_CHOICES`). 0 = let
 *  the solver choose, which is what the feature has always done. */
export const DOWNSAMPLE_CHOICES = [0, 1, 2, 4] as const;

export const downsampleLabel = (n: number): string =>
  n === 0 ? "Auto" : `${n}x`;

/** Fill in the defaults for a config that may predate the block. */
export function wcsStampOrDefault(
  cfg: WcsStampConfig | null | undefined,
): WcsStampConfig {
  return { ...DEFAULT_WCS_STAMP, ...(cfg ?? {}) };
}

/** The honest advisory to show under the toggle, or null when there's nothing
 *  to warn about.
 *
 *  Reads the ALREADY-SERVED per-capability solve resolution (poll_status →
 *  providers.solve) rather than inventing a new endpoint. `unavailable` is
 *  precisely "no ASTAP and a real mount is connected" — the one case where
 *  turning the toggle on will quietly tag nothing, so say so. `sim` is fine
 *  (the built-in solver answers on a sim rig) and needs no warning. */
export function wcsStampAdvisory(
  solve: { kind?: string } | null | undefined,
): string | null {
  if (solve?.kind === "unavailable") {
    return (
      "ASTAP not detected — a real rig needs ASTAP installed to solve, so " +
      "frames will save without sky coordinates until you install it."
    );
  }
  return null;
}

/** One-line state summary for the panel header / collapsed disclosure. */
export function wcsStampSummary(
  enabled: boolean,
  cfg?: WcsStampConfig | null,
): string {
  if (!enabled) return "Off — frames save without sky coordinates.";
  const c = wcsStampOrDefault(cfg);
  const parts = [c.solver === "astap" ? "ASTAP" : "Auto solver"];
  if (c.downsample > 0) parts.push(`downsample ${downsampleLabel(c.downsample)}`);
  if (c.min_stars > 0) parts.push(`min ${c.min_stars} stars`);
  return `On — ${parts.join(", ")}.`;
}
