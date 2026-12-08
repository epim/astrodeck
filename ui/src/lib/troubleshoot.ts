// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// troubleshoot.ts - the pure failure→{cause,fix,topic} map (NOV-9) and the
// browsable symptom→guide content behind the in-app Help view. Both are pure,
// data-only, tsx-testable: no React, no store, no I/O. diagnoseFailure() turns a
// raw error string (a sequence detail or a log message) into a plain cause +
// first fix + an in-app topic anchor; TROUBLESHOOTING is the reference content
// the Help view renders and that a diagnosis's topic deep-links into.
import type { LogLine, TroubleshootTopic } from "../types";

export interface Diagnosis {
  /** Short sentence-case headline, e.g. "Plate-solve failed". */
  title: string;
  /** Plain-language most-likely cause (one sentence). */
  cause: string;
  /** The first concrete thing to try (one sentence). Empty when there is
   *  nothing to fix - a run the operator stopped on purpose is not a fault. */
  fix: string;
  /** In-app Help topic to deep-link to, or null when there's no dedicated guide. */
  topic: TroubleshootTopic | null;
  /** True when the run ended because the OPERATOR ended it (hold-to-abort).
   *  Consumers must not dress this as a failure: no red alarm, no advisory,
   *  no Help deep-link, no log excerpt hunting for a cause that never was. */
  userInitiated?: boolean;
}

interface Rule { needles: string[]; diag: Diagnosis; }

// COPY RULE for every `fix` and every `steps` entry below: name the ACTION or
// the DEVICE, never a screen. This module is rendered by BOTH front-ends - the
// classic Help view and the new Help sheet - and the new one has no Guide page,
// no Mount page, no Capture page and no Equipment page; those are sheets under
// a Rig hub now. A fix step that sends the user to a screen that does not exist
// is worse than one that names no screen at all, and the step reads fine
// without it: "re-run the guide calibration" is the instruction either way.



// Ordered most-specific first; the first rule whose needles ALL match wins.
const RULES: readonly Rule[] = [
  { needles: ["plate", "solve"], diag: {
      title: "Plate-solve failed",
      cause: "The frame didn't have enough recognisable stars to match the sky - usually soft focus, too short an exposure, or cloud.",
      fix: "Refocus, raise the exposure a little and try again; if it still fails, solve manually from a bright named star.",
      topic: "wont-solve" } },
  { needles: ["cool"], diag: {
      title: "Cooler didn't reach target",
      cause: "The set-point may be colder than the cooler can hold tonight, or the camera isn't getting enough power.",
      fix: "Raise the target a few degrees (aim ~25-30°C below ambient) and give the camera its own 12V supply.",
      topic: "cooler-stuck" } },
  { needles: ["guid"], diag: {
      title: "Guiding failed",
      cause: "The guide star was lost - cloud, a cable snag, or a mount lurch pushed it off the guide sensor.",
      fix: "Pick a brighter, more central guide star, then re-run the guide calibration if the mount has slewed since the last one.",
      topic: "guiding-lost" } },
  { needles: ["camera"], diag: {
      title: "Camera isn't responding",
      cause: "The imaging camera dropped its USB connection - often a marginal cable, a hub power dip, or the driver crashing.",
      fix: "Re-seat the camera USB cable (a powered hub helps), then reconnect the camera.",
      topic: "camera-offline" } },
  { needles: ["slew"], diag: {
      title: "Mount move failed",
      cause: "The slew didn't complete - the mount may be parked, past a limit, or lost communication mid-move.",
      fix: "Unpark the mount and confirm it is tracking, then retry the slew.",
      topic: "mount-move-failed" } },
  { needles: ["mount"], diag: {
      title: "Mount move failed",
      cause: "The mount refused or couldn't finish a move - it may be parked, past a limit, or not tracking.",
      fix: "Unpark the mount and confirm it is tracking, then retry the move.",
      topic: "mount-move-failed" } },
  { needles: ["focus"], diag: {
      title: "Autofocus failed",
      cause: "The routine couldn't fit a V-curve - too few stars, the step size too large, or the focuser slipping.",
      fix: "Start from roughly-good focus, lower the step size and re-run on a star-rich field.",
      topic: "autofocus-failed" } },
  { needles: ["nina"], diag: {
      title: "NINA reported an error",
      cause: "The NINA bridge returned an error - the imaging PC, a device driver, or the sequence in NINA hit a problem.",
      fix: "Open NINA on the imaging PC, clear the error there, then resume.",
      topic: "nina-error" } },
];

