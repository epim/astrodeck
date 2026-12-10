// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
import { useState } from "react";
import { useStore } from "../store";
import { useCanControlCapture } from "../lib/caps";
import {
  CAMERA_TURN_ACK_LABEL, CAMERA_TURN_TEXT, acknowledgeCameraTurn,
  cameraTurnLatched,
} from "../lib/cameraTurn";
import { Icon } from "./icons";

/**
 * Full-width strip while the camera-turn stop is latched (#1387): the camera's
 * solved sky angle turned with no rotator command, imaging is stopped for the
 * night and the mount's tracking is stopped. Returns null otherwise.
 *
 * The one action is ACKNOWLEDGE CAMERA TURN, for a principal who may control
 * the rig (`control.capture`, as the rotator's own buttons): it clears the
 * latch, moves nothing, and is live while a run is, so it is not locked by one.
 * A rig WITH a rotator can also clear the stop with Sync rotator to sky.
 */
export default function CameraTurnBanner() {
  const latched = useStore((s) => cameraTurnLatched(s.status));
  const canAck = useCanControlCapture();
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!latched) return null;

  const ack = async () => {
    setErr(null);
    setBusy(true);
    try {
      await acknowledgeCameraTurn();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "acknowledge failed");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="camera-turn-banner"
      className="flex items-start gap-2 px-4 py-2 border-b border-warn/50 bg-warn/10 shrink-0 text-xs"
    >
      <Icon name="alert" size={14} className="text-warn shrink-0 mt-0.5" />
      <div className="min-w-0 flex-1">
        <span className="text-ink">{CAMERA_TURN_TEXT}</span>
        {err && <span className="block text-bad" data-testid="camera-turn-error">{err}</span>}
      </div>
      {canAck && (
        <button type="button" className="btn min-h-9 shrink-0" disabled={busy}
                data-testid="camera-turn-ack" onClick={() => void ack()}>
          {CAMERA_TURN_ACK_LABEL}
        </button>
      )}
    </div>
  );
}
