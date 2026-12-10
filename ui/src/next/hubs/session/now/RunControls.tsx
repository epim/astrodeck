// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// RunControls.tsx - FILES, SAVE STACK, PAUSE/RESUME, STOP.
//
// FOUR THINGS HERE ARE SCAR TISSUE AND MUST NOT BE SIMPLIFIED AWAY.
//
// 1. THE LOCK IS THE CAPABILITY, NOT THE LINK. `lib/gate.ts` refuses everything
//    while `wsPhase !== "up"` - which is correct for a control that starts work
//    and exactly wrong for the one that STOPS it. Abort exists for the night
//    where the link is bad. So PAUSE and STOP are gated on `control.mount`
//    alone, and they post over a plain fetch (`sendControl`) rather than
//    anything that rides the socket.
//
// 2. A TIMED-OUT ABORT IS NOT A FAILED ABORT. `/api/sequence/abort` awaits the
//    whole wind-down - abort the exposure, stop the guider, finalize the report,
//    drain the thumbnails - which is minutes against a client budget of seconds.
//    The engine's next state frame is the answer; the request's promise never
//    was.
//
// 3. THE ABORT GUARD IS TWO LATCHES. A local 60 s timer covers the gap before
//    the engine's first "aborting" frame (and an old server that never sends
//    one); the server's own `aborting` state covers a teardown that outlives the
//    timer and a client that arrived mid-teardown. Either one means a teardown
//    is in flight.
//
// 4. PAUSING IS CLIENT-COMPUTED. There is no `pausing` wire state: the route
//    returns the instant the flag is set while the exposure keeps running, so
//    the difference between "pause requested" and "paused" is only visible if
//    the client works out how much shutter is left. That number is what tells
//    someone whether they may walk out to the scope.
//
// STOP IS TWO TAPS (`ActionButton`'s own arm), not a native confirm: at 3am, in
// gloves, a modal that steals focus is worse than a button that has to be meant.

import { useEffect, useRef, useState, type JSX } from "react";

import { sessionStackImageUrl } from "../../../../api/sessionStack";
import { EMPTY_SEQUENCE } from "../../../../lib/authGate";
import { accessPhrase, useCanControlMount, useCan } from "../../../../lib/caps";
import { fmtCountdown } from "../../../../lib/eta";
import { useSeq, useStore } from "../../../../store";
import { ActionButton, Bar, Mono } from "../../../ui";
import { NxIcon } from "../../../icons";
import { explainLock } from "../../../shell/explain";
import { nav } from "../../../router";
import { acceptedByFilter, tonightNightKey } from "./filters";
import { subsPhrase } from "./LiveStack";
import { sendControl } from "./sendControl";
import { useActiveSession } from "./sessionData";
import { useSessionStackStatus, useStackView } from "./stackView";
import { useSubFrame } from "./useSubFrame";

/** The Monitor's own view-only note, as one sentence. */
export const RUN_CONTROL_REASON =
  `Pausing, resuming or aborting this run needs ${accessPhrase("control.mount")}.`;

/** README section 6's sentence, kept: the engine really does park nothing on a
 *  manual stop, and the operator has to be told at the moment they walk away. */
export const MANUAL_STOP_NOTE =
  "Run stopped by user - engine parks nothing on manual stop";

/** How long the "it is downloading" row stays up. A plain `<a download>`
 *  navigation exposes NO progress, so the row says what happened and retires
 *  rather than animating a percentage nobody measured (deviation D6). */
const DOWNLOAD_NOTE_MS = 3000;

/** Why REFOCUS is locked while a request is owed. */
export const REFOCUS_PENDING_REASON =
  "A refocus is already asked for - the run does it at its next frame boundary.";

const LIVE_STATES = new Set(["running", "holding", "paused", "aborting"]);