const GENERIC: Diagnosis = {
  title: "The run stopped",
  cause: "Something interrupted the sequence and it couldn't continue.",
  fix: "Open the event log for the exact message, then retry once the cause is clear.",
  topic: null,
};

// ------------------------------------------------------- user abort (UX #23)
// A run the operator deliberately held ABORT to stop is NOT a fault, and the
// generic "Something interrupted the sequence and it couldn't continue - open
// the event log for the exact message" sent a mono shooter hunting a
// non-existent failure at 3am. The engine gives us enough to tell the two
// apart WITHOUT guessing:
//   * user abort   -> state "aborted", detail exactly "sequence aborted"
//                     (SequenceEngine.abort)
//   * unsafe abort -> state "aborted", detail = the safety message (SafetyAbort)
//   * failure      -> state "error", detail = the exception text
// The test is deliberately conservative: anything that does not match this
// exact shape falls through to the normal keyword diagnosis, so a real fault
// can never be mislabelled "you stopped it".
//
// `detail` is the discriminator and `end_reason` deliberately is NOT. When this
// was written the engine merged state (`self.state = {**self.state, **kw}`) and
// never cleared `end_reason` at run start, so an "unsafe" left behind by an
// EARLIER run was still sitting on the next run's deliberate abort, and vetoing
// on it put the invented-fault copy straight back. The engine now drops
// `end_reason` (and `end_cause`) on every non-terminal publish, so that
// failure is closed at its source; the exact-text test is kept because it is
// the shape every older server speaks. Every terminal path rewrites `detail`,
// and all five callers of SequenceEngine.abort() (POST /api/sequence/abort,
// POST /api/disconnect, POST /api/connect/rig forced, and forced profile
// apply/activate) are explicit operator actions, so "sequence aborted" means a
// human stopped this run. A stop that names its own cause (a disconnect, a
// forced connect, a forced profile apply or activate, #1357) is still
// `userInitiated` and reads "The run was stopped", with the stored words.
const USER_ABORT_DETAIL = "sequence aborted";

/** The engine's default `end_cause` for an operator's STOP
 *  (`engine.py` `_CAUSE_OPERATOR`; held to it by
 *  server/tests/test_1357_cause_on_the_remaining_surfaces.py). The one
 *  definition in `ui/src`. */
export const OPERATOR_STOP_CAUSE = "stopped on an operator's request";

export interface FailureContext {
  /** Terminal sequence state (`SequenceState.state`). */
  state?: string;
  /** Frames captured / planned - "You stopped the run at 15/18 frames". */
  framesDone?: number;
  framesTotal?: number;
  /** What ended the run, in the engine's own words (`SequenceState.end_cause`,
   *  #1313). Present, it is the cause the card states; absent (a server older
   *  than the field, a run whose message was empty), the diagnosis is the one
   *  it always was, the event-log advice of the generic case included. */
  endCause?: string | null;
}

/** The engine's words as a sentence: first letter up, a full stop on the end. */
function endCauseSentence(words: string): string {
  const t = words.trim();
  return t.charAt(0).toUpperCase() + t.slice(1) + (/[.!?]$/.test(t) ? "" : ".");
}

function stopCard(title: string, cause: string): Diagnosis { return { title, cause, fix: "", topic: null, userInitiated: true }; }

function userAbortDiagnosis(ctx: FailureContext): Diagnosis {
  const { framesDone, framesTotal } = ctx;
  const at =
    framesDone != null && framesTotal != null && framesTotal > 0
      ? ` at ${framesDone}/${framesTotal} frames`
      : framesDone != null
        ? ` after ${framesDone} frames`
        : "";
  const named = (ctx.endCause ?? "").trim();
  if (named !== "" && named !== OPERATOR_STOP_CAUSE) {
    return stopCard("The run was stopped", `${endCauseSentence(named)} The run ended${at}. Nothing failed - the frames already captured are saved.`);
  }
  return stopCard("You stopped the run", `You aborted the run${at}. Nothing failed - the frames already captured are saved.`);
}

