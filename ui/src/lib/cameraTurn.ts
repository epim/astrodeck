// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// cameraTurn.ts - the camera-turn stop's words and its one action (#1387, #1333).
//
// The server's watch over the camera's solved sky angle LATCHES a stop for the
// night when the camera turns with no rotator command (`rotator_watch.py`). The
// state is `status.camera_turn.latched`, a boolean. A rig with a rotator clears
// it with Sync rotator to sky; a rig with NO rotator has no such button, so it
// clears it here: `POST /api/rotator-watch/acknowledge` clears the latch and
// moves nothing, so it is allowed while a run is live. One copy of the words and
// the call, shared by the classic root's banner and the #/next banner strip.
import { api } from "../api";

export const CAMERA_TURN_TEXT =
  "Imaging is stopped for tonight: the camera's sky angle turned with no "
  + "rotator command, and the mount's tracking is stopped. Check the camera, "
  + "its coupling and the cable.";

export const CAMERA_TURN_ACK_LABEL = "Acknowledge camera turn";

/** Is the stop latched, on this status frame? ABSENT (an older server) is
 *  not latched. */
export function cameraTurnLatched(
  status: { camera_turn?: { latched?: boolean } } | null | undefined,
): boolean {
  return status?.camera_turn?.latched === true;
}

export function acknowledgeCameraTurn(): Promise<unknown> {
  return api.post("/api/rotator-watch/acknowledge", {});
}
