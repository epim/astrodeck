// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// lib/setPark.ts - "Set park here" (#1495), shared by the #/next Mount sheet
// and the classic MountView so the two say the same thing.
//
// WHAT IT DOES. `POST /api/mount/set_park` makes the mount store its CURRENT
// pose as its park position, in its own flash. Nothing moves; tracking is
// switched off because the mount has to be still. Every later park goes there:
// the Park button, the automatic dawn park and the safety parks. That last
// clause is why it takes `config.safety` as well as `control.mount`, and why
// the confirmation says it in plain words.
//
// COPY CARRIES INFORMATION. The confirmation says what will be written, where
// it applies and what does NOT happen. The result is the mount's own answer
// and the server's refusal reason verbatim, never "Success".

import { api } from "../api";

export const SET_PARK_LABEL = "SET PARK HERE";
export const SET_PARK_LABEL_CLASSIC = "Set park here";

export const SET_PARK_CONFIRM_TITLE = "Store this pose as the park position?";
export const SET_PARK_CONFIRM_BODY =
  "The mount will store its current position as its park position, in its own "
  + "memory. Every park from now on goes there: the Park button, the automatic "
  + "dawn park and the safety parks. Tracking is switched off so the mount is "
  + "still. Nothing moves now.";
export const SET_PARK_CONFIRM_LABEL = "Store park position";

/** Said beside the control while the mount is parked: it is already at its
 *  park pose, and the mount refuses to store one from there. */
export const SET_PARK_PARKED_REASON =
  "The mount is parked, so it is already at its park pose. Unpark it and put "
  + "the tube where the park should be.";
export const SET_PARK_MOVING_REASON =
  "The mount is moving. Storing a park position needs it to be still.";
export const SET_PARK_TITLE =
  "Store the mount's current pose as its park position. Every later park, "
  + "including the dawn park and safety parks, goes there. Nothing moves.";

/** What `POST /api/mount/set_park` answers (`server/astrodeck/api/app.py`
 *  `set_park`). `readback` is `:Gpa#`, which nobody has read on a live mount:
 *  `verified` is always false until that is done. */
export interface SetParkResponse {
  ok: boolean;
  status: "stored" | "already_stored";
  code?: string;
  message: string;
  tracking_stopped?: boolean;
  readback?: {
    raw: string | null;
    parsed: { count: number } | null;
    verified: boolean;
    note: string;
  };
}

/** The toast for an answered request: the mount's words first, then what the
 *  read-back said, then what else changed. Pure, so a test can hold it. */
export function setParkOutcome(res: SetParkResponse): { title: string; detail: string } {
  const parts: string[] = [];
  const rb = res.readback;
  if (rb) {
    if (rb.parsed) {
      const n = rb.parsed.count;
      parts.push(`The mount's table lists ${n} park position${n === 1 ? "" : "s"}; `
        + "the read-back is unverified.");
    } else {
      parts.push(rb.note);
    }
  }
  if (res.tracking_stopped) parts.push("Tracking was switched off.");
  return { title: res.message, detail: parts.join(" ") };
}

export async function postSetPark(): Promise<SetParkResponse> {
  return api.post<SetParkResponse>("/api/mount/set_park");
}