/** True when this terminal state is the operator's own hold-to-abort. Pure. */
export function isUserAbort(raw: string | undefined, ctx?: FailureContext): boolean {
  if (!ctx || ctx.state !== "aborted") return false;
  return (raw ?? "").trim().toLowerCase() === USER_ABORT_DETAIL;
}

/**
 * Map a raw error string (a sequence `detail` or a log message) to a plain
 * cause + first fix + in-app topic. Case-insensitive; first matching rule wins;
 * unknown/empty input returns a safe generic diagnosis. Never throws.
 *
 * Pass `ctx` (the terminal state + frame counts) when you have it: it is the
 * only way to tell a deliberate abort from a fault, and without it a user abort
 * reads as an unexplained failure (UX #23).
 */
export function diagnoseFailure(raw: string | undefined, ctx?: FailureContext): Diagnosis {
  if (isUserAbort(raw, ctx)) return userAbortDiagnosis(ctx!);
  const known = ctx?.endCause?.trim() ?? "";
  const text = ((raw ?? "").trim() ? raw! : known).toLowerCase();
  const rule = text.trim()
    ? RULES.find((r) => r.needles.every((n) => text.includes(n)))
    : undefined;
  // The engine said what ended the run: say it, and keep a rule's first fix and
  // Help link only when one matches. The rule's guess at the cause is dropped
  // (it would sit beside the fact), and nothing sends the operator to the log
  // for a message the card already holds.
  if (known) {
    return {
      title: rule?.diag.title ?? GENERIC.title,
      cause: endCauseSentence(known),
      fix: rule?.diag.fix ?? "",
      topic: rule?.diag.topic ?? null,
    };
  }
  return rule ? rule.diag : GENERIC;
}

/**
 * The error/warning log lines that belong to THIS run - `ts >= startedAtS`
 * (UX #23). The unfiltered tail quoted lines from a DIFFERENT run ten minutes
 * earlier inside the failure card, inventing a second weather event that never
 * happened; a card that fabricates history is worse than a card with no
 * excerpt. So when the run's start instant is unknown (`null` - e.g. the page
 * was opened after the run had already ended, so nothing can be attributed)
 * this returns nothing at all rather than an unattributable tail.
 *
 * `ts` is epoch SECONDS on both sides. Pure; never throws.
 */
export function runFailureLog(
  logs: readonly LogLine[] | undefined,
  startedAtS: number | null | undefined,
  limit = 5,
): LogLine[] {
  if (startedAtS == null || !logs?.length) return [];
  return logs
    .filter((l) =>
      (l.data.level === "error" || l.data.level === "warning") && l.ts >= startedAtS)
    .slice(-limit);
}

/**
 * ``lines`` without the ones that only say ``endCause`` again: the run's own
 * "sequence stopped (unsafe): <words>" line is the cause the card already
 * states above the excerpt. Other lines of the run (earlier warnings) stay.
 * Matches the words, and the words without a leading "ClassName: ". Pure.
 */
export function withoutCause(
  lines: readonly LogLine[],
  endCause: string | null | undefined,
): LogLine[] {
  const words = (endCause ?? "").trim();
  if (!words) return [...lines];
  const bare = words.replace(/^\w+: /, "");
  return lines.filter((l) => {
    const m = String(l.data.message ?? "");
    return !m.includes(words) && !m.includes(bare);
  });
}

export interface TroubleshootEntry {
  topic: TroubleshootTopic;
  /** The symptom in the operator's own words - the page heading. */
  symptom: string;
  /** A short plain-language explanation of what's going on. */
  cause: string;
  /** Ordered things to try, most-likely-first. */
  steps: readonly string[];
  /** Optional HELP glossary keys to cross-link ("learn the terms"). */
  seeAlso?: readonly string[];
}