export function RunControls({ size = "lg" }: { size?: "lg" | "md" }): JSX.Element {
  const seq = useSeq();
  const canControl = useCanControlMount();
  const canPreview = useCan("view.preview");
  const { session } = useActiveSession();
  const { status: stack } = useSessionStackStatus();
  const { panel } = useStackView();

  const [aborting, setAborting] = useState(false);
  const [downloadNote, setDownloadNote] = useState<string | null>(null);
  // Seeded from the state at mount (#467); the buzz effect below says why,
  // and why `null`.
  const seqCold = seq === EMPTY_SEQUENCE;
  const ended = seq.state === "error" || seq.state === "aborted";
  const vibratedError = useRef<boolean | null>(seqCold ? null : ended);

  const running = LIVE_STATES.has(seq.state);
  const serverAborting = seq.state === "aborting";
  const abortInFlight = aborting || serverAborting;

  // The local latch expires so a dropped socket cannot leave the row dead;
  // re-posting is safe, because aborting a finished task just republishes.
  useEffect(() => {
    if (!aborting) return;
    if (!running) { setAborting(false); return; }
    const t = window.setTimeout(() => setAborting(false), 60_000);
    return () => window.clearTimeout(t);
  }, [aborting, running]);

  // One buzz per entry into the state, not per tick. ABORTED buzzes too
  // (review #55): a run that stopped short is the same news to someone who is
  // not looking at the phone as a run that failed, and `MonitorView.tsx:342-351`
  // has always buzzed on both. The pattern is the legacy triple rather than one
  // long pulse, because a single 120 ms buzz is what an incoming notification
  // feels like and this is not one.
  //
  // AN ENTRY WHILE MOUNTED, NOT A MOUNT IN THE STATE (#467). The ref used to
  // start false, and SessionColumn mounts this on every desktop #/next page
  // and the Now screen on a phone, so every open, reload or remount over a run
  // that ended hours before buzzed the alarm, and a desktop page load logged a
  // blocked-vibrate console error (the S6 probe, 2026-09-28). The ref is
  // seeded from the state at mount. The store's cold value (EMPTY_SEQUENCE,
  // before any snapshot or event) is not a state the rig was in: it reads
  // "idle", so the page load's snapshot looked like idle -> aborted. `null`
  // means nothing is known yet, and the first known state seeds the ref
  // without buzzing. The classic MonitorView keeps the same rule.
  useEffect(() => {
    if (seqCold) { vibratedError.current = null; return; }
    if (vibratedError.current === null) { vibratedError.current = ended; return; }
    if (ended && !vibratedError.current) {
      vibratedError.current = true;
      try { navigator.vibrate?.([60, 40, 60]); } catch { /* unsupported */ }
    }
    if (!ended) vibratedError.current = false;
  }, [ended, seqCold]);

  useEffect(() => {
    if (!downloadNote) return;
    const t = window.setTimeout(() => setDownloadNote(null), DOWNLOAD_NOTE_MS);
    return () => window.clearTimeout(t);
  }, [downloadNote]);

  const paused = seq.state === "paused";
  const sub = useSubFrame(seq.progress, paused);
  // PAUSING: the engine says paused, and a shutter is still open.
  const pausing = paused && sub.remainingS != null;

  const lockedReason = canControl ? null : RUN_CONTROL_REASON;

  // REFOCUS NOW (#1460). The run serves it with its own autofocus at its next
  // frame boundary (a paused run: right after Resume), so the camera, the wheel
  // and the guider stay with one owner. Offered only where it can work: a live
  // run, not a teardown, and a focuser on the rig. A request already owed locks
  // the button and says so, instead of queueing a second sweep.
  const hasFocuser = useStore((s) => !!s.status?.connected?.focuser);
  const canRefocus = running && !serverAborting && hasFocuser;
  const refocusPending = seq.refocus_pending === true;
  const refocusLock = lockedReason
    ?? (refocusPending ? REFOCUS_PENDING_REASON : null);
  const doRefocus = () => {
    void sendControl("Refocus", "/api/sequence/refocus", {
      title: "Refocus requested",
      detail: paused
        ? "The run refocuses as soon as it is resumed, before its next frame."
        : "The run refocuses at its next frame boundary.",
    }, { refusalDetail: true });
  };

  const doPause = () => {
    void sendControl("Pause", "/api/sequence/pause", {
      title: "Pausing",
      detail: "Any exposure already in flight finishes first - the run stops at "
        + "the next frame boundary.",
    });
  };
  const doResume = () => {
    void sendControl("Resume", "/api/sequence/resume", { title: "Resuming" });
  };
  const doAbort = () => {
    if (abortInFlight) return;
    setAborting(true);
    void sendControl("Stop", "/api/sequence/abort", {
      title: "Stopping", detail: MANUAL_STOP_NOTE,
    }).then((r) => {
      // A refusal that is NOT a timeout means nothing is winding down.
      if (!r.ok && !r.timedOut) setAborting(false);
      // The Flows log keeps its own record of the night, whichever screen the
      // stop came from.
      useStore.getState().flowsAppendLog(MANUAL_STOP_NOTE, "warn");
    });
  };

  // FILES: the accepted subs of THIS night when there is a ledger; the engine's
  // own frame counter when there is not.
  const acceptedTonight = [...acceptedByFilter(session, tonightNightKey(session)).values()]
    .reduce((a, b) => a + b, 0);
  const subs = session ? acceptedTonight : (seq.progress?.frames_done ?? 0);

  // THE PINNED PANEL'S PICTURE (#172, WP-121 integration). `stack` is the
  // status of the panel pinned on screen (`useSessionStackStatus` asks for
  // `?panel=`), so its `seq` and `target` belong to THAT panel; the link has
  // to ask for the same panel's picture, or SAVE STACK would download the
  // latest panel's composite under the pinned panel's name. `panel` is null
  // while following the latest, and the URL is then the one this app has
  // always built.
  const stackHref = stack && stack.has_image
    ? sessionStackImageUrl(stack.seq, 2400, undefined, panel ?? undefined) : null;
  const stackName = `${(stack?.target || seq.target || "stack").replace(/\s+/g, "-")}-stack.jpg`;

  const btnSize = size;

  return (
    <div data-testid="now-run-controls" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      {pausing && (
        <div
          role="alert"
          data-testid="now-pausing"
          style={{
            border: "1px solid var(--warn)", borderRadius: 12, padding: "8px 10px",
            background: "color-mix(in srgb, var(--warn) 8%, transparent)",
          }}
        >
          <Mono size={11}>
            Pausing - this frame still has {fmtCountdown(sub.remainingS!)} of exposure
            left. The run will pause when it finishes. Keep lights off and hands
            off the scope until this reads PAUSED.{canControl ? " Stop ends it now." : ""}
          </Mono>
        </div>
      )}

      <div style={{ display: "flex", gap: 8 }}>
        <ActionButton
          kind="secondary"
          size="md"
          full
          glyph={<NxIcon name="download" size={16} />}
          onPress={() => nav.sheet("files", { src: "current" })}
          data-testid="now-files"
        >
          {/* COUNTED, as the column's current line and the FILES sheet
              count (#468 item 4): one banked sub read "FILES · 1 SUBS". */}
          FILES · {subsPhrase(subs).toUpperCase()}
        </ActionButton>
        {/* A plain <a download>, never a fetch into a Blob: the composite is
            served as one file and iOS takes one file at a time, in the
            foreground. */}
        <a
          // NO URL WITHOUT THE CAPABILITY (review #58). `onClick` refuses the
          // press, but a long-press "Save link as" never reaches onClick and
          // issues the request anyway - the server 403s it, so the user's only
          // feedback is a failed download with no sentence attached.
          href={stackHref && canPreview ? stackHref : undefined}
          download={stackName}
          onClick={(e) => {
            if (!stackHref || !canPreview) {
              e.preventDefault();
              explainLock(!canPreview
                ? `Downloading the stack needs ${accessPhrase("view.preview")}.`
                : "There is no stacked picture yet.");
              return;
            }
            setDownloadNote(`Stack download started. Check your downloads.`);
          }}
          className="nx-btn"
          data-kind="secondary"
          data-size="md"
          data-full="true"
          data-testid="now-save-stack"
          aria-disabled={!stackHref || !canPreview ? true : undefined}
          style={{ flex: 1, textDecoration: "none", opacity: stackHref && canPreview ? 1 : 0.5 }}
        >
          <span className="nx-btn-label">SAVE STACK</span>
        </a>
      </div>

      {downloadNote && (
        <div
          data-testid="now-download-note"
          style={{
            display: "flex", flexDirection: "column", gap: 4,
            border: "1px solid var(--accent)", borderRadius: 10, padding: "6px 10px",
          }}
        >
          <Mono size={10} tone="dim">{downloadNote}</Mono>
          <Bar value={1} height={3} tone="accent" label="Download started" />
        </div>
      )}

      {/* A finished run keeps FILES and SAVE STACK - the frames are still there
          and still worth having - but PAUSE and STOP would be controls for a rig
          that has already stopped. */}
      {canRefocus && (
        <ActionButton
          kind="secondary"
          size="md"
          full
          onPress={doRefocus}
          lockedReason={refocusLock}
          onExplain={explainLock}
          data-testid="now-refocus"
        >
          {refocusPending ? "REFOCUS ASKED" : "REFOCUS NOW"}
        </ActionButton>
      )}

      {running && (
      <div style={{ display: "flex", gap: 8 }}>
        <ActionButton
          kind="secondary"
          size={btnSize}
          full
          onPress={paused ? doResume : doPause}
          lockedReason={lockedReason}
          onExplain={explainLock}
          ariaLabel={pausing
            ? "The pause hasn't taken effect yet - this keeps the run going"
            : undefined}
          data-testid="now-pause"
        >
          {pausing ? "CANCEL PAUSE" : paused ? "RESUME" : "PAUSE"}
        </ActionButton>
        <ActionButton
          kind="danger"
          size={btnSize}
          full
          arm={{ label: "TAP AGAIN TO STOP", ms: 3000 }}
          onPress={doAbort}
          busy={abortInFlight}
          lockedReason={lockedReason}
          onExplain={explainLock}
          ariaLabel={abortInFlight
            ? "Aborting the sequence - ending the exposure and stopping the guider"
            : undefined}
          data-testid="now-stop"
        >
          {abortInFlight ? "STOPPING" : "STOP"}
        </ActionButton>
      </div>
      )}
    </div>
  );
}
