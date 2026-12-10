// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
import { useRef } from "react";
import { useFrameSettings, useStatus, useStore } from "../store";
import { polarTier } from "./polar";
import {
  BinningPicker, ExposurePicker, FilterPicker, GainPicker, OffsetPicker,
} from "./ui/CameraPickers";
import { useCanControlMount } from "../lib/caps";

/* The two things the Align screen made you scroll for, pinned where a thumb
   and one glance can reach them (operator feedback 2026-08-07, refined twice):

     1. WHAT IS HAPPENING RIGHT NOW: the activity chip (the reticle wears
        PolarSolveRing for the same fact where the eye is).
     2. HOW FAR OFF THE MOUNT IS: the number, az/alt split included at every
        width (20:09: on a tall phone the Total-error panel can still sit
        below the reticle, and this sticky bar is then the only readout).

   A third part, the SOLVE FRAME'S IMAGING SETTINGS as PICKERS (the Capture
   screen's PickerButton idiom: one each for exposure / gain / binning /
   filter / offset, plus a custom exposure box), renders only when the caller
   passes `solveControls`. The classic Align screen does not: it carries the
   same settings on the speed dial over the reticle, and a second set cost a
   phone its first screenful (#1319, asked twice: #179). The `#/next` Polar
   sheet has no dial, so for it this row is the only solve-frame control.

   With `solveControls`, an OPERATOR sees the bar whenever the sheet is open:
   the settings are for the NEXT frame, and the next frame includes the first
   one. Without it the bar shows only during a run and after a verdict. A
   viewer's idle screen stays clean; their live bar carries status and number
   only. */

type QuickBarPolar = {
  state: string;
  phase?: "measuring" | "adjusting";
  point_index?: number;
  total_error: number;
  az_error: number;
  alt_error: number;
  /** "drift" for a drift-method run (#1449): the three error numbers are zeros
   *  that mean nothing, so the bar shows no number and no verdict dot. */
  method?: string;
  activity?: "exposing" | "solving" | null;
};

/* The solve frame's settings are the `solve` SCOPE (#176), seeded by the WS
   hello and replaced by the `frames` event, never a field on the polar event
   or a mirrored default: `PolarAlignSession.start()` resets its state to
   `_idle()`, which carries no solve_settings, and the client applies polar
   events wholesale, so a mirrored face reverted to defaults the instant an
   alignment began while the engine went on solving at the operator's values. */

/* Presets, formatting and the controls themselves are SHARED (CameraPickers):
   the camera behind a solve frame is the camera behind a focus frame, and a
   user who learns "tap EXP, pick 5s" here must not meet a different idiom on
   the next screen. Only the ceiling is restated, because the route enforces
   it and a client that offered more would be promising what the server
   refuses. */

const EXPOSURE_MAX_S = 300;