export const TROUBLESHOOTING: readonly TroubleshootEntry[] = [
  { topic: "black-frame", symptom: "My image is completely black",
    cause: "The sensor isn't seeing light, or the display stretch is hiding what little there is.",
    steps: [
      "Take the lens/dust cap off and open the flat panel or focuser cover.",
      "Turn on Auto-stretch in the preview - a faint sky often looks black un-stretched.",
      "Raise the exposure (try 2-5s for framing) and set gain to a mid value.",
      "Confirm the camera is actually taking frames, not just connected - start a loop and check the preview.",
    ], seeAlso: ["gain", "exposure"] },
  { topic: "star-trails", symptom: "Stars are streaks or short lines",
    cause: "The sky moved during the exposure - the mount wasn't tracking, wasn't guiding, or was bumped.",
    steps: [
      "Confirm the mount is tracking and not parked - unpark it if it is.",
      "Turn on guiding for exposures longer than ~20-30s.",
      "Check polar alignment - poor alignment trails stars slowly even while tracking.",
      "Shorten the sub-exposure and take more frames if guiding isn't available.",
    ], seeAlso: ["guiding", "meridianFlip"] },
  { topic: "elongated-stars", symptom: "Stars look like small eggs, not round",
    cause: "Slight drift, tilt, or flexure during the sub - less severe than full trails.",
    steps: [
      "Recalibrate and tune guiding; check for a cable dragging on the mount.",
      "Reduce sub-exposure length until stars round up, then add more subs.",
      "If only the corners are elongated, check the camera is square to the focuser (tilt).",
    ], seeAlso: ["guiding", "hfr"] },
  { topic: "wont-solve", symptom: "Plate-solving keeps failing",
    cause: "The solver can't find enough stars to match - usually focus, exposure, or cloud.",
    steps: [
      "Refocus until stars are tight (watch HFR).",
      "Raise the solve exposure so more stars register.",
      "Make sure the entered focal length / pixel scale is roughly right.",
      "Wait out passing cloud, or solve manually from a bright named star.",
    ], seeAlso: ["plateSolve", "hfr"] },
  { topic: "camera-offline", symptom: "The camera keeps disconnecting",
    cause: "USB dropouts - a marginal cable, an unpowered hub, or a dip on the camera's 12V.",
    steps: [
      "Re-seat both ends of the camera USB cable.",
      "Use a powered USB hub, or a shorter / better-shielded cable.",
      "Give a cooled camera its own 12V supply - don't share a marginal rail.",
      "Reconnect the camera, and re-run the connection once the cable is sound.",
    ] },
  { topic: "guiding-lost", symptom: "Guiding drops out or the star is lost",
    cause: "The guide star disappeared - cloud, a cable snag, or a mount lurch pushed it off the sensor.",
    steps: [
      "Pick a brighter, more central guide star.",
      "Check for cables snagging as the mount tracks.",
      "Re-run guide calibration after any slew or meridian flip.",
    ], seeAlso: ["guiding"] },
  { topic: "cooler-stuck", symptom: "The cooler won't reach the set temperature",
    cause: "The target is colder than the cooler can hold tonight, or it's power-starved.",
    steps: [
      "Set the target ~25-30°C below the current ambient, not a fixed cold number.",
      "Give the camera a dedicated 12V supply rated for the cooler's draw.",
      "Let it settle a few minutes - the cooler ramps slowly to protect the sensor.",
    ], seeAlso: ["coolTo"] },
  { topic: "mount-move-failed", symptom: "The mount won't slew or a move failed",
    cause: "The mount is parked, past a limit, or lost communication mid-slew.",
    steps: [
      "Unpark the mount and confirm it's tracking.",
      "Check the mount's USB/serial connection, then reconnect the mount.",
      "Clear any limit or safety stop before retrying the slew.",
    ] },
  { topic: "autofocus-failed", symptom: "Autofocus can't find focus",
    cause: "The routine couldn't fit a clean V-curve - too few stars, wrong step size, or a slipping focuser.",
    steps: [
      "Start from roughly-good manual focus so the V-curve is in range.",
      "Lower the focuser step size for a finer search.",
      "Run on a star-rich field, away from the darkest patches of sky.",
    ], seeAlso: ["stepSize", "hfr"] },
  { topic: "nina-error", symptom: "NINA reported an error",
    cause: "The NINA bridge hit a problem on the imaging PC - a device driver or its own sequence.",
    steps: [
      "Open NINA on the imaging PC and read the error there.",
      "Reconnect the affected device in NINA, then resume.",
      "If NINA is unreachable, check the host and port configured for the NINA driver.",
    ] },
];

/** Look up the full guide entry for a topic (or undefined). Pure. */
export function getTroubleshootEntry(
  topic: TroubleshootTopic | null | undefined,
): TroubleshootEntry | undefined {
  return topic ? TROUBLESHOOTING.find((e) => e.topic === topic) : undefined;
}
