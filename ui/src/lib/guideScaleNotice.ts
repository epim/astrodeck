// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// guideScaleNotice.ts - the sentence that says a guide RMS number cannot be
// judged in arcseconds, and where it is shown (#1284).
//
// `config.guide_scale` is built on the server from the optics that run (the
// active profile's block, else the global one), so the sentence says "No guide
// scale is set" and never "the profile has none": the pair lives in whichever
// layer is effective. It is the only fact the console has before a night; the
// guider itself is the better witness once it is connected, so a guider that
// is reporting arcsec silences the notice.
//
// TWO PLACES, TWO TRUTHS, each pinned to what the engine does:
//   "rule"   the Flows condition `Guide RMS above`: its value is the frame's
//            arcsec figure, which a pixel guider never has, so the rule never
//            fires (`engine._frame_guide_rms`, `GuideVerdict.figure`).
//   "reject" the frame reject ("Reject above"): a pixel guider is judged through
//            the 0.1 arcsec-per-pixel floor, so only a runaway over ten times the
//            ceiling in pixels rejects; every other frame is kept and the ledger
//            records it as within the ceiling (`policy.guide_rms_floor_arcsec`,
//            `GuideVerdict.word`; the word is #1373). A server test pins both.
import type { GuideScale } from "../types";

export type GuideScaleNoticeKind = "rule" | "reject";

/** The pixel floor, arcsec per pixel (`policy.MIN_GUIDE_SCALE_ARCSEC_PX`). */
export const GUIDE_PIXEL_FLOOR_ARCSEC_PX = 0.1;

const NAMES: Record<GuideScale["missing"][number], string> = {
  guide_focal_length_mm: "guide scope focal length",
  guide_pixel_size_um: "guide camera pixel size",
};

/** What to set, from the readout's `missing`, in the order the form reads. */
export function missingPhrase(missing: GuideScale["missing"]): string {
  return `the ${missing.map((k) => NAMES[k]).join(" and ")}`;
}

/** The notice for `kind`, or null when it must not show. `scale` is
 *  `config.guide_scale` (undefined until the server sends it: nothing is known,
 *  so nothing is said), `liveArcsec` is `guideStats.is_arcsec` of a connected
 *  guider, and `ceiling` is the reject ceiling in arcsec ("reject" only; 0 or
 *  unset means the reject is off and there is nothing to warn about). */
export function guideScaleNotice(
  kind: GuideScaleNoticeKind,
  scale: GuideScale | undefined | null,
  liveArcsec: boolean | undefined,
  ceiling?: number,
): string | null {
  if (!scale || scale.known || !scale.applies) return null;
  if (liveArcsec === true) return null;
  const action = `Set ${missingPhrase(scale.missing)} in Settings > Optics.`;
  if (kind === "rule") {
    return `No guide scale is set. If the guider reports pixels, this rule never fires. ${action}`;
  }
  if (!(typeof ceiling === "number" && ceiling > 0)) return null;
  const runaway = Math.round((ceiling / GUIDE_PIXEL_FLOOR_ARCSEC_PX) * 1000) / 1000;
  return (
    `No guide scale is set. If the guider reports pixels, this only rejects a `
    + `runaway over ${runaway} px, and every other frame is kept and recorded as `
    + `within the ceiling. ${action}`
  );
}

/** Why a guide panel's numbers are pixels, from `config.guide_scale`, in words
 *  that name what is missing instead of assuming it is the focal length. The
 *  guider is reporting pixels when this is asked, so `known` here means the
 *  optics hold a pair the guider still could not use (the guide log says why). */
export function pixelsExplanation(scale: GuideScale | undefined | null): string {
  const lead = "RMS is in guide-camera pixels, not arcsec:";
  if (!scale) return `${lead} no pixel scale is known.`;
  if (!scale.applies) return `${lead} the NINA guider reported no pixel scale. Set it in NINA.`;
  if (scale.known) {
    return `${lead} the guider reported no scale and could not use the guide optics in Settings > Optics. The guide log says why.`;
  }
  const verb = scale.missing.length > 1 ? "are" : "is";
  return `${lead} ${missingPhrase(scale.missing)} ${verb} not set.`;
}
