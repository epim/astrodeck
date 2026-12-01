// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// guideScaleNotice.test.ts - pure tests for lib/guideScaleNotice.ts (#1284):
// the exact sentences and the rule for showing them.
//
//   Run:  npx tsx src/lib/__tests__/guideScaleNotice.test.ts   (from ui/)
//
// NAMED MUTANTS (each shown red): the `known` check removed (the notice shows
// for a known scale); the live-arcsec check removed; the runaway figure not
// ten times the ceiling.
import { guideScaleNotice, missingPhrase, pixelsExplanation } from "../guideScaleNotice";
import type { GuideScale } from "../../types";

let passed = 0;
let failed = 0;
const failures: string[] = [];
function test(name: string, fn: () => void): void {
  try { fn(); passed++; } catch (e) { failed++; failures.push(`x ${name}: ${(e as Error).message}`); }
}
function eq<T>(got: T, want: T, msg: string): void {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    throw new Error(`${msg}: expected ${JSON.stringify(want)}, got ${JSON.stringify(got)}`);
  }
}

const BOTH: GuideScale = { known: false, missing: ["guide_focal_length_mm", "guide_pixel_size_um"], applies: true };
const PX: GuideScale = { known: false, missing: ["guide_pixel_size_um"], applies: true };
const FL: GuideScale = { known: false, missing: ["guide_focal_length_mm"], applies: true };

test("what is missing is named in the form's order", () => {
  eq(missingPhrase(BOTH.missing), "the guide scope focal length and guide camera pixel size", "both");
  eq(missingPhrase(PX.missing), "the guide camera pixel size", "pixel size");
  eq(missingPhrase(FL.missing), "the guide scope focal length", "focal length");
});

test("the rule's sentence", () => {
  eq(guideScaleNotice("rule", BOTH, undefined),
    "No guide scale is set. If the guider reports pixels, this rule never fires. "
    + "Set the guide scope focal length and guide camera pixel size in Settings > Optics.", "both");
  eq(guideScaleNotice("rule", PX, false),
    "No guide scale is set. If the guider reports pixels, this rule never fires. "
    + "Set the guide camera pixel size in Settings > Optics.", "pixel size");
});

test("the reject's sentence says what the engine does: a runaway over ten times the ceiling, the rest kept", () => {
  eq(guideScaleNotice("reject", FL, undefined, 5),
    "No guide scale is set. If the guider reports pixels, this only rejects a runaway over 50 px, "
    + "and every other frame is kept and recorded as within the ceiling. "
    + "Set the guide scope focal length in Settings > Optics.", "5 arcsec");
  eq(guideScaleNotice("reject", FL, undefined, 1.2)?.includes("over 12 px"), true, "1.2 arcsec");
  eq(guideScaleNotice("reject", FL, undefined, 0.35)?.includes("over 3.5 px"), true, "0.35 arcsec");
});

test("nothing is said when it must not be", () => {
  eq(guideScaleNotice("rule", undefined, undefined), null, "no readout");
  eq(guideScaleNotice("rule", null, undefined), null, "null readout");
  eq(guideScaleNotice("rule", { known: true, missing: [], applies: true }, undefined), null, "known");
  eq(guideScaleNotice("rule", { ...BOTH, applies: false }, undefined), null, "NINA");
  eq(guideScaleNotice("rule", BOTH, true), null, "a live guider reporting arcsec");
  eq(guideScaleNotice("reject", BOTH, undefined, 0), null, "reject off");
  eq(guideScaleNotice("reject", BOTH, undefined, undefined), null, "ceiling unknown");
});

test("the pixels note names what is missing and never assumes the focal length", () => {
  eq(pixelsExplanation(PX),
    "RMS is in guide-camera pixels, not arcsec: the guide camera pixel size is not set.", "pixel size");
  eq(pixelsExplanation(BOTH),
    "RMS is in guide-camera pixels, not arcsec: the guide scope focal length and guide camera pixel size are not set.", "both");
  eq(pixelsExplanation(undefined), "RMS is in guide-camera pixels, not arcsec: no pixel scale is known.", "unknown");
  eq(pixelsExplanation({ ...BOTH, applies: false }).includes("NINA"), true, "NINA");
  eq(pixelsExplanation({ known: true, missing: [], applies: true }).includes("could not use"), true, "known but unused");
});

const total = passed + failed;
console.log(`guideScaleNotice.test: ${passed}/${total} passed`);
for (const f of failures) console.log("  " + f);
if (failed) (globalThis as any).process.exitCode = 1;
export const result = { passed, failed, total };
export default result;