export function PolarQuickBar({ polar, solveControls = false }: {
  polar: QuickBarPolar;
  solveControls?: boolean;
}) {
  const showToast = useStore((s) => s.showToast);
  const status = useStatus();
  const canMount = useCanControlMount();
  const settings = useFrameSettings("solve");
  const put = useStore((s) => s.setFrameSettings);
  const setSolve = (patch: Parameters<typeof put>[1]) => put("solve", patch);
  /* Uncontrolled on purpose: the value is read ONCE, at Set — there is no
     render that depends on the keystrokes, so controlling it would only buy
     re-renders of the whole bar per character. */
  const customExp = useRef<HTMLInputElement>(null);

  const live = polar.state === "running" || polar.state === "paused"
    || polar.state === "pausing";
  const hasVerdict = polar.state === "done" || polar.state === "error";
  if (!live && !hasVerdict && !(solveControls && canMount)) return null;

  const drift = polar.method === "drift";
  const measuring = polar.phase === "measuring";
  const total = polar.total_error;
  const hasNumber = !drift && !measuring && Number.isFinite(total) && total > 0;
  const tier = polarTier(total);
  const numberTone = !hasNumber ? "text-faint"
    : tier === "excellent" ? "text-good"
      : tier === "good" ? "text-warn" : "text-bad";

  /* Degrees once a number stops being a bolt adjustment: 96′ reads as noise,
     1.6° reads as the fact it is. Below 10′ the arcminute is the unit the
     bolts are turned by. */
  const numberText = !hasNumber ? "—"
    : total >= 60 ? `${(total / 60).toFixed(1)}°` : `${total.toFixed(1)}′`;

  /* One activity chip, priority-ordered: the per-frame activity beats the
     phase, which beats the bare state — each is a finer-grained truth. */
  const activity = polar.activity
    ? { text: polar.activity === "exposing" ? "capturing…" : "solving…", blink: true }
    : measuring
      ? { text: `measuring ${Math.min(3, (polar.point_index ?? -1) + 2)}/3`, blink: true }
      : polar.phase === "adjusting" && polar.state === "running"
        ? { text: "tracking your adjustments", blink: false }
        : drift && polar.state === "done"
          ? { text: "drift measured", blink: false }
          : { text: polar.state, blink: polar.state === "running" || polar.state === "pausing" };

  /* Whether the rig HAS a wheel decides the grid width; which slots are
     offerable is FilterPicker's own business (it drops the opaque ones). */
  const hasWheel = (status?.filterwheel?.names ?? []).length > 0;

  const applyCustomExposure = () => {
    const v = Number(customExp.current?.value ?? "");
    if (!Number.isFinite(v) || v <= 0 || v > EXPOSURE_MAX_S) {
      showToast("error",
        `Custom exposure must be between 0 and ${EXPOSURE_MAX_S} seconds.`);
      return;
    }
    setSolve({ exposure_s: v });
    if (customExp.current) customExp.current.value = "";
    // PickerButton closes on Escape (its own window listener) — the one way a
    // child can ask the panel to close without a new prop contract.
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
  };

  return (
    /* Sticky under the app header; z below toasts/dialogs. backdrop keeps the
       page content readable as it slides beneath. */
    <div className="sticky top-0 z-20 -mx-1 px-1">
      <div className="border border-line rounded bg-panel/95 backdrop-blur px-3 py-2">
        <div className="flex items-center gap-3 min-h-8">
          {/* activity — the "is it doing anything" answer */}
          <span className={`inline-block w-2 h-2 rounded-full shrink-0 ${
            polar.state === "error" ? "bg-bad"
              : polar.state === "done" && !drift ? "bg-good"
                : activity.blink ? "bg-accent blink" : "bg-accent"}`} />
          <span className="text-[11px] tracking-widest uppercase text-dim truncate"
            aria-live="polite">
            {activity.text}
          </span>

          {/* the number — visible without scrolling, at EVERY width: on a
              tall phone the Total-error panel sits below the reticle, and
              this is then the only arcmin readout on the first screenful */}
          {drift ? <span className="ml-auto" /> : (
            <span className={`ml-auto font-display font-semibold text-xl mono tabular-nums ${numberTone}`}>
              {numberText}
            </span>
          )}
          {hasNumber && (
            <span className="text-[10px] text-faint mono tabular-nums">
              az {Math.abs(polar.az_error).toFixed(1)}′ · alt {Math.abs(polar.alt_error).toFixed(1)}′
            </span>
          )}
        </div>

        {solveControls && canMount && (
          <div className="mt-1.5 pt-1.5 border-t border-line"
            role="group" aria-label="solve frame settings">
            {/* FOUR EQUAL COLUMNS, not a wrapping flex row: on a 412px phone
                the flex row broke FILT onto a second line by itself. A grid
                keeps one tidy row of thumb-sized buttons at every width. */}
            <div className={`grid gap-1.5 ${hasWheel ? "grid-cols-4" : "grid-cols-3"}`}>
              <ExposurePicker
                value={settings.exposure_s}
                className="w-full !justify-center"
                onPick={(s) => setSolve({ exposure_s: s })}
              >
                {/* narrowband-over-OSC rigs need values no list predicts */}
                <div className="col-span-3 border-t border-line mt-1 pt-2 flex items-center gap-1.5">
                  <input
                    ref={customExp}
                    className="field flex-1 min-w-0 mono text-xs"
                    inputMode="decimal"
                    placeholder="custom s"
                    aria-label="Custom exposure in seconds"
                    defaultValue=""
                    onKeyDown={(e) => { if (e.key === "Enter") applyCustomExposure(); }}
                  />
                  <button type="button" className="btn min-h-[40px] text-[11px] !px-3"
                    onClick={applyCustomExposure}>
                    Set
                  </button>
                </div>
              </ExposurePicker>
              <GainPicker
                value={settings.gain}
                className="w-full !justify-center"
                onPick={(g) => setSolve({ gain: g })}
              />
              <BinningPicker
                value={settings.binning}
                max={status?.camera?.max_bin ?? 4}
                className="w-full !justify-center"
                onPick={(b) => setSolve({ binning: b })}
              />
              <FilterPicker
                value={settings.filter}
                align="right"
                className="w-full !justify-center"
                /* The ONE surface in the app where picking a filter does not
                   move the wheel: the pin is applied by _apply_solve_filter,
                   inside a solve frame. With the session idle nothing moves,
                   and on 2026-08-08 this face said "R" over a wheel on Oiii.
                   It now reads "Oiii → R" and says who will close the gap. */
                pendingNote="It moves when the alignment takes its next solve frame."
                onPick={(name) => setSolve({ filter: name })}
              />
              {/* Offset had no picker here at all: the only way to change a
                  solve frame's offset was the radial dial on the reticle,
                  which hides itself entirely on a stage under 124 px. It
                  wraps to a second row rather than squeezing five controls
                  onto a 412 px phone. */}
              <OffsetPicker
                value={settings.offset}
                className="w-full !justify-center"
                onPick={(o) => setSolve({ offset: o })}
              />
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default PolarQuickBar;
