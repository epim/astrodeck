// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
export interface DeviceInfo {
  name: string;
  kind: string;
  connected: boolean;
}

// ---------------------------------------------------------------- navigation
// ViewName is the canonical session/view union. Lives here (not store.ts) so
// types that reference a view (e.g. CheckItem.fix.view) don't create an import
// cycle with the store. store.ts re-exports this for backward compatibility.
export type ViewName =
  | "connect"
  | "capture"
  | "focus"
  | "mount"
  | "polar"
  | "guide"
  | "sequence"
  | "power"
  | "settings"
  | "monitor"
  | "atlas"
  // APPENDED (Risk-10 "land the order once, append thereafter"): the "what can I
  // image tonight?" destination. Desktop rail + mobile More sheet; never a
  // reorder/eviction of the landed primary order.
  | "tonight"
  | "report"
  | "help"
  // APPENDED (gallery design 2026-08-03 §Nav — the same Risk-10 precedent as
  // Monitor / Tonight / Reports / Help above: the landed order is never
  // rewritten, new destinations go on the end). Browsing what the rig has
  // already written to disk is not an equipment-dependent task, so this one is
  // deliberately absent from App's GATED table.
  | "gallery"
  // APPENDED (Flows milestone 2, MILESTONE2-CONTRACT §A.2 — the same Risk-10
  // precedent as every entry above it). The node-graph automation surface: its
  // library and editor need no rig at all, so like "gallery" it is deliberately
  // absent from App's GATED table; only RUN needs equipment, and that nuance
  // lives inside the view (the "sequence" precedent, App.tsx:150).
  | "flows";

// NOV-9: the failure→topic / browsable-guide anchor set shared by
// lib/troubleshoot.ts (diagnoseFailure + TROUBLESHOOTING), Toast.action's
// "openHelp" variant, and the store's helpTopic deep-link slot. Lives here
// (not lib/) so Toast.action can reference it without an import cycle into
// lib/ — mirrors why ViewName itself lives here.
export type TroubleshootTopic =
  | "black-frame" | "star-trails" | "elongated-stars" | "wont-solve"
  | "camera-offline" | "guiding-lost" | "cooler-stuck" | "mount-move-failed"
  | "autofocus-failed" | "nina-error";

export interface MountStatus {
  ra_hours: number;
  dec_deg: number;
  ra_str: string;
  dec_str: string;
  alt: number;
  az: number;
  tracking: boolean;
  parked: boolean;
  slewing: boolean;
  // Multi-rate tracking (2026-07-21): the active drive rate + whether this mount
  // supports changing it. Absent/false on backends that don't (control hidden).
  tracking_rate?: "sidereal" | "lunar" | "solar";
  can_set_tracking_rate?: boolean;
  /** Mount advertises a home position (Home control, 2026-07-30). Absent on
   *  older servers, so the control is simply not offered there. */
  can_find_home?: boolean;
  /** The mount can store its current pose as its park position (#1495): the
   *  AM5 on firmware 1.8.8+, or an Alpaca mount that says CanSetPark. The
   *  "Set park here" control is offered only when this is true AND the caller
   *  holds both control.mount and config.safety. Absent on older servers. */
  can_set_park?: boolean;
  /** Was this pointing CONFIRMED against the sky by a plate solve, or is it the
   *  mount's own model? A raw-GoTo fallback used to be indistinguishable from a
   *  successful centering on screen. */
  pointing?: {
    verified: boolean;
    reason: string;
    error_arcmin: number | null;
  };
  /** How fast this mount will ACTUALLY slew, deg/s (D-RIG-4).
   *  Server: hub.py:6691, from `devices/base.py:290-296 Telescope.max_rate_deg_s`.
   *
   *  `null` means THE DRIVER DID NOT SAY, which is not "no limit": the client
   *  falls back to 0.6 (`lib/slewController.ts TOUCH_MAX_RATE_DEG_S`), exactly
   *  as the server's clamp does (`getattr(tel, "max_rate_deg_s", None) or
   *  TOUCH_MAX_RATE_DEG_S`). ABSENT means an engine older than S7c, and reads
   *  the same way. The AM5N reports 1.44. */
  max_rate_deg_s?: number | null;
  /** Does the driver have a reason to TRUST this position (#144)? `false`
   *  after a mount reset - the AM5 then reports its home position, pointing at
   *  the pole, wherever the tube physically is - until the operator trusts
   *  the position or a sync from a solved frame clears it. While it is false
   *  the step nudge is refused (409 `position_unknown`) and a manual move runs
   *  without the solar-cone check.
   *
   *  Always sent by a server that knows the flag, so ABSENT means an engine
   *  older than #144 and reads as `true`: only an explicit `false` is a reason
   *  to lock anything. Server: `hub.py poll_status`, from
   *  `devices/base.py Telescope.position_known`. */
  position_known?: boolean;
}

/** `focuser.temp_comp` - move the drawtube between frames as the tube cools
 *  (D-RIG-2). Server: `focus/tempcomp.py:212-234 status_node`.
 *
 *  THE SIGN CONVENTION (`focus/tempcomp.py:50-61`):
 *  `position = reference_position + steps_per_c * (temperature - reference_temp)`.
 *  A POSITIVE coefficient moves the drawtube IN as the night cools. The sheet
 *  states that in words; nothing lets an operator infer it. (The class
 *  docstring at `focus/tempcomp.py:87-88` still says the opposite - reported,
 *  not fixed here.) */
export interface TempCompStatus {
  enabled: boolean;
  /** SIGNED, steps per degree C. 0 disables the loop even when `enabled`. */
  steps_per_c: number;
  /** `null` is NOT 0 - it means no reference has been taken. */
  reference_temp_c: number | null;
  reference_position: number | null;
  /** Where compensation would put the focuser RIGHT NOW, against the live
   *  reading: what the next frame boundary would do, before it does it. `null`
   *  when there is no position to predict from or the rules say no move. */
  predicted_position: number | null;
  last_move_steps: number | null;
  /** The server's own sentence for the last decision. */
  last_reason: string | null;
}

/** Windows' pending-restart state, from the rig PC's registry (#1076). */
export interface RestartStatus {
  /** An update is staged and Windows wants a restart. */
  pending: boolean;
  /** Which markers say so: `windows_update`, `component_servicing`. */
  sources: string[];
  /** Windows Update's active hours, local clock hours; `end` may be before
   *  `start` (the window wraps midnight). */
  active_hours: { start: number; end: number };
  /** The operator has acknowledged this restart (POST /api/rig/restart/acknowledge):
   *  starts are no longer refused for it. Cleared when `pending` clears. */
  acknowledged: boolean;
  /** The arm gate's own sentence: why starting a night is refused right now,
   *  or null when it would not be (nothing pending, or the night is covered). */
  arm_refusal: string | null;
}

export interface RigStatus {
  connected: Record<string, DeviceInfo>;
  looping: boolean;
  restart?: RestartStatus; // #1076: absent on a server older than this field
  live_stack_active?: boolean; // NOV-1: Live View armed
  bahtinov_active?: boolean; // NOV-12: Bahtinov focus aid armed
  mode?: "none" | "sim" | "alpaca" | "nina";
  mount?: MountStatus;
  focuser?: {
    position: number;
    max: number;
    temperature: number | null;
    /** Device's own in-motion report. OPTIONAL on purpose: absent means the
     *  backend cannot say (Focuser.is_moving defaults False), which is not the
     *  same claim as `false`. lib/focusMove.ts treats the two differently. */
    moving?: boolean;
    /** Can the position count be re-anchored without moving the drawtube
     *  (EAFResetPostion)? Static capability, not a reading. */
    can_set_position?: boolean;
    /** What a sweep would actually do, decided SERVER-SIDE.
     *
     *  The sweep's width used to be a constant this file's neighbours could
     *  re-derive (`AF_DEFAULT_STEP`). It is now sized from the focuser's
     *  MEASURED defocus slope (server: focus/span.py), which the browser has no
     *  way to compute — so the screen has to be told, or the line printed under
     *  the button describes a sweep that does not happen. `measured` false means
     *  the server is still on the shipped default because no sweep has
     *  completed yet. */
    sweep?: {
      step: number;
      steps_each_side: number;
      basis: string;
      measured: boolean;
    };
    /** Temperature compensation, config plus what it would do next (D-RIG-2).
     *  Server: hub.py:6758-6771. ABSENT on an engine older than S7c, and on a
     *  tick where the block threw - never read absence as "switched off". */
    temp_comp?: TempCompStatus;
  };
  filterwheel?: {
    position: number;
    names: string[];
    offsets?: number[];
    /** resolved name of the slot the wheel is on ("" = unknown/unnamed) */
    current?: string;
    /** per-slot blackout flags (no glass, blocks the light path) */
    opaque?: boolean[];
    /** per-slot narrowband flags — a focus sweep gives these slots their own
     *  exposure and gain (a 3-7 nm passband is a star tens of times fainter) */
    narrowband?: boolean[];
    /** Per-slot capture settings, parallel to `names`. `null` in a slot means
     *  NOT PINNED — which cannot be 0, because 0 is a real gain. They are
     *  DEFAULTS: picking the filter seeds the camera dial and fills a new plan
     *  step, and nothing rewrites a running sequence from them. The single
     *  authoritative reader is an offsets sweep, which has no plan to consult. */
    exposures?: (number | null)[];
    gains?: (number | null)[];
    /** first blackout slot, or null when the wheel has none */
    dark_slot?: number | null;
    /** Is the carousel turning right now? ABSENT means the backend cannot say
     *  (hub.poll_status publishes it in its own try, and FilterWheel.is_moving
     *  defaults False rather than guessing) — so undefined must be read as
     *  "watch the position instead", never as "not moving". */
    moving?: boolean;
  };
  rotator?: RotatorStatus;
  camera?: {
    temperature: number | null;
    can_cool: boolean;
    has_dew_heater?: boolean;
    width: number;
    height: number;
    max_gain: number;
    max_bin?: number; // UX-27: bin ceiling; UI offers 1..max_bin (default 4)
    cooler?: CoolerInfo; // monitor (Batch-2) — null/absent when no cooler
    // Warm-down ramp progress (2026-08-04). Absent when no warm has run recently:
    // the server keeps a FINISHED warm on status for ~3 min so the panel can say
    // "warm complete" instead of snapping back to a bare "Off", which is what the
    // old cut-the-TEC-dead bug also looked like.
    warm?: WarmInfo;
    // photometry/SNR design Task 7: e-/ADU at the current gain (native adapters
    // only; 0/absent = unknown). Optional — older servers omit the field.
    egain?: number;
    // Tech-debt hardening (c1): MEASURED e-/ADU per gain setting from the
    // auto-learn loop. Advanced-UI only — the driver value above always wins.
    egain_learned?: Record<string, number>;
    // Dew-heater LEVEL, 0..100 %, read back from the camera. ABSENT means "this
    // camera cannot be asked", which is NOT the same as 0: the heater used to be
    // write-only, so a fresh tab drew 0 from its own last write while the heater
    // ran at 60% and dragging the slider up turned it DOWN. The server refuses to
    // publish a 0 fallback for exactly that reason (hub.py: "Publishing 0 as a
    // fallback would move that same lie server-side"), so a consumer must show
    // the absence, never substitute a number for it.
    dew_heater?: number;
    // The TEC's hot-side FAN (issue #22; config 21 on the Poseidon-M PRO).
    // Same rule as dew_heater: read back from the camera, ABSENT when the
    // camera cannot be asked, and a consumer must show that rather than 0.
    has_fan_control?: boolean;
    fan_power?: number;
    // WHAT COLOUR THIS SENSOR IS (ruling Q7). Server: hub.py:6871,6928-6929.
    // NORMALISED to the full four letters through `normalise_bayer`
    // (imaging/sessionstack.py:154-164): the native ZWO and Player One bindings
    // report only the top-left pair ("RG"), and a client comparing against
    // "RGGB" would call the same camera mono on one backend and colour on
    // another. Anything unrecognised is null - fail-closed, never a guess.
    //
    // `null` means MONO OR UNREPORTED and the two are not worth separating: the
    // honest behaviour is the same (do not debayer, do not offer colour
    // controls). ABSENT means an engine older than S7c, which reads the same
    // way. Binning is deliberately not considered - a sensor keeps its filter
    // array whatever the readout does.
    bayer_pattern?: string | null;
    // `bayer_pattern !== null`, published because it is the question most
    // callers actually have. Server: hub.py:6929.
    is_color?: boolean;
    // ---- video capability (D-RIG-1), so VIDEO is honest-disabled BEFORE the
    // press rather than refusing on the first one. WAVE2-RULINGS line 63 asked
    // S7c for these four and S7c LANDED them (`hub.py:6959-6968`). Every one
    // stays optional anyway: the rig on the other end may be an older engine,
    // and there a consumer must degrade to "render live, carry the server's 409
    // sentence after the first refusal" rather than lock a control on a field
    // nobody sent.
    // Source of truth: `devices/cameras/adapter.py:63-73 CameraCapabilities`.
    //
    // Can this camera record at all? Mirrors the `no_video_path` refusal in
    // `imaging/video_routes.py:118-127` (burst_supported, or a NativeCamera).
    //
    // A STRING, not a boolean: `hub.py:6968` publishes `"native" | "none"`, and
    // the union leaves room for a second recording path (an SDK video binding,
    // stage 1b) without every consumer having to re-read a flag that suddenly
    // means something narrower. ABSENT is a third answer and not a falsy one -
    // an engine older than S7c does not know, and a consumer must render the
    // control live and carry the server's own 409 sentence instead of locking
    // it on a field nobody sent.
    video_path?: "native" | "none";                                  // S7c
    // Can the adapter run a bounded burst - many short exposures at a fixed
    // ROI without re-configuring the sensor between them? False means N frames
    // costs N full start/ready/read cycles, which tops out near 20 fps.
    burst_supported?: boolean;                                       // S7c
    // Highest frame rate the adapter will honour at full ROI. `null` = it
    // cannot say; the recorder clamps and REPORTS the clamp either way
    // (VideoState.clamped / clamp_reason).
    max_fps?: number | null;                                         // S7c
    // Smallest subframe alignment the sensor will actually apply, in UNBINNED
    // pixels, as [width, height] (ZWO wants width % 8 == 0, height % 2 == 0).
    // The client rounds to it before asking; the server rounds again
    // (`imaging/video.py:133-160 align_roi`, to lcm(roi_align, bin)) and the
    // response's `roi` is authoritative. Absent -> use the (8, 2) default.
    //
    // Typed as a LIST as well as a pair because that is what arrives:
    // `hub.py:6963` publishes `list(caps.roi_align)`, and JSON has no tuples -
    // a consumer that destructured a declared 2-tuple would be trusting a
    // length the wire never promised.
    roi_align?: readonly [number, number] | number[];                // S7c
  };
  guider?: GuideStats & { name: string };
  // --- guide-frame preview (SHARED lane; additive). Present only when the backend
  // can surface a guide-camera frame (GET /api/guide/frame.png). In NINA mode the
  // guider is PHD2 (status.guider) with no image; this optional field lets the UI
  // know a live guide-cam frame is fetchable without reading the preview itself.
  // The backend lane sets this (or extends status.guider) — coordinate the name. ---
  guide_camera?: {
    name: string; connected: boolean;
    // Why the preview has no picture right now, in the server's own words
    // ("… is also the imaging camera", "… could not deliver a frame: <driver
    // error>"). The preview panel renders an <img>, which can only observe THAT
    // the load failed, so every named refusal the route produces would otherwise
    // arrive as one generic sentence. Absent = no recent refusal; it expires
    // server-side, so it never describes a camera that has since been fixed.
    preview_reason?: string;
    // Whether the server VOUCHES for the picture the panel is currently showing.
    // Three values, and all three are load-bearing:
    //   true    a frame the server decoded and found to vary — so a dark preview
    //           is a dark sky, not an empty buffer.
    //   false   bytes it forwarded without being able to inspect them (a guider
    //           PNG this server's Pillow would not open). The browser may render
    //           them fine; the server simply has no opinion on what is in them.
    //   absent  nobody has asked this camera in the last few seconds.
    // Declared because the hub has published it since the #115 fix while the UI
    // read only preview_reason — the third state existed solely inside the
    // server, which is the same "claim outrunning its evidence" the fix was for.
    // Mutually exclusive with preview_reason: a refusal has no picture to vouch
    // for. Expires server-side on the same TTL as the reason.
    preview_ok?: boolean;
    // Which device actually produced that frame — NOT necessarily `name` above.
    // The hub picks `name` guide-camera-device-first and picks the preview
    // source connected-guider-first, so on a rig running PHD2 with a guide
    // camera also assigned (every sim rig) the two are different instruments.
    // Rides with preview_ok only. Absent = the server has no recent delivery to
    // attribute; say "the guide camera" rather than guessing from `name`, which
    // is how a warning about PHD2's bytes ended up naming the ZWO.
    preview_source?: string;
  };
  // --- monitor (Batch-2; server-computed from HA for sim/Alpaca, device value for NINA) ---
  meridian?: MeridianInfo;
  // --- reliability (additive; old clients ignore) ---
  busy?: "slewing" | "solving" | "focusing" | "capturing" | null;
  //: Every long operation in flight right now, by LANE name — "goto", "solve",
  //: "autofocus", "polar", "capture", "looping", "system.update"... `busy` above
  //: is the same set collapsed to one word for the stale-telemetry banner, which
  //: is all it was built for; it cannot tell one control's operation from
  //: another's. Use `useBusy(lane)` (lib/useBusy.ts) rather than reading this
  //: directly. Absent on a server older than 2026-08-05 — treat as unknown, not
  //: as idle.
  busy_lanes?: string[];
  //: The sun watch's own account of itself (#894), the net under a tube the Sun
  //: is coming to. Server: `hub.py poll_status`, from `sun_watch.py state()`.
  //: ABSENT on a server older than #894 or a hub with no net attached - treat as
  //: unknown, never as "all clear" and never as "off". Times and booleans only,
  //: so a viewer reads it: no pointing, no Sun, nothing derived from the site.
  sun_watch?: SunWatchState;
  nina_link?: {
    active: boolean;
    last_ok_age_s: number | null;   // seconds since last successful NINA HTTP call
    last_error: string | null;
    healthy: boolean;               // backend verdict (warming_up or age<=threshold)
    warming_up: boolean;            // true until first successful poll after bridge
  };
  // --- pluggable backends (W1.6; additive — old clients ignore). Present on
  //     every poll AND `hello`. `backend_links` is [] until a RigSpec/profile
  //     connect happened (the legacy connect_* paths leave it empty). ---
  backend_links?: BackendLink[];
  boot_connect_failed?: boolean;
  // --- onboarding (additive) ---
  disk?: DiskInfo;
  // --- automation (Batch-4b; additive). The own-cadence SafetyMonitor poller's
  //     latest cached reading, forwarded on EVERY 2s poll (the flat SafetyReading
  //     dict). `null` when no monitor is connected OR it dropped mid-session (the
  //     poller clears its cache to None) — this null is what lets the store's
  //     safety.connected self-heal on disconnect. The store normalizes it via
  //     normalizeSafety(); do NOT read the flat dict's `connected` (it has none). ---
  safety?: SafetyReading | null;
  // --- settings (additive; survives the 2s wholesale status replace) ---
  // Full poll_status site shape — superset of SiteInfo. name/lat/lon/elevation
  // are stripped over the wire for non-holders of view.site_precise (spec §2),
  // so they are optional; is_default/horizon_min_deg are always present.
  site?: {
    name?: string;
    latitude?: number;
    longitude?: number;
    elevation_m?: number;
    is_default: boolean;
    horizon_min_deg: number;
  };
  optics?: OpticsComputed;
  /** The dew loop's own view of itself (D-RIG-3). Server: hub.py:6642-6657,
   *  from `dew.py:540-564 snapshot()`.
   *
   *  TOP LEVEL rather than inside `camera`, because the loop drives the camera
   *  window heater AND switch ports; hanging it off one of the two devices it
   *  commands would have hidden the other.
   *
   *  ABSENT (not null) until the controller exists and has ticked once. That
   *  distinction is load-bearing: a node full of nulls reads as "the loop ran
   *  and found nothing", which is a different thing from "the loop has not
   *  run". `null` is typed alongside for a server that publishes the key with
   *  no snapshot behind it. */
  dew?: DewStatus | null;
  /** The newest sky angle an imaging-camera plate solve measured (#174).
   *  Server: `hub.poll_status` publishes `hub.last_sky_angle`, the record
   *  `sky_angle.note_solved_rotation` writes on every such solve. `null` until
   *  the first solve since the engine started; ABSENT on an engine older than
   *  the recorder. It is what the mosaic modal's USE MEASURED chip (spec 2.4)
   *  reads. */
  sky_angle?: SkyAngleRecord | null;
  /** Whether the camera-turn stop is latched for tonight (#1333, #1387).
   *  Server: `hub.poll_status`, from `rotator_watch`'s verdict. A boolean
   *  only; ABSENT on an older server (read as not latched). */
  camera_turn?: { latched: boolean };
}

/** `status.sky_angle` - one plate solve's measurement of the camera's sky
 *  position angle, and whether it calibrated the rotator. Server:
 *  `sky_angle.py` `note_solved_rotation`, which writes every key every time,
 *  null where it has no value; `test_types_mirror_status.py` holds this type
 *  to the record a real solve puts on the status frame. */
export interface SkyAngleRecord {
  /** Degrees [0, 360), the solver's CROTA2 as `mod360` folds it. Never folded
   *  by pier side: after a flip the camera really is at the old angle + 180. */
  pa_deg: number;
  /** Unix seconds the solved frame was exposed (read before the exposure, or
   *  as the shutter closed for the saved-frame WCS). Freshness is judged on
   *  this, not on `solved_at`: a stale frame can finish solving late. */
  exposed_at: number;
  solved_at: number;
  /** Which solve measured it: "plate solve + sync" (the goto centring and
   *  the resume re-centre), "rotate to PA", "rotator sync", "polar
   *  alignment", "guide-scope offset" or "saved-frame WCS". A plain string:
   *  the server has no closed list of them. */
  source: string;
  pier_side: "east" | "west" | null;
  /** The imaging camera's device name ("" when it has none). */
  camera: string;
  /** Did this solve re-sync the rotator's sky offset? */
  calibrated: boolean;
  /** Why it did not, in words; `null` when it did. */
  reason: string | null;
  /** The rotator's mechanical angle at exposure; `null` with no rotator
   *  connected, or when it could not be read. */
  mechanical_deg: number | null;
  /** The rotator's sky angle just before the calibration, and the offset it
   *  wrote: both `null` unless `calibrated`. */
  rotator_before_deg: number | null;
  offset_deg: number | null;
}

/** `status.dew` - what the heaters are doing about the dew point (D-RIG-3).
 *  Server: `dew.py:552-573` (the snapshot), `api/redact.py:151-173` (what a
 *  principal without `view.weather` is allowed to see). */
export interface DewStatus {
  enabled: boolean;
  /** Is the loop driving the heaters right now, or has a hand-set level
   *  suppressed it? Read with `reason`, which says which in words. */
  following: boolean;
  /** When a manual override lapses. `null` BOTH when nothing is overridden and
   *  when the override was configured never to expire (`manual_override_s: 0`);
   *  JSON has no infinity to put here. Tell them apart by `following` and
   *  `reason`. */
  override_until_ts: number | null;
  /** Air temperature minus dew point, degrees C - the whole input to the ramp.
   *
   *  OPTIONAL BECAUSE REDACTION MAKES IT ABSENT, not because an old server
   *  omits it: `api/redact.py:164-165` pops the three readings entirely for a
   *  principal without `view.weather`. `null` is the different case where the
   *  loop has no weather reading this tick. */
  margin_c?: number | null;
  temp_c?: number | null;
  dewpoint_c?: number | null;
  /** Duty cycle the ramp landed on, 0..100. NULL rather than absent for a
   *  non-`view.weather` principal (`redact.py:167-168`), because a heater
   *  following the dew point is a continuous function of the margin: publishing
   *  the duty cycle publishes the margin at whatever resolution the caller
   *  cares to sample. Also null when the loop commanded nothing this tick. */
  power_pct: number | null;
  /** The loop's own sentence for this tick. Digit-free by construction
   *  (test-pinned) so it survives redaction. */
  reason: string;
  /** ONLY the ports that follow the loop. The full inventory, with each port's
   *  `follow_dew` flag, is `GET /api/switch/ports`. */
  ports: { id: number; name: string; follow_dew: boolean; value: number }[];
}

// Rotator live state (CAA spec §3.2/§5.2). `sky_deg`/`mech_deg` are the sky
// position-angle and the raw mechanical reading; the offset between them
// (mechanical − sky) is NOT on the wire — lib/rotation.ts derives it from
// both live values (see adjustedPa).
export interface RotatorStatus {
  name: string;
  sky_deg: number;
  mech_deg: number;
  moving: boolean;
  synced: boolean;
  can_reverse: boolean;
  reverse: boolean;
  /** d(sky PA)/d(mechanical) as MEASURED on this rig this connect: 1 together,
   *  -1 opposite, null when nothing has measured it yet (#145). Optional so an
   *  older server, which never sent it, reads as "not measured". */
  sky_sign?: 1 | -1 | null;
  /** Whether the rotator's self-test found the camera follows it: true passed,
   *  false failed (rotation is off until the rig reconnects), null not run yet
   *  (#594). Null is not false: not measured and measured-and-failed are
   *  different sentences. */
  trusted?: boolean | null;
}

export interface DiskInfo {
  free_gb: number;
  low: boolean;
  critical: boolean;
}

// UX-23: guider calibration report — pass/fail + the geometry that exposes a
// bad/flipped calibration, plus the engine's human-readable advisories.
export interface CalibrationReport {
  is_valid: boolean;
  ortho_error_deg: number;
  declination_deg: number | null;
  pier_side: string | null;
  binning: number;
  advisories: string[];
  source: string;
}

export interface GuideStats {
  guiding: boolean;
  rms_ra: number;
  rms_dec: number;
  rms_total: number;
  snr: number;
  recent: { t: number; ra: number; dec: number }[];
  // UX-15: whether rms_* / recent are true ARCSEC (guide-scope focal length
  // known) or guide-camera PIXELS (no FL → the native guider's 1:1 fallback).
  // Optional — absent on an older server payload, treated as arcsec (the prior
  // label) unless the server explicitly says false.
  is_arcsec?: boolean;
  image_scale?: number;
  calibration_image_scale?: number | null;
  image_scale_known?: boolean;
  // NOV-7: plain-language narration phase ("idle" | "finding" |
  // "calibrating" | "settling" | "guiding" | "lost"), or "" / absent when
  // unknown (the PHD2/NINA bridge guider leaves it unset — the narration
  // falls back to `guiding`). A bare string (not the GuidePhase union) so an
  // older/legacy payload still type-checks.
  phase?: string;
}

// SHARED lane (additive). Lightweight descriptor for the collapsible guide-cam
// preview (GuideFramePreview). The component fetches GET /api/guide/frame.png
// directly and self-manages its own loading/404 state, so this type is a small
// optional contract for any future store/aggregator that wants to surface guide
// frame availability without holding the image bytes. `ts` is server epoch seconds.
export interface GuideFrameInfo {
  available: boolean;
  ts?: number;
}

// ============================================================================
// LIVE PREVIEW (Batch-2, Pass-1) — owner: lane 2A (this lane).
// PreviewInfo is REWRITTEN: width/height → data_width/data_height plus the
// linear/full_well/display-dims/source/stretch fields. This is the program's
// only breaking rename (master §C-Risk-7). The single existing consumer
// (CaptureView header span) is rewritten by lane 2D; Monitor's PreviewTile (2E)
// uses /api/preview/{id}.png and the renamed fields. Be the contract SSOT.
// ============================================================================

export type PreviewSource = "sim" | "alpaca" | "nina";

export interface StarMark {
  x: number; // image-data pixel coords == frame.data space (NOT sensor space)
  y: number;
  hfr: number; // px
  ecc?: number; // 0..1, Pass 2 (optional; absent in Pass 1)
  theta?: number; // radians, Pass 2
}

// PRO-13 — sensor-tilt / corner-vs-center optical-aberration inspector.
// Purely additive: a zone-map aggregation of the SAME per-star ecc/theta/hfr
// PRO-7 already emits, plus a pattern classification. See docs/superpowers/
// specs/2026-07-23-tilt-inspector-design.md.
export interface TiltZone {
  hfr: number | null; // median HFR of zone stars (px); null when too few stars
  ecc: number | null; // mean elongation of trusted stars; null when none
  theta: number | null; // mean major-axis angle (radians); null when none
  n: number; // stars binned into this zone
}
export interface TiltInfo {
  cols: number;
  rows: number;
  zones: TiltZone[]; // row-major, len === rows*cols
  pattern: "uniform" | "tilt" | "coma" | "tracking";
  severity: number; // 0..1-ish relative HFR spread
  worst_zone: number | null; // index into zones, or null
}

// NOV-1 live-stacking readout — present only on raw/linear subs while Live View
// is armed (server-side accumulator). Old clients ignore it.
export interface LiveStackInfo {
  frames: number;        // subs in the current stack
  integrated_s: number;  // Σ accepted exposures
  rejected: number;      // subs skipped by drift-reject
  accepted: boolean;     // was THIS sub accepted (vs a drift skip)
  /** Why this sub landed where it did. "" is a clean constellation match;
   *  "weak_align" means it fell back to a single star, so the alignment is only
   *  as good as that star. The rest are rejections, plus "reseed" — the stack
   *  gave up on the old framing and started again on this sub. */
  reason?: "" | "weak_align" | "drift" | "no_match" | "no_stars" | "reseed" | "size";
  /** Star pairs backing the measured shift. >=3 is a real pattern; 1 is the
   *  single-star fallback. */
  support?: number;
  /** Pixels clipped out of THIS sub as bright outliers — a satellite trail,
   *  an aircraft, a cosmic ray hit. */
  clipped?: number;
  dx?: number;
  dy?: number;
}

// NOV-12 Bahtinov focus aid — present only on raw/linear subs while the aid is
// armed (server-side per-frame analysis). Old clients ignore it.
// One fitted spike line, in DATA pixel space: a point ON the line plus the
// direction to draw it in (degrees, [0,180), measured from +x). `central` marks
// the middle spike — the one that moves as you focus.
export interface BahtinovSpike {
  x: number;
  y: number;
  angle_deg: number;
  central: boolean;
}
// Drawable overlay geometry — present ONLY on a valid fit. Same pixel space as
// `star_list`, so the client scales it with the same displayScale.
export interface BahtinovGeom {
  center: [number, number]; // the star the fit centered on
  vertex: [number, number]; // crossing of the two outer spikes
  spikes: BahtinovSpike[]; // 3 lines; exactly one has central:true
}
export interface BahtinovInfo {
  valid: boolean;
  offset_px: number | null; // signed central-spike offset; null when invalid
  in_focus: boolean; // |offset_px| <= tol_px
  side: "left" | "right" | null; // geometric side of the crossing (invariant)
  direction: "in" | "out" | null; // rig-calibrated IN/OUT (side flipped by invert)
  angles_deg: number[]; // the 3 spike angles (empty when invalid)
  tol_px: number;
  reason: string; // plain-language status / why-invalid
  geom?: BahtinovGeom; // absent on an invalid fit (overlay abstains)
}

export interface PreviewInfo {
  capture_request_id?: string;
  capture_saved?: boolean;
  id: number;
  stats: {
    min: number; max: number; mean: number; median: number; std: number;
    /** Railed pixels. ABSENT when the camera does not report a well depth —
     *  absent means "could not measure", 0 means "measured, none". */
    clipped?: number;
  };
  histogram: number[]; // DISPLAY-domain bins (see histogram_domain)
  histogram_linear?: number[]; // linear bins, present only when data_is_linear
  histogram_domain: "display" | "linear";
  exposure_s: number;
  gain: number;
  binning: number;
  data_width: number; // == frame.data.shape[1]  (was `width`)
  data_height: number; // == frame.data.shape[0]  (was `height`)
  display_width: number; // encoded preview px after ≤1400 downscale
  display_height: number;
  mime: string; // "image/jpeg" | "image/png"
  source: PreviewSource;
  is_stretched: boolean; // true => no client re-stretch (NINA)
  data_is_linear: boolean; // false for NINA (decoded-from-render)
  has_lossless: boolean; // a lossless base is cached (paused/zoom)
  full_well: number | null; // driver-derived; null => clip mask disabled
  pixel_scale_arcsec?: number; // for arcsec HFR + scale bar, when known
  bayer_pattern?: string | null; // non-null => OSC frame (mono preview note)
  auto_levels: { black: number; mid: number; white: number }; // 0..1 in display domain
  saved_path?: string;
  saved_local?: boolean; // true only if saved_path is under CAPTURE_DIR (FITS dl ok)
  hfr?: number;
  stars?: number;
  star_list?: StarMark[];
  // Median background-subtracted flux (ADU) over the trusted mid-bright stars of
  // THIS sub — the input to the per-sub SNR chip. Absent when no star qualified.
  star_flux_median?: number;
  tilt?: TiltInfo; // PRO-13: present only when enough zones are populated
  livestack?: LiveStackInfo; // NOV-1: present only while Live View is armed
  bahtinov?: BahtinovInfo; // NOV-12: present only while the Bahtinov aid is armed
  field?: PreviewField; // #182: what the rig is looking at. Absent = nothing knows.
  ts: number; // server epoch seconds (filmstrip age)
}

// ---------------------------------------------------------------- #182 field id
// "What is the rig looking at" — published from the server's own plate solve.
// ABSENT is a real and common state (nothing has solved since the last slew) and
// the UI must say WHICH thing is missing rather than printing "unknown".

/** The object that NAMES the field. Informational: it is never the plan's target
 *  name, never a folder, never the key of the frame counter. See
 *  `hub._object_cards` for the one narrow case where it may fill FITS OBJECT. */
export interface FieldIdentification {
  id: string; // "M 27"
  label: string; // "Dumbbell Nebula", else == id
  kind: "dso" | "star" | "solar_system";
  type: string; // "Planetary Nebula"
  describe: string; // one composed sentence — never prose from a model
  sep_arcmin: number; // how far off the field centre it sits
  /** The gate on everything that WRITES. False means two objects in this frame
   *  are comparable and the app is not going to pick one for you. */
  confident: boolean;
  runner_up: string | null; // named, not just counted
}

/** One catalogued object placed on THIS frame's pixels. */
export interface FieldObject extends FieldIdentification {
  x: number; // frame.data pixel space (column), 0-based
  y: number; // row
  size_px: number; // angular size through this plate; 0 for a point source
  inside: boolean; // its centre is within the frame rectangle
  mag: number | null;
  size_arcmin: number;
  constellation: string | null;
  alias: string | null;
  sep_deg?: number;
}

export interface PreviewField {
  /** `solve` = a plate solve, the only source anything may be recorded from.
   *  `pointing` = the MOUNT'S OWN CLAIM, offered to a human and never written:
   *  this rig's AM5 has no brake and has been found 50° from where it claimed. */
  source: "solve" | "pointing";
  solved_at: number; // unix seconds — the UI ages it
  id: FieldIdentification | null; // null = nothing catalogued names this field
  center?: { ra_hours: number; dec_deg: number };
  fov_w_deg?: number;
  fov_h_deg?: number;
  catalog_degraded?: boolean;
  /** Present ONLY when this preview IS the frame that was solved. A WCS from the
   *  previous frame drawn on this one is markers that look right and are not. */
  wcs?: Record<string, number | null>;
  objects: FieldObject[];
  data_width?: number;
  data_height?: number;
  /** Set when the mount's reported position and the plate disagree by more than
   *  a field. This is the condition that cost this rig a night. */
  pointing_disagrees_deg?: number;
  notes?: string[];
}

export interface Viewport {
  scale: number;
  x: number;
  y: number;
  fit: boolean;
}

export interface StretchParams {
  auto: boolean; // sticky; default true
  black: number; // display-domain 0..1, used in Manual
  mid: number;
  white: number;
  brightness: number; // simple primary slider, -1..1 (maps to mid)
  contrast: number; // display-only path (NINA), -1..1
  advancedOpen: boolean; // disclosure for B/M/W + curve, default false
}

export interface OverlayToggles {
  stars: boolean; // default false
  clip: boolean; // default false (only effective when linear+full_well)
  reticle: boolean; // default false (full reticle)
  centerMark: boolean; // default TRUE (subtle framing aid)
  tilt: boolean; // default false — tilt/aberration heatmap (PRO-13)
  // #182 catalogued-object markers on the frame. Default TRUE, and like
  // `bahtinov` that costs a novice nothing: the row only exists, and the layer
  // only draws, when the server sent objects placed on THIS frame's pixels.
  objects: boolean;
  // Bahtinov spike overlay: default TRUE. It only ever draws while the aid is
  // armed AND the fit is valid, so "on" costs a novice nothing — this flag is
  // purely the expert's opt-out for a clean canvas.
  bahtinov: boolean;
}

export interface FocusPoint {
  position: number;
  hfr: number;
}

export interface FocusEvent {
  state: "running" | "done" | "failed";
  points: FocusPoint[];
  best: { position: number; hfr: number | null } | null;
  /** What the run measured against what a fit needs — the verdict chip. */
  message?: string;
  /**
   * The run's OWN account of what to change, composed by the code that watched
   * the sweep. Declared here rather than left to the cast below it, because
   * this is the field that fixed #114: the panel used to print a generic
   * sentence keyed off the failure enum and told a user under a clear sky to go
   * check the sky, while the server had already worked out "try a longer
   * exposure than 2s, or a richer field" and thrown it away.
   *
   * store.ts reads the focus event through `as unknown as FocusEvent`, so an
   * undeclared field compiles and then silently reads `undefined` if either end
   * renames it. For a string whose entire job is to be the one true thing on
   * screen when everything else has failed, that is not a risk worth carrying.
   */
  advice?: string | null;
}

// ----------------------------------------------------------------- monitor (Batch-2)
// SequenceProgress is the named progress shape — server-computed magnitudes; the
// client derives wall-clock finish from its own clock (monitor spec §5). All ETA
// fields optional: absent => client renders "—"/low-confidence, elapsed only.
export interface SequenceProgress {
  /** The PLAN's frames banked; `frames_total` is the plan's too. Frames of a
   *  calibration set the plan does not hold are not in either (#939). */
  frames_done: number;
  /** Frames of those calibration sets, shot but not the plan's. Always sent by
   *  this engine; read as 0 where an older one omits it. */
  calibration_frames_done: number;
  frames_total: number;
  percent: number; // 0..100
  elapsed_s: number; // server-computed, EXCLUDES paused time (§5)
  rejected: number; // engine already tracks _rejected

  eta_s?: number; // total predicted seconds to finish (authoritative magnitude)
  eta_confident?: boolean; // false until >= ETA_MIN_FRAMES real frames measured
  /** False while the finish clock still owes hops between targets and none
   *  has been measured, so `eta_s` prices them at the 150 s seed (engine
   *  `compute_eta`, #189 U-07); true once a hop has been measured, and when
   *  no hop is left to make. `eta_confident` is false whenever this is. A
   *  readout says "hops not yet costed" exactly when it is false (S5). */
  hops_costed?: boolean;
  server_now_ms?: number; // server epoch at emit; client uses to offset-correct
  current_exposure_s?: number; // exposure of the step in flight (for sub-frame bar)
  /** Server epoch when the in-flight exposure began. NULL between frames
   *  (the engine sends `None` while no shutter is open), which every reader
   *  already treats as "no frame in flight" (`!= null`, `?? null`); typed
   *  `number` alone until S5 (#431). */
  frame_started_at_ms?: number | null;
  // event-cost breakdown (transparency/debugging; not required by the UI):
  remaining_capture_s?: number;
  events_cost_s?: number; // sum of remaining dither/AF/flip costs
}

export interface SequenceState {
  // "nina_native" lets the Monitor show the honest "NINA is driving" state.
  //
  // "aborting" IS STILL A LIVE RUN. POST /api/sequence/abort awaits the whole
  // wind-down — abort the exposure, stop the guider, panel/cover off, finalize
  // the report, drain the thumbnails — which is ~210 s worst case against a 15 s
  // request cap, so the engine publishes it the moment the teardown starts and
  // only says "aborted" once the rig has actually stopped (sequence/engine.py,
  // same two-step as polar's pausing/paused). Every is-live predicate must
  // include it: a client that treats it as terminal blanks the run panel and
  // the Abort control over a rig that is still moving.
  //
  // "holding" IS ALSO A LIVE RUN, and it was missing from this union for as
  // long as the engine has been publishing it. sequence/engine.py `_set_state`
  // PROMOTES any routine `running` publish to "holding" while a cloud hold is
  // up (and `_hold_for_clear` publishes it directly), so every client keys off
  // a string that TypeScript said could not happen. The rig is still imaging
  // through a hold — cloud probes on a timer, plus hold darks — so an is-live
  // predicate that omits it blanks the stage over a working run, and the answer
  // then depends on whether you were already looking at the tab.
  state: "idle" | "running" | "paused" | "holding" | "aborting" | "complete"
    | "aborted" | "error" | "nina_native";
  detail?: string;
  /** Why the run is holding, when it is ("clouds"). Set beside state="holding". */
  hold?: string;
  /** An operator's refocus request (`POST /api/sequence/refocus`) the live run
   *  has not served yet (#1460). Absent or false when nothing is owed. */
  refocus_pending?: boolean;
  target?: string;
  /** The plan target that is exposing. NULL (the key present) while a
   *  calibration target the plan does not hold is exposing (DUSK FLATS, day
   *  darks, cloud-hold darks, #941): `target` then names that calibration set,
   *  and no plan target is active. ABSENT before the run has published a
   *  target at all, which the screens read as the first one. */
  target_index?: number | null;
  plan_name?: string;
  progress?: SequenceProgress;
  // --- automation (Batch-4b; additive — old clients ignore) ---
  // Autorun scheduling state attached while the engine is waiting for / running a
  // windowed target (schedule spec §1.9-C). `progress.rejected` already exists above.
  schedule?: {
    state: "waiting" | "ready" | "window_closed" | "never_rises";
    reason: string;
    // Absent for a viewer (#1036): the countdown, and the two clock times
    // below, are twilight times for a dusk or dawn window.
    eta_s?: number;
    // null, not just absent (#552): a PRO-14 constraint wait (moon, hour
    // angle) nulls start_ts on purpose (schedule.gating_status step 4b), and
    // a window with no stop bound (resolve_window, stop_mode "none") nulls
    // stop_ts; `_run_scheduled` republishes both unchanged.
    start_ts?: number | null; // unix seconds (resolved window open)
    stop_ts?: number | null;  // unix seconds (resolved window close)
  };
  // Live ETA chips (engine §1.9-E): meridian-flip ETA is SECONDS (ttf*3600); the
  // sensor temp / guide RMS are echoed for the run-time chips without a status poll.
  live?: { meridian_eta_s?: number; sensor_temp_c?: number; guide_rms?: number };
  // Multi-night session sub-state (sessions spec §6): present while a session
  // is running; cleared with explicit-None semantics like `schedule`. `target`
  // is a raw dict key server-side — it serializes as an explicit null (key
  // PRESENT) until the first target starts, so it must admit null, not just
  // undefined. The other fields are pydantic str/int-typed: never null.
  session?: { id: string; name: string; count_mode: string; accepted: number; target?: string | null };
  /** The mosaic group the active target belongs to (S2, spec 5.10). ABSENT
   *  whenever it belongs to none, so every payload without a group is the
   *  payload it always was. */
  group?: SequenceGroupState;
  // Terminal reason — drives the run-complete Badge + Report end-reason icon.
  // "incomplete" = the run did everything it was told to and the plan is still
  // short (a target set aside by its altitude floor, a missed start, a skip
  // instruction). Its session stays dormant and armed. Renders as UNFINISHED.
  end_reason?: "complete" | "aborted" | "error" | "unsafe" | "dawn_cutoff" | "cooling_skip" | "quality" | "incomplete" | "shutdown";
  /** What ended the run, in the engine's own words (`end_cause`, #1313):
   *  published beside `end_reason` on every terminal state but `complete`, and
   *  ABSENT otherwise (a server older than the field never sends it). */
  end_cause?: string;
  /** The engine's own sky verdict, published beside `state` on every
   *  publish (sequence/engine.py `_sky_state`). `cloudy` is TRI-STATE:
   *  null means UNKNOWN, never "clear". */
  sky?: {
    cloudy: boolean | null;
    age_s: number | null;
    score: number | null;
    reason: string;
    text: string;
    holding: boolean;
    /** The other half of `holding` (#221, #244): the engine's own sentence
     *  while a scheduler wait meets a cloudy sky with no target to hold for,
     *  so no hold opens, and null otherwise (`_note_hold_deferred`). Without
     *  it the payload says `cloudy: true, holding: false` and leaves the
     *  reader to guess why nothing is holding. Rendered as sent, and only
     *  while non-null. Optional: a server older than H2 does not send it. */
    hold_deferred?: string | null;
    latest_frame?: {
      cloudy: boolean | null;
      score: number | null;
      reason: string;
    };
  };
  /** What each flow stage (canvas node id) is doing in this run: running,
   *  done, skipped, failed, deferred or waiting (#464, #1231). Sent only for a
   *  run compiled from a flow, and only for the stages it names. The last
   *  publish of a run carries the settled words: none is running or waiting.
   *  A word a client does not know reads as unwritten. */
  stages?: Record<string, string>;
  /** The set-aside panels and candidates of EVERY group of the run, whichever
   *  group the scheduler is on (#1355): one entry per group that holds a
   *  set-aside, words and flags only (no reason, no time). ABSENT when nothing
   *  is set aside and once the run is over. `group` is still the active
   *  group's alone, and the only carrier of a set-aside's reason. */
  group_set_aside?: SequenceGroupSetAside[];
}

/** One entry of `SequenceState.group_set_aside` (#1355): a group of the run
 *  and the members it holds set aside. `panel` is the member's label (a
 *  mosaic's "<row>-<col>", a pool's candidate name), `kind` and `for_now` as
 *  on `SequenceGroupState.set_aside`, which also carries the reason this
 *  entry leaves out. */
export interface SequenceGroupSetAside {
  id: string;
  kind: "mosaic" | "pool";
  set_aside: { panel: string; kind: string; for_now: boolean }[];
}

/** `SequenceState.group`: the published state of the mosaic group being shot
 *  (#189 S2, spec 5.10). Words and counts only: the run publishes no time to
 *  set and no meridian time anywhere, and the meridian wait is only the
 *  `meridian_wait` flag below, not a topic of its own.
 *
 *  `panel` and `pass` are OPTIONAL because they are withheld from a principal
 *  without `view.site_derived` while the group waits on the meridian rule: the
 *  moment a panel is announced after that wait timestamps a transit, which
 *  gives away the site's longitude (spec 6.9). `meridian_wait` says that is
 *  what is happening, so a screen can say why they are missing rather than
 *  showing a stale panel. */
export interface SequenceGroupState {
  id: string;
  name: string;
  /** What the group is: a mosaic of panels or a POOL of candidates (#183).
   *  For a pool `panel` is the candidate running, `panels_done` and
   *  `panels_total` count candidates, and `pass` is absent. Optional: a server
   *  older than WP 5.1c sends none, and reads as a mosaic. */
  kind?: "mosaic" | "pool";
  mode: "rotate" | "sequential";
  /** The pass over the panels, counted from 1. */
  pass?: number;
  /** The panel label, "<row>-<col>" counted from 1, e.g. "2-3". null while
   *  the group waits before any panel is current (the engine's
   *  `_group_state` publishes `None` then, e.g. when every panel is behind
   *  the horizon mask at the start of a night); absent while withheld
   *  across a meridian wait. */
  panel?: string | null;
  visit_elapsed_s: number;
  panels_done: number;
  panels_total: number;
  /** Panels set aside, each with its reason in words, what kind of
   *  set-aside it is ("centring" | "guide_start" | "deferred" | "floor" |
   *  "rejects" | "group" | ..., `GroupRun.set_aside_kind`'s word) and whether
   *  it is set aside only FOR
   *  NOW (#573, #534 follow-up; backlog ruling D-07): a centring set-aside
   *  that may still expire tonight, with the panel tried once more before
   *  the night is over, true; one that lasts the rest of the night, false.
   *  The engine always sends both keys, so a reader cannot mistake a
   *  for-now panel for one that is done tonight.
   *
   *  The kinds that say a panel was STARVED (set aside whole, night after
   *  night, is what the Campaign names; #180 part A) are "centring" (a streak
   *  of centring misses and nothing else), "guide_start" (a streak of failed
   *  guide starts and nothing else) and "deferred". "deferred" is the MIXED
   *  kind: a streak that failed more than one way (rotation, angle, pier side
   *  and autofocus deferrals count, not only centring and guide starts), and
   *  also the mosaic's last live panel held by the D-03 held-pass rule. It
   *  names no single cause, so a reader must not either (#836). */
  set_aside: { panel: string; reason: string; kind: string; for_now: boolean }[];
  /** The panels of a mosaic that are being SKIPPED (owner ruling D-E, #180
   *  part B): each failed its bound of consecutive visits and is neither set
   *  aside nor dropped. It is visited every round, behind the panels that have
   *  not failed, until a visit banks a frame. `kind` is the streak's word
   *  ("centring" | "guide_start" | "deferred" | "rejects", `GroupRun
   *  .skip_kind`) and `visits` the consecutive failed visits so far. Always
   *  sent, empty when no panel is skipped and for a pool. */
  skipped: { panel: string; kind: string; visits: number }[];
  /** True while the group waits for a panel's meridian crossing. */
  meridian_wait: boolean;
}

export interface CoolerInfo {
  // under RigStatus.camera.cooler
  on: boolean;
  power: number | null; // 0..100 %, null if camera can't report power
  target_c: number | null;
  at_target: boolean; // |temp - target| <= COOLER_AT_TARGET_C (shared 1.0)
  can_report_power: boolean; // false => ThermometerBar degrades to on/off + target
}

export interface WarmInfo {
  // under RigStatus.camera.warm — server-side shape: Hub.warm_state()
  /** True while the ramp is still stepping. False = finished/stopped/never ran. */
  active: boolean;
  /** Who asked: "user" (the Warm button) or "wind-down" (the unattended
   *  abort_park_warm safety path). Worth showing: a warm nobody pressed is news. */
  source: string;
  /** FALSE means the cooler was switched off with NO ramp — no temperature
   *  readout, the ramp disabled in config, or already at ambient. The reason is
   *  in `note`. This flag exists so the UI can never present the fallback and a
   *  real ramp identically; a silent fallback to the old behaviour is worse than
   *  the old behaviour, because the product goes on promising a safe ramp. */
  ramped: boolean;
  /** TRUE when the camera backend owns the ramp (NINA warms on a duration). The
   *  setpoint is then not ours to report — progress is the clock. */
  delegated: boolean;
  start_c: number | null;
  /** Where the ramp is climbing to. */
  ambient_c: number | null;
  /** "configured" | "measured" | "assumed" — how ambient_c was arrived at. */
  ambient_from: string | null;
  setpoint_c: number | null;
  temp_c: number | null;
  rate_c_per_min: number | null;
  elapsed_s: number;
  eta_s: number | null;
  /** Human sentence: why it ended, or why no ramp ran. */
  note: string;
}

export type MeridianStatus =
  | "n_a_fork" // mount reports no flip needed (fork/non-GEM): informational
  | "n_a_over_pole" // GEM, flip asked for, but this target never needs one: informational
  | "flip_disabled" // plan.meridian_flip === false on a GEM: WARNING (pier risk)
  | "counting" // hours_to_flip is a real positive number
  | "due" // hours_to_flip <= 0
  | "unknown"; // can't determine (no mount / no data)

export interface MeridianInfo {
  // top-level on RigStatus
  status: MeridianStatus;
  hours_to_flip: number | null; // null unless status === "counting" | "due"
  flip_enabled: boolean; // plan.meridian_flip AND mount is GEM
  pier_side: "east" | "west" | "unknown";
}

// Cold-load aggregator response (monitor §8) for GET /api/monitor/snapshot.
export interface MonitorSnapshot {
  sequence: SequenceState;
  status: RigStatus;
  preview_id: number | null;
  guide_recent: { t: number; ra: number; dec: number }[];
  /** Long-running operations in flight on the SERVER right now ("autofocus",
   *  "goto", "polar", ...). The client's own view of what is running comes from
   *  live events, which publish their terminal tick exactly once — so this is
   *  how a client that was disconnected across that tick finds out. */
  busy?: string[];
  /** The aligner's current state, for the same reason `sequence` is here: its
   *  terminal states — a refusal, an error, a completed measurement — publish
   *  once on the bus and are never replayed, so a reload showed an idle aligner
   *  with no trace of the refusal that had just happened. Optional: an older
   *  server does not send it. */
  polar?: PolarState;
}

export interface LogLine {
  type: string;
  data: { level: string; message: string; source: string };
  ts: number;
}

/* --------------------------------------- frame settings, by PURPOSE (#176)
   Mirrors server/astrodeck/config.py FrameSettings / FRAME_SCOPES.

   ONE home per (camera, purpose), not per screen. On 2026-08-08 the operator
   set FILT=R on the Align screen and Capture said Oiii: every camera setting
   behind those screens was a private useState seeded from a constant, so no two
   surfaces could agree and a reload recovered none of them.

   The scopes stay SEPARATE on purpose — a guide camera's exposure is not the
   imaging camera's, and a 0.3 s solve frame is not a light frame. What was
   missing was a name for which is which. */
export type FrameScope = "capture" | "focus" | "solve" | "guide";

export interface FrameSettings {
  exposure_s: number;
  gain: number;
  offset: number;
  binning: number;
  /** A filter NAME, or null for "leave the wheel where it is". An INTENT to
   *  move the wheel, never a claim about where the wheel is — which is why the
   *  UI renders it as a transition ("Oiii -> R") and never on its own. */
  filter: string | null;
}

/** One axis of a drift-method answer (#1449): the server's words, a coarse
 *  size, and the token `knobHint` turns into an arrow. `turn` is null when the
 *  axis is already within what the method can read. */
export interface PolarDriftAxis {
  turn: string | null;
  degrees: number | null;
  direction: string | null;
  words: string;
}

/** The `drift` field of a polar event whose `method` is "drift". `stage` is
 *  "start" while it works and "done" once `az`, `alt` and `summary` are set. */
export interface PolarDrift {
  stage: string;
  seconds?: number;
  az?: PolarDriftAxis;
  alt?: PolarDriftAxis;
  coarse?: boolean;
  /** What the figure is good for, without repeating the two axes' words. */
  note?: string;
  /** Both axes and the note as one sentence, as the server logs it. */
  summary?: string;
}

export interface PolarState {
  state: "idle" | "running" | "paused" | "done" | "error";
  az_error: number;   // signed arcmin
  alt_error: number;  // signed arcmin
  total_error: number;
  progress: number;
  message: string;
  source: "nina" | "sim" | null;
  /** "drift" when the session is a drift measurement: az_error, alt_error and
   *  total_error stay 0 then and mean nothing; the answer is in `drift`. */
  method?: "drift";
  drift?: PolarDrift | null;
}

// NOV-3: server-derived beginner difficulty tag (catalog/difficulty.py). The
// canonical union — lib/difficulty.ts re-exports it for display-helper callers.
export type DifficultyTier = "easy" | "moderate" | "hard";

export interface CatalogEntry {
  id: string;
  name: string;
  type: string;
  ra_hours: number;
  dec_deg: number;
  // Not every catalogued object has a published magnitude (NGC 604, IC 1604):
  // the server sends an explicit null rather than a sentinel number, so a
  // caller must check before formatting it. See lib/catalogFormat.ts.
  mag: number | null;
  size_arcmin: number;
  // Only present when the caller holds view.site_derived (api/app.py's
  // /api/catalog handler attaches alt/az to the response after the fact); a
  // viewer-role search gets rows with neither field at all.
  alt?: number;
  az?: number;
  // NOV-3 (additive): server-derived beginner difficulty. Optional so payloads
  // that predate it (older /api/catalog, test doubles) still type-check.
  difficulty?: DifficultyTier;
  surface_brightness?: number | null;       // mag/arcmin^2; null alongside a null mag
  difficulty_source?: "heuristic" | "curated";
  // #181 (additive): the object's ellipse, from `objects.shape_fields`. The
  // minor axis in arcminutes and the position angle of the major axis
  // (`size_arcmin`) in degrees east of north. Both are null when OpenNGC
  // publishes none, and the angle alone is null for an object with a minor
  // axis and no angle; a client draws a circle then. Absent on a payload that
  // predates them. Nothing here is derived from the site.
  minor_arcmin?: number | null;
  pa_deg?: number | null;
}

export interface SwitchPort {
  id: number;
  name: string;
  can_write: boolean;
  is_boolean: boolean;
  value: number;
  min: number;
  max: number;
  unit: string;
  /** May this port be switched while a run is live (D-RIG-5)? The STORED
   *  TRI-STATE, filled in by `power_guard.annotate` (`power_guard.py:269-296`)
   *  and defined at `devices/base.py:667-673`.
   *
   *  `null` IS A REAL THIRD VALUE, not "missing": nobody has decided, so the
   *  port follows its NAME (`/mount|camera|usb/i`) and keeps following it
   *  through a rename. `true` is protected whatever it is called, `false` is
   *  not protected whatever it is called. `null` and `false` must not collapse
   *  - "unset" adapts to a rename, "the operator said no" is a decision that
   *  has to survive one. A settings toggle that cannot tell them apart cannot
   *  show what it is about to change.
   *
   *  ABSENT is the separate case of an engine that predates S7h/S7L. */
  protect_during_run?: boolean | null;
  /** DERIVED, not stored: is this port protected RIGHT NOW? The effective
   *  answer, already ANDed with the run (`power_guard.py:290-292`), so the
   *  client and the engine can never disagree about whether a tap will be
   *  refused. `run_active` is true through a PAUSE, on purpose. */
  protected_now?: boolean;
  /** Does this port's power follow the dew margin (D-RIG-3)? Stored beside
   *  `protect_during_run` in `power_guard`, because two stores for one port's
   *  settings are two stores that drift. */
  follow_dew?: boolean;
}

export interface AlpacaServer {
  address: string;
  port: number;
  devices: { DeviceName: string; DeviceType: string; DeviceNumber: number }[];
}

export interface NinaInstance {
  host: string;
  hostname: string | null;
  port: number;
  url: string;
  api_version: string;
  nina_version: string | null;
  devices: Record<string, string>;
}

export interface ExposureStep {
  // stable identity for multi-night session ledgers (sessions spec §1).
  // Optional: legacy localStorage plans lack it; store backfills via ensurePlanIds.
  id?: string;
  filter: string | null;
  exposure_s: number;
  gain: number;
  offset: number;
  binning: number;
  count: number;
  frame_type: string;
  // PRO-5 flat auto-exposure (additive; 0/undefined = off => back-compat).
  adu_target?: number;      // >0 + Flat ⇒ solve exposure to this ADU
  panel_brightness?: number; // flat-panel level while shooting; undefined = don't touch
  // The place, in its lane's own order, of the chained stage this step came from
  // (#1074): the run shoots only the lowest phase that still owes frames. ABSENT
  // from the server's dump while 0, which is every step of a plan with no chain.
  phase?: number;
}

export interface Target {
  // stable identity for multi-night session ledgers (sessions spec §1).
  id?: string;
  name: string;
  ra_hours: number;
  dec_deg: number;
  center: boolean;
  autofocus_first: boolean;
  calibration: boolean;
  steps: ExposureStep[];
  // --- atlas (additive; nullable so existing plans deserialize unchanged) ---
  rotation_deg?: number;    // target camera angle (PA) — guidance only, no rotator in rig
  mosaic_group?: string;    // e.g. "M31" to group panels in the Plan UI
  // --- centring and hop focus (S1: #170 U-03, #189 U-05; additive). null
  //     means "exactly today's call": the hub's own 1.2 arcmin and 3 attempts,
  //     and a sweep at every target start. Server: sequence/models.py Target.
  center_tolerance_arcmin?: number | null;
  center_attempts?: number | null;
  autofocus_skip_if_fresh?: boolean;
  // --- the target's own maximum time (#1094, owner ruling D-D; additive):
  //     minutes from its first attempt after which the run moves on with
  //     frames owed. Absent from the server's dump while 0, which is none.
  max_time_min?: number;
  // --- mosaic panels (S2: #189, spec 3.4; additive). The panel's 0-based
  //     place in its block's grid (row 0 col 0 is panel "1-1"), null on a
  //     target that is not a panel. `after_group` is the id of a TargetGroup
  //     this target waits for ("Wait for the mosaic", spec 1.6).
  panel_row?: number | null;
  panel_col?: number | null;
  after_group?: string | null;
  // --- automation (Batch-4b; additive — backfilled with defaultSchedule() so old
  //     plans deserialize unchanged, see store.defaultSchedule / C1-27). ---
  schedule?: Schedule;
}

/** One TARGET block with a grid, as the engine runs it (#189 U-01, spec 3.4).
 *  Mirrors server `sequence/models.py` `TargetGroup` field for field; the
 *  server test `test_types_mirror_groups.py` holds the two together.
 *
 *  Its members are the targets whose `mosaic_group` equals `id`. A plan's
 *  groups are written by the flow compile, never by a client, and the server
 *  sends every field (pydantic defaults), so none is optional here but the one
 *  its serializer leaves out at its default, `pool_strategy`. */
export interface TargetGroup {
  id: string;
  name: string;
  /** "pool" is a TARGET POOL: the members are candidates, and the run visits
   *  the one `pool_strategy` selects at each visit boundary (#183). */
  kind: "mosaic" | "pool";
  /** How a pool picks its next member (#183). ABSENT from the dump while
   *  null; a pool without one reads as "best". */
  pool_strategy?: "best" | "priority" | "round_robin" | null;
  /** "rotate" visits each panel in turn and comes back (the loop wire);
   *  "sequential" runs a panel to completion before the next. */
  mode: "rotate" | "sequential";
  /** Full filter passes per visit, 1 to 20. */
  visit_passes: number;
  /** A visit's floor in seconds, 0 to 10800, checked at round boundaries. */
  visit_min_s: number;
  order: "least_complete" | "setting_first" | "grid";
  /** A panel that does not centre is deferred, never shot off its tile. */
  require_centred: boolean;
  /** Consecutive failed visits, 1 to 20, before a mosaic panel is skipped to
   *  the back of the next round (a pool candidate: set aside tonight). */
  max_failed_visits: number;
  /** Layout angle in the CROTA2 convention (#145); null when none is set. */
  pa_deg: number | null;
  /** True when the members carry rotation_deg = pa_deg. */
  rotate: boolean;
  /** null disables the angle check. */
  angle_tolerance_deg: number | null;
  /** Target ids of the skipped panels, which are not members (spec 5.9). */
  skipped_ids: string[];
  /** Provenance only (rows, cols, overlap, fov, key); nothing steers by it. */
  geometry: Record<string, unknown>;
  /** "Measure at the first solve" (#187): the layout angle is what the first
   *  centring solve of each night measures. ABSENT from the dump while false. */
  measure_angle?: boolean;
  /** The flow block a measuring group writes its angle to. ABSENT while "". */
  node_id?: string;
  /** What the relay did, written by the engine: `pa_deg`, `from_pa_deg`,
   *  `night`, `carried`, `max_move_deg`, `threshold_deg`, `reason` and
   *  `orphaned_frames`. ABSENT from the dump while null. */
  measured?: Record<string, unknown> | null;
}

/** The flats a flow's DUSK FLATS block asks for, as the engine runs them (#603
 *  job B, wave 17 WP-134; mirrors `sequence/models.py::DuskFlatsPlan`). ABSENT
 *  from a plan's dump while there is no block, so a stored session and every
 *  plan without one reads as before.
 *
 *  `method` is the node's "Method": "panel" (Flat panel), "cap" (Translucent
 *  lens cap) or "sky" (Twilight sky). Only "panel" is RUN, once a night before
 *  the first light and only with a connected panel; the other two are carried
 *  so the plan says what the flow asked for, and the engine says out loud that
 *  it does not run them yet. The window is the node's "Wait for" band as two
 *  non-positive Sun altitudes (`window_hi_deg` the higher); both null for
 *  "Now". A panel does not wait for it. `filters` null is every filter in the
 *  wheel; "Tonight's plan only" arrives resolved to the plan's own light
 *  filters. `panel_brightness` null is the connected panel's middle level. */
export interface DuskFlatsPlan {
  method: "panel" | "cap" | "sky";
  window_hi_deg: number | null;
  window_lo_deg: number | null;
  filters: string[] | null;
  /** 1..65535 */
  adu_target: number;
  /** 1..200 */
  count: number;
  panel_brightness: number | null;
}

export interface SequencePlan {
  name: string;
  targets: Target[];
  guide: boolean;
  dither_every: number;
  // #239 stage A: `null` = INHERIT the rig's standards. Not optional-vs-
  // present: the server distinguishes null (inherit) from an explicit 0 or
  // false (this plan's choice), and so must anything that writes one.
  dither_pixels: number | null;
  autofocus_every: number;
  cool_to: number | null;
  cool_timeout_s: number | null;
  apply_filter_offsets: boolean | null;
  refocus_on_temp_delta_c: number | null;
  meridian_flip: boolean;
  recover_guiding: boolean | null;
  hfr_reject_factor: number | null;
  park_when_done: boolean;
  warm_cooler_when_done: boolean;
  // --- automation (Batch-4b; additive — safety/escalation are GLOBAL in config,
  //     the plan carries only the master toggle + a meridian-flip warning lead). ---
  safety_check?: boolean;          // honor the configured SafetyMonitor + floor
  meridian_flip_warn_min?: number | null; // lead time for the live meridian-flip ETA chip
  // --- multi-night quota (sessions spec §3; additive — server defaults apply) ---
  count_mode?: "attempts" | "accepted";
  min_stars?: number | null;                     // star floor (0 = off)
  max_guide_rms?: number | null;                 // guide-RMS ceiling, arcsec (0 = off)
  max_consecutive_rejects?: number | null;       // per-step guard (0 = off)
  max_consecutive_rejects_night?: number | null; // per-night guard (0 = off)
  max_eccentricity?: number | null;              // per-frame median-ecc ceiling, 0..1 (0 = off)
  // --- conditional sequencer (PRO-3; additive/optional — [] / absent === today) ---
  instructions?: Instruction[];
  // --- mosaic groups (S2: #189, spec 3.4; additive/optional — [] / absent ===
  //     today). One entry per TARGET block with a grid, written by the compile.
  groups?: TargetGroup[];
  // --- DUSK FLATS (#603 job B; additive/optional - absent === no block). ---
  dusk_flats?: DuskFlatsPlan | null;
}

// ============================================================================
// BATCH-1 ADDITIVE CONTRACTS (master-plan §A.1) — the one true shape.
// Other lanes compile against these. All additive; no existing field changes.
// ============================================================================

// ---------------------------------------------------------------- reliability
export type ToastLevel = "error" | "warning" | "info" | "success";

export interface Toast {
  id: number;          // monotonic, also React key
  level: ToastLevel;
  title: string;       // human, short, sentence-case (e.g. "Sequence failed")
  detail?: string;     // optional human second line (e.g. a suggested action)
  kind: "generic" | "sequence";  // "sequence" toasts are the de-duped focal one
  createdAt: number;   // Date.now() — NEVER mutated on coalesce
  ttl: number;         // ms before auto-dismiss; 0 = sticky (sequence-fatal only)
  count: number;       // coalesce counter for identical generic toasts
  // optional inline action — NOV-9 adds the "openHelp" deep-link variant
  action?:
    | { label: string; kind: "openLog" }
    | { label: string; kind: "openHelp"; topic: TroubleshootTopic };
  source?: string;     // originating log source (for dedupe / debugging)
}

export type WsPhase = "connecting" | "up" | "down" | "reconnecting";

export type NinaState = "ok" | "stale" | "error" | "down" | "warming" | "na";

export interface NinaHealth {
  active: boolean;          // mode === "nina" && nina_link.active
  ageMs: number | null;     // ms since backend's last successful NINA call
  state: NinaState;
  lastError?: string | null;
}

// ---------------------------------------------------- settings: site + optics
export interface Site {
  // Strippable over the wire for principals lacking view.site_precise (spec §2):
  // absent, not nulled. is_default + horizon_min_deg are always present.
  name?: string;
  latitude?: number;   // +N (stored signed)
  longitude?: number;  // +E (East-positive; matches coords.lst_hours)
  elevation_m?: number;
  is_default: boolean;
  horizon_min_deg: number;
}

export interface Optics {
  focal_length_mm: number;
  pixel_size_um: number;
  sensor_width_px: number;
  sensor_height_px: number;
  auto_from_camera: boolean;
  guide_focal_length_mm?: number | null; // A4: optional guide-scope focal length (mm)
  // #1284: the guide camera's physical pixel size in um, UNBINNED. With the
  // guide focal length it gives a PHD2 guider that reports pixels an arcsec
  // scale. The native guider reads its own camera and a NINA guider does not
  // use it. null = not set.
  guide_pixel_size_um?: number | null;
  // PRO-2 F-B: the OPTICAL TUBE's name, written to the FITS TELESCOP card when
  // set and omitted when blank. Not the mount device name — stackers group on
  // this, so a wrong string splits one target across two groups.
  telescope_name: string;
  // D-SET-1: clear aperture in mm. 0 = not set, the same "nobody filled this
  // in" convention pixel_size_um and the sensor dimensions use. There is no
  // camera fallback and none is possible, so an unset aperture leaves
  // OpticsComputed.f_ratio null rather than showing a guess.
  aperture_mm: number;
  // D-SET-1: focal reducer / extender factor (0.8 for a 0.8x reducer, 2.0 for
  // a Barlow, 1.0 for none). RECORDED, NOT APPLIED: focal_length_mm stays the
  // explicit number the framing maths, the solve hint and the FITS header all
  // use, so nothing multiplies it behind the operator's back. The "use the
  // reduced focal length" action writes focal_length_mm, and that write is the
  // only thing that ever changes framing.
  reducer: number;
}

export interface OpticsComputed {
  have_optics: boolean;
  source: "config" | "camera" | "mixed" | "none";
  focal_length_mm: number;
  pixel_size_um: number;
  sensor_width_px: number;
  sensor_height_px: number;
  image_scale_arcsec_px: number | null;
  fov_w_deg: number | null;
  fov_h_deg: number | null;
  fov_diag_deg: number | null;
  // D-SET-1. Derived server-side (focal_length_mm / aperture_mm, 2 dp) and
  // never stored. null when the aperture is unset — which must render as "we
  // do not know", never as a plausible number.
  aperture_mm: number;
  reducer: number;
  f_ratio: number | null;
}

// ---------------------------------------------------------------- provenance
// #129. `AppConfig` above is the GLOBAL block — and the global block is the
// LOSING layer for every key an ACTIVE PROFILE overrides. Binding a form field
// to it renders a value that is not what the rig is running, with no tell of
// any kind; that is how a profile-pinned simulator drove the polar aligner for
// twelve days while the console displayed "AstroDeck native".
//
// The server answers that with `config.effective` (server/astrodeck/provenance.py):
// per overridable key, the value in force AND the identity of the layer that
// supplied it, plus what each losing layer holds. Read the winner from here;
// read `config.providers` / `config.optics` only when you specifically mean
// "the global setting this form writes to".
export type EffectiveLayer =
  // the ACTIVE PROFILE supplied it — the override that has no other tell
  | "profile"
  // global AppConfig supplied it (a value that differs from the field default)
  | "config"
  // the CONNECTED CAMERA filled a zeroed optics field. A real winning layer:
  // reporting `pixel_size_um: 0` while the rig runs 3.76 is the same lie moved.
  | "camera"
  // nobody pinned anything. Note a persisted value equal to the model default
  // is indistinguishable from never having been set, so the server reports
  // `default` there — it under-claims rather than over-claims.
  | "default";

/** One key's provenance. `value` is what the rig runs; every other field is a
 *  layer's holding, `null` when that layer has nothing (never absent, so the
 *  block renders generically). */
export interface EffectiveEntry<T = unknown> {
  value: T;
  layer: EffectiveLayer;
  /** what the ACTIVE profile holds (raw — a pin the server discarded as invalid
   *  still shows up here, which is the only way to tell a dropped override from
   *  one that was never written). */
  profile: T | null;
  /** what global AppConfig holds — i.e. what would run without the profile. */
  config: T | null;
  /** the model's built-in default. */
  default: T | null;
  profile_id: string | null;
  profile_name: string | null;
  /** a sentence naming the deciding branch. Reuses the `"override: "` prefix
   *  convention from ProviderChoice.reason — that prefix is what let the user
   *  find the polar bug. */
  reason: string | null;
}

/** Dotted-key map: `providers.autofocus`, `optics.focal_length_mm`, … Exactly
 *  eleven keys today, but typed open so a server-side addition needs no UI
 *  change to reach the generic renderers. */
export type EffectiveConfig = Record<string, EffectiveEntry>;

/** #1284: whether an arcsec/px guide scale will exist, from the optics that run
 *  (the active profile's block, else the global one). `missing` names the absent
 *  half of the pair; `applies` is false when the profile reaches its guider
 *  through NINA, which the pair does not serve. Carries no number: the binning
 *  is unknown before a guider connects. */
export interface GuideScale {
  known: boolean;
  missing: ("guide_focal_length_mm" | "guide_pixel_size_um")[];
  applies: boolean;
}

export interface AppConfig {
  version: number;
  site: Site;
  optics: Optics;
  // Present on the REST GET/POST payload; OMITTED from the WS `hello` bootstrap
  // (hub.summary() seeds config without it, refreshed by the first `config`
  // event), so it must be optional to match the bootstrap reality.
  optics_computed?: OpticsComputed;
  // #129: which LAYER won, per overridable key. Optional for exactly the same
  // reason optics_computed is (the WS bootstrap omits it) — so every consumer
  // must degrade to the raw global value rather than blanking the panel.
  effective?: EffectiveConfig;
  // #1284: optional for the same reason; ABSENT means "not known", never "no
  // scale", so a consumer shows nothing without it.
  guide_scale?: GuideScale;
  active_profile_id: string | null;
  // --- automation (Batch-4b; additive — appended to the EXISTING config-backed
  //     AppConfig. Global safety/escalation/alerts live here, NOT on the plan;
  //     `deadman_url` is the external healthcheck ping target. Tokens are blanked
  //     server-side via ConfigStore.redacted() before they reach the client. ---
  safety: SafetyConfig;
  // Optional for the WS-bootstrap reason above — never assume it is present.
  cooling?: CoolingConfig;
  dusk?: DuskConfig;
  escalation: EscalationConfig;
  alerts: AlertSink[];
  // Master-library matching + stacking tolerances (PRO-1). Optional for the same
  // reason optics_computed is: the WS `hello` bootstrap omits it.
  calibration?: CalibrationConfig;
  // REDACTED outbound (P2-12): the deadman url can carry a per-ping secret in its
  // path/query, so the server blanks it and exposes only `deadman_configured`.
  // POST an empty `deadman_url` to leave the stored value unchanged (mirrors the
  // alert-token "empty means unchanged" contract); POST a non-empty url to set it.
  deadman_url: string;
  deadman_configured?: boolean;
  // --- weather (sub-project C; additive). The Astrospheric key is blanked
  //     server-side via redacted(); astrospheric_configured is the marker the
  //     write-only Settings field reads ("set" / "not set"). ---
  weather?: {
    enabled: boolean;
    cloud_threshold_pct: number;
    sustain_minutes: number;
    astrospheric_api_key: string | null;
    astrospheric_configured?: boolean;
  };
  // --- GOES cloud-occlusion model (cloud-occlusion stage 6a §7; additive).
  //     DEFAULT OFF and it costs 4.4 MB a cycle, so it is opt-in. Optional
  //     here because an old WS `hello` bootstrap predates the field. ---
  cloudmap?: {
    enabled: boolean;
    platform: "auto" | "G18" | "G19";
    poll_minutes: number;
    half_px: number;
  };
  // --- RBAC (W2.5; additive). The redacted auth state block — non-secret
  //     booleans + role allowlist. Optional: the WS `hello` bootstrap config may
  //     omit it; the first `config` event / REST GET carries it. ---
  auth?: AuthState;
  // --- self-update (Phase 3; additive). Non-secret (signing_pubkey is PUBLIC). ---
  update?: UpdateConfig;
  // --- capability providers (native parity; additive). Per-capability routing
  //     override persisted server-side (config.py ProvidersConfig); "auto" lets
  //     providers.resolve() pick, "backend"/"astrodeck" pin a family. Optional:
  //     an old WS `hello` bootstrap predates the field. ---
  providers?: ProvidersConfig;
  // --- backend drivers (equipment-drivers spec; global, never per-profile) ---
  drivers?: DriverEntry[];
  // --- rotator range-of-motion + tolerance (CAA spec §3.2; global config,
  //     mirrors server config.py RotatorConfig). Optional: an old WS `hello`
  //     bootstrap predates the field. ---
  rotator?: RotatorConfig;
  // --- offline survey pack (spec 2026-07-13). Optional: an old WS `hello`
  //     bootstrap predates the field. ---
  survey?: SurveyConfig;
  // --- file-naming template (PRO-11; appended). Optional: an old WS `hello`
  //     bootstrap predates the field. ---
  naming?: NamingConfig;
  // --- per-frame WCS stamping (per-frame-wcs; appended). `solve_saved_lights`
  //     is the MASTER enable (shipped with PRO-2 F-B); `wcs_stamp` is the
  //     additive advanced block. Both optional: an old WS `hello` bootstrap
  //     predates them. ---
  solve_saved_lights?: boolean;
  /** #826: true once the operator has chosen `solve_saved_lights`, so the
   *  server stops setting it. Until then it follows the plate solver (on while
   *  one is installed). Absent on a server that predates it. */
  solve_saved_lights_by_hand?: boolean;
  wcs_stamp?: WcsStampConfig;
  //     The rig's imaging standards (#239 stage A). Optional because a config
  //     written before the block existed simply has no key; the server fills
  //     every field with the value SequencePlan used to carry.
  standards?: StandardsConfig;
  //     Only the two fields #239 stage A moved here. The rest of GuideConfig is
  //     the native-guider tuning surface, which no screen in this app edits, so
  //     mirroring all of it would be three more hand-maintained copies for no
  //     reader.
  guide?: { dither_pixels?: number; recover_guiding?: boolean };
  // --- file-sync push destination (Phase 2; appended). Optional: an old WS
  //     `hello` bootstrap predates the field. ---
  sync_push?: SyncPushConfig;
  //     How the focuser is DRIVEN (server config.py:958-1023). Writable through
  //     `POST /api/config {focus}` at `config.safety` (setFocusConfig in
  //     api/backends.ts). Optional: an engine that predates the block simply has
  //     no key, and the WS `hello` bootstrap may omit it.
  focus?: FocusConfig;
  //     The dew-heater policy (server config.py:1028-1080). Writable through
  //     `POST /api/config {dew}` at `config.safety` (setDewConfig). Optional for
  //     the same reason.
  dew?: DewConfig;
  //     The planning surface's persisted state (server config.py:1154-1189).
  //     It rides on `GET /api/config` but is NOT writable there: the write is
  //     `PUT /api/planning` at `control.capture` (api/planning.ts), because a
  //     shortlist and a per-filter exposure are not rig configuration. Read it
  //     from `getPlanning()`; this key is the bootstrap copy.
  planning?: PlanningConfig;
}

/** How the focuser is DRIVEN, in a sweep and outside one.
 *  Server: `config.py:958-1023 FocusConfig`. Written WHOLESALE through
 *  `POST /api/config {focus}` (`config.safety`), so a caller must echo the
 *  current block with its edits applied - the `setSafetyConfig` contract. */
export interface FocusConfig {
  /** How far past an OUT target to travel before returning to it, in focuser
   *  steps, so the last leg of every move is an IN move and matches the
   *  direction the sweep measured the curve in. */
  approach_overshoot_steps: number;
  temp_comp: TempCompConfig;
}

/** The persisted half of temperature compensation (D-RIG-2).
 *  Server: `focus/tempcomp.py:81-105 TempCompConfig`. The live half, including
 *  what the next frame boundary would do, is `TempCompStatus` on the bus. */
export interface TempCompConfig {
  enabled: boolean;
  /** SIGNED, and 0 DISABLES THE LOOP EVEN WHEN `enabled` - the server treats
   *  "on with no coefficient" as off rather than as a move of zero steps.
   *  Bounds -500..500. Positive moves the drawtube IN as the tube cools; see
   *  TempCompStatus for the formula. */
  steps_per_c: number;
  /** `null` is NOT 0 (`focus/tempcomp.py:97`): no reference has been taken. */
  reference_temp_c: number | null;
  reference_position: number | null;
  /** Backstop under a wrong coefficient or a glitching thermometer. 1..5000. */
  max_step_per_move: number;
  /** Under the EAF's backlash a 3-step move turns the motor, not the tube.
   *  0..500. */
  deadband_steps: number;
}

/** Drive the dew heaters from the margin between air temperature and dew point
 *  (D-RIG-3). Server: `config.py:1028-1080 DewConfig`. Written WHOLESALE through
 *  `POST /api/config {dew}` (`config.safety`).
 *
 *  TWO THRESHOLDS, NOT ONE, and the server rejects them out of order (422). A
 *  single "turn on below N degrees" makes the heater a switch, and a switch
 *  flapping around one number spends the night at 0 and 100 and never at 40. */
export interface DewConfig {
  enabled: boolean;
  /** Margin (air temperature minus dew point, C) at or below which the heater
   *  runs at `max_power`. NEGATIVE IS LEGAL - the air can already be at its own
   *  dew point. Bounds -5..20. */
  margin_full_c: number;
  /** Margin at or above which the heater drops to `min_power`. MUST BE ABOVE
   *  `margin_full_c`; the gap between them is the ramp, and the ramp is what
   *  keeps the heater off the two rails. Bounds -5..30. */
  margin_off_c: number;
  /** Floor the ramp never goes below while the loop runs. 0..100. */
  min_power: number;
  /** Ceiling the ramp never goes above. 0..100, and at least `min_power`. */
  max_power: number;
  /** Also heat the camera window, not only the objective. */
  camera_window: boolean;
  /** How long a hand-set power level suppresses the loop before it takes the
   *  heaters back. 0 = the override never expires on its own, which is why
   *  `DewStatus.override_until_ts` is null in two different situations.
   *  0..86400. */
  manual_override_s: number;
  /** How often the loop re-reads the weather and re-computes the ramp.
   *  10..3600. */
  interval_s: number;
}

// ------------------------------------------------------ file-sync push (Phase 2)
// Mirrors server/astrodeck/config.py SyncPushConfig. `path` is a plain
// filesystem path this rig can write to — on Windows that means a mapped drive
// or a UNC share (\\nas\astro). It is NOT redacted server-side: a local path
// carries no credential, and a panel that may not say where frames are going
// cannot honestly claim they are going anywhere.
export interface SyncPushConfig {
  enabled: boolean;
  kind: "local_dir";
  path: string;
  label: string;
  limit_per_pass: number;                  // 0 = "no config bound" (server caps)
}

// GET /api/sync/push — the runner's own view of itself. Everything below
// `configured` is an OBSERVATION of passes that already ran; nothing here
// decides what gets sent, which is always a fresh diff (see sync/push.py).
export interface SyncPushStatus extends SyncPushConfig {
  configured: boolean;                     // enabled AND a usable destination
  running: boolean;                        // a pass is in flight right now
  debounce_s: number;
  sweep_interval_s: number;
  passes: number;
  total_sent: number;
  total_bytes: number;
  last_attempt_at: number | null;
  last_ok_at: number | null;
  consecutive_failures: number;
  alarm: boolean;                          // failing enough to be shouted about
  last: {
    sent: number;
    failed: number;
    bytes_sent: number;
    already_there: number;
    extra_at_destination: number;
    elapsed_s: number;
    error: string;
    summary: string;
  } | null;
}

// ---------------------------------------------------------- rotator config
// Mirrors server/astrodeck/config.py RotatorConfig (CAA spec §3.2) — the
// CONFIG (write) side of POST /api/config/rotator. range_type bounds the
// mechanical sweep (full 360° / half 180° / quarter 90°) starting at
// range_start_deg; tolerance_deg is the "close enough" band for rotate-to-PA.
export interface RotatorConfig {
  range_type: "full" | "half" | "quarter";
  range_start_deg: number;
  tolerance_deg: number;
}

// ------------------------------------------------------- capability providers
// Mirrors server/astrodeck/config.py ProvidersConfig — the CONFIG (write) side.
// Vocabulary (spec §3.4, registry-driven): "auto" | "backend" (LEGACY alias for
// the connected backend's own implementation — kept accepted forever) |
// "astrodeck" | "astap" | "sim" (implicit driver ids) | a configured driver id
// ("nina-a3f2"). Dynamic — a plain string; the server 422s unknown values.
export type ProviderKind = string;
export interface ProvidersConfig {
  autofocus: ProviderKind;
  polar_align: ProviderKind;
  solve: ProviderKind;
  // Who autoguides (P5-T1; mirrors server config.py ProvidersConfig.guide,
  // landed P2-T3). "auto" | "backend" (PHD2/NINA bridge) | "astrodeck"
  // (native engine) | "sim" (implicit driver id — see providers.py
  // valid_override_values; _resolve_guide has no dedicated "sim" branch so it
  // behaves like "auto" on a sim rig today, kept for vocabulary parity with
  // the other three capabilities).
  guide: ProviderKind;
}

// ------------------------------------------------------------- backend drivers
// Mirrors server/astrodeck/drivers.py describe_all() + config.py DriverEntry
// (equipment-drivers spec 2026-07-08 §3.1/§3.2). DriverEntry is the CONFIG
// (write) side; DriverInfo is the READ side (probe status + offers) the
// Equipment/Settings surfaces render from. The listed literals are the known
// built-ins + the native-hardware-onramp driver_types (2026-07-21: zwo-am5,
// wanderer-snowflake, zwo-usb, zwo-asi, player-one) + the implicit
// "ascom-local" row; `(string & {})` keeps it OPEN (mirrors ProfileDevice's
// free-string `backend`) since the registry lets a plugin backend declare a
// new driver_type with zero core/client edits (drivers.py driver_type_to_backend).
export type DriverType =
  | "nina" | "alpaca" | "phd2" | "sim" | "astrodeck" | "astap" | "ascom-local"
  | "zwo-am5" | "wanderer-snowflake" | "zwo-usb" | "zwo-asi" | "player-one"
  // ZWO ASIAIR network bridge — offered only when the server registered the
  // backend (it needs the optional `libasi` dependency).
  | "asiair"
  | (string & {});

export interface DriverEntry {
  id: string;            // server-minted "<type>-<4hex>", immutable
  type: DriverType;      // configured entries are only nina|alpaca|phd2
  host: string;
  port: number;
  enabled: boolean;
  label: string;
  extra: Record<string, unknown>;
}

export interface DriverDeviceOffer {
  role: string;
  name: string;
  dev_type?: string;     // Alpaca only — ALWAYS present there (ConnSpec addressing)
  dev_num?: number;      // Alpaca only
}

export interface DriverStatus {
  reachable: boolean;
  error: string | null;
  detail: string | null; // NINA API version / ASTAP path / native wheel version
  probed_at: number;     // unix seconds
}

export interface DriverInfo {
  id: string;
  type: DriverType;
  label: string;
  enabled: boolean;
  implicit: boolean;     // sim/astrodeck/astap = detected built-ins, not stored
  host?: string;
  port?: number;
  // --- native hardware on-ramp follow-ups (2026-07-21): per-unit addressing
  //     echoed on configured rows so the client can tell two identical units
  //     of the same driver_type apart. `transport` is "network"|"serial"|
  //     "local"; `port_path` (serial, e.g. "COM3") is REDACTED (absent) for
  //     callers without config.backend, mirroring `host`; `index` is the
  //     0-based SDK-enumerated unit (zwo-asi/player-one cameras only). ---
  transport?: string;
  port_path?: string;
  index?: number;
  status: DriverStatus;
  offers: { devices: DriverDeviceOffer[]; tasks: string[] };
}

export interface DriversResponse {
  roles: string[];       // fed from devices/backend.py ROLES — a new role appears free
  drivers: DriverInfo[];
}

// ------------------------------------------------ offline survey pack (spec 2026-07-13)
export interface SurveyConfig {
  /** True => hips2fits upstream is used for FOV < 4°; false (default) => pack only. */
  online_fetch: boolean;
}

// -------------------------------------------------------- file naming (PRO-11)
// Mirrors server/astrodeck/config.py NamingConfig — the CONFIG (write) side of
// POST /api/config/naming. The client PREVIEW render (ui/src/lib/naming.ts) is
// advisory only; the server render is authoritative for the real path.
export interface NamingConfig {
  template: string;
}

// --------------------------------------------------- per-frame WCS (per-frame-wcs)
// Mirrors server/astrodeck/config.py WcsStampConfig — the ADVANCED half of
// POST /api/config/wcs. The master enable is the sibling `solve_saved_lights`
// bool on AppConfig; every field here defaults to today's behaviour, so the
// bool alone fully drives the feature. `solver` is Auto/ASTAP only on purpose:
// there is deliberately no "force sim" (faking a solve on a real rig is the
// exact hazard the sim solver refuses).
// Mirrors server/astrodeck/config.py StandardsConfig (#239 stage A) - the
// operator's standards for a usable frame, plus the focus policy that keeps
// frames usable. These were plan fields; a flow-built night could not set them
// at all, so a graph-drawn night ran with every quality gate off.
//
// A plan may still override any of them for one night: `null` on the plan means
// "inherit what is here". See sequence/policy.py for the resolution.
//
// NAMING HAZARD: `min_stars` here is the floor below which a frame is REJECTED.
// `WcsStampConfig.min_stars` below is a different setting entirely - the floor
// below which a saved light is not WCS-stamped. Do not consolidate them.
export interface StandardsConfig {
  apply_filter_offsets: boolean;
  refocus_on_temp_delta_c: number;   // 0 = off
  min_stars: number;                 // 0 = off
  max_guide_rms: number;             // arcsec, 0 = off
  max_eccentricity: number;          // 0..1, 0 = off
  max_consecutive_rejects: number;   // per step, 0 = off
  max_consecutive_rejects_night: number;  // per night, 0 = off
}

export interface WcsStampConfig {
  solver: "auto" | "astap";
  downsample: number;   // 0 = automatic; else ASTAP -z (1/2/4)
  min_stars: number;    // 0 = gate off; else skip the solve below N detected stars
  queue_max: number;    // bounded backlog before the oldest pending frame is dropped
}
export interface PackFetchProgress { done: number; total: number; failed: number; }
export interface PackStatus {
  present: boolean;
  slug: string;
  survey: string;
  order: number | null;
  bytes: number | null;
  tile_count: number | null;
  fetched_at: number | null;
  fetching: PackFetchProgress | null;
}

// ---------------------------------------------------------------- self-update
// UpdateConfig is the persisted config block; UpdateStatus is the live snapshot
// the server pushes over the `update` WS event and returns from GET /api/version
// and /api/update/status. Holds no secret (the signing key here is public).
export interface UpdateConfig {
  enabled: boolean;
  auto_check: boolean;
  check_interval_hours: number;
  channel: "stable" | "prerelease";
  repo: string;
  signing_pubkey: string;
  health_timeout_s: number;
  last_check_ts?: number | null;
}

/** `native_engine.engine_report`: the native engine installed beside the server
 *  against the one this release needs (#1470). `match` is null when no engine
 *  is installed (it is optional). */
export interface EngineReport {
  expected: number;
  installed: number | null;
  status: "match" | "behind" | "ahead" | "absent";
  match: boolean | null;
  wheel_version: string | null;
  message: string;
}

export interface UpdateStatus {
  current: string;
  latest: string | null;
  update_available: boolean;
  notes_md: string;
  channel: string;
  last_check_ts: number | null;
  phase: string; // idle | checking | downloading | verifying | staging | applying
  progress: number;
  error: string | null;
  last_result: { ok: boolean; version?: string; from?: string; reason?: string } | null;
  // only on /api/update/status (not the raw snapshot):
  supervised?: boolean;
  can_apply?: boolean;
  apply_blocked_reason?: string;
  /** On /api/version and /api/update/status, and on every `update` frame. */
  engine?: EngineReport | null;
}

// ============================================================================
// AUTOMATION / SAFETY (Batch-4b; design spec §2.1). The one true shape —
// downstream lanes (Settings, Sequence schedule sub-panel, Report) compile
// against these. All additive; reuse the existing AppConfig/Target/SequenceState
// which were EXTENDED above. Tokens (telegram bot token) are never sent to the
// client — ConfigStore.redacted() blanks them, hence no `token` field on AlertSink.
// ============================================================================

// ---------------------------------------------------------------- safety device
export interface SafetyReading {
  is_safe: boolean;
  reason: string;                       // human string when unsafe (e.g. "cloud sensor")
  source: string;                       // device name
  detail?: Record<string, number>;      // optional sensor readouts
  stale: boolean;                       // true when the read timed out / device dropped
  ts: number;                           // server epoch seconds
}

export interface SafetyState {
  connected: boolean;
  reading: SafetyReading | null;
  streak: number;                       // consecutive unsafe reads (engine streak)
}

/** What the sun watch publishes about itself (#137, #888, #894): `status.sun_watch`
 *  on every status frame and `sun_watch` on `/api/safety/state`. Server:
 *  `sun_watch.py SunWatch.state()`. Times are server epoch seconds. The two
 *  states are exclusive on the server (the position latch ends a blind streak).
 *
 *  `blind`: the net cannot read the mount, so it cannot see the Sun closing on
 *  the tube. `position_unknown`: the rig's position latch is set (the mount
 *  reports its home position wherever the tube is), so the net judges no
 *  approach and parks nothing, because a park is aimed from that position
 *  (owner ruling 4B). `armed`: the net's task is alive; false when it is
 *  switched off on the server. `last_position_at`: when any position was last
 *  read, null if none since boot. */
export interface SunWatchState {
  blind: boolean;
  blind_since: number | null;
  position_unknown: boolean;
  position_unknown_since: number | null;
  last_position_at: number | null;
  armed: boolean;
}

// ----------------------------------------------------------- per-target schedule
// Structured controls only — NO token mini-language (C1-24). Backfilled onto every
// Target with defaultSchedule() so old plans deserialize unchanged (C1-27).
export interface Schedule {
  start_mode: "now" | "dusk" | "dawn" | "time";
  start_offset_min: number;             // ± minutes relative to dusk/dawn
  start_time: string | null;            // "HH:MM" when start_mode === "time"
  min_altitude_deg: number;             // per-target START gate (target-alt). 0 = none
  // --- pro visibility constraints (PRO-14; additive, 0 = off) ---
  min_moon_sep_deg: number;             // ≥ this from the Moon while it's up (0 = off)
  max_moon_illum_pct: number;           // skip while Moon > this % illuminated (0 = off)
  max_hour_angle_h: number;             // image within ±this h of the meridian (0 = off)
  stop_mode: "none" | "dawn" | "time";
  stop_offset_min: number;
  stop_time: string | null;
  max_run_min: number;                  // 0 = no cap
  on_missed: "wait" | "skip";           // default "wait" (C1-25)
}

// ---------------------------------------------------- conditional sequencer (PRO-3)
// An additive when-trigger-do-action rule layer on SequencePlan. Flat closed
// enums mirror the pydantic Instruction 1:1 (not a discriminated union). A plan
// with no instructions runs byte-identical to today.
export type TriggerKind =
  | "on_hfr_above" | "on_guide_rms_above" | "on_frame_rejected"
  | "on_target_complete" | "at_time";
export type ActionKind =
  | "notify" | "pause" | "refocus" | "dither" | "abort"
  // control-flow expansion: target jumps. Both carry their destination in
  // `target_arg` (NOT `only_target`, which stays a gate).
  | "run_target" | "skip_target";
// Bounded 1-level compound condition (control-flow expansion). `terms` holds
// LEAVES only — no nesting — so the grammar stays a closed vocabulary.
export type PredicateKind =
  | "hfr_above" | "guide_rms_above" | "frame_rejected"
  | "target_complete" | "at_time";
export interface Predicate {
  kind: PredicateKind;
  threshold: number;
  at_time: string | null;
  // GN-08: hfr_above only — threshold is a FACTOR of the post-focus baseline
  // HFR rather than an absolute pixel value. Optional/absent === false, so a
  // plan saved before this existed round-trips unchanged.
  relative?: boolean;
}
export interface Condition {
  op: "all" | "any";                    // all = AND, any = OR
  terms: Predicate[];                   // 2..8
}
export interface Instruction {
  id?: string;                          // uuid4 hex; generated client-side on create
  enabled: boolean;
  trigger: TriggerKind;
  threshold: number;                    // on_hfr_above / on_guide_rms_above value
  // GN-08: on_hfr_above only — threshold is a FACTOR of the post-focus
  // baseline HFR rather than an absolute pixel value. Mirrors Predicate.relative.
  relative?: boolean;
  at_time: string | null;               // "HH:MM" 24h local, when trigger === at_time
  action: ActionKind;
  message: string;                      // notify text / log + abort reason
  level: "info" | "warning" | "error";  // notify severity
  once: boolean;                        // fire at most once per run
  cooldown_s: number;                   // min seconds between fires (0 = every boundary)
  only_target: string | null;           // gate: only while this target (by name) active
  target_arg?: string | null;           // jump DESTINATION for run_target / skip_target
  when?: Condition | null;              // compound condition; when set it OVERRIDES `trigger`
}

// ------------------------------------------------------------ alerting / config
// `token` is intentionally absent — the server blanks it; the client never holds it.
export interface AlertSink {
  id: string;
  kind: "ntfy" | "webhook" | "telegram" | "discord" | "slack" | "email";
  enabled: boolean;
  url: string;                          // ntfy topic url / webhook url
  chat_id?: string;                     // telegram chat id
  min_level: "warning" | "error";
  events: string[];                     // ["run_start","run_end","safety","error",...]
  verified: boolean;                    // true only after a successful round-trip test
  heartbeat_min: number;                // 0 = off; periodic progress ping cadence
  token_configured?: boolean;   // derived server marker: is the secret set?
  smtp_host?: string;
  smtp_port?: number;
  smtp_user?: string;
  smtp_from?: string;
  smtp_to?: string;
  smtp_starttls?: boolean;
}

// write body: adds the write-only secret
export interface AlertSinkInput extends AlertSink {
  token?: string;   // telegram bot token | discord/slack webhook url | smtp password
}

export interface AlertHealth {
  undelivered: number;
  undelivered_by_sink: Record<string, number>;
  deadman: {
    configured: boolean;
    healthy: boolean;
    last_ping_age_s: number | null;
    /** Seconds since the external monitor last ACCEPTED a ping (#125), null
     *  if it never has (or the configured URL changed since). Optional
     *  because a server older than the field does not send it; an absent
     *  value reads as "no accepted ping known", never as healthy. */
    last_ok_age_s?: number | null;
  };
}

/** One obstruction wedge. `alt_max` is the floor the mount must clear while its
 *  azimuth is inside the range (the server name is historical). The range wraps
 *  the 0↔360 seam: 350 → 10 is the 20° span through due north. */
export interface NoGoWedge {
  az_min: number;
  az_max: number;
  alt_max: number;
}

/** One azimuth bin of a scanned horizon (server locations.HORIZON_BIN_STATUSES). */
export interface HorizonBinStatus {
  alt: number;
  status: string;
}

export interface SafetyConfig {
  // #239 stage A: lead time for the live meridian-flip ETA chip.
  meridian_flip_warn_min?: number;
  enabled: boolean;
  preset: "backyard" | "remote" | "custom";
  poll_each_frame: boolean;             // read the monitor before every exposure
  min_alt_deg: number;                  // global pier-collision floor (mount-alt). 0 = off
  max_alt_deg?: number;                 // zenith keep-out CEILING. 90 = off (#101)
  horizon: [number, number][] | null;   // sorted (az,alt) control points
  // Which bins of `horizon` a scan measured (#1117); null where it was drawn by hand.
  horizon_bins?: HorizonBinStatus[] | null;
  // Hard-edged obstruction wedges: inside [az_min, az_max] the mount must stay
  // above alt_max. Distinct from `horizon`, whose points interpolate — a pier
  // declared at az 180 would otherwise slope a floor across the southern sky.
  nogo_box: NoGoWedge[] | null;
  enforce_pier_limits: boolean;         // only settable when mount reports pier side
  twilight_deg: number;                 // nautical −12 default (C1-26)
  // Sun-exclusion cone (W1.10). ON by default to protect deep-sky gear; a
  // deliberate solar-astronomy session disarms it via solar_avoidance=false
  // (route-gated behind config.solar_override). RA/Dec-based ⇒ site-independent.
  solar_avoidance: boolean;             // master enable; true = cone armed (deep-sky default)
  solar_exclusion_deg: number;          // cone half-angle (deg); 0..90, ≤0 = inert
  on_unsafe: "abort_park_warm" | "park" | "pause" | "warn";
  unsafe_consecutive: number;
  resume_when_safe: boolean;
  resume_safe_consecutive: number;
  max_pause_min: number;                // 0 = no cap; escalates to park on timeout
  // Roll-off roof / dome auto-close (PRO-4). All default false server-side.
  close_dome_on_unsafe: boolean;        // rain/cloud trip → park-and-close teardown
  close_dome_when_done: boolean;        // close the roof at a normal end-of-night
  // PRO-4 D3: opt-in advanced flag, ONLY meaningful when close_dome_on_unsafe is on.
  // On ⇒ instead of ending the run, close the roof, wait for safe-again, REOPEN and
  // resume. Off (default) ⇒ close_dome_on_unsafe still aborts (byte-identical).
  reopen_dome_when_safe: boolean;
  // Cloud hold from the FRAMES, not the forecast (server config.py:142, default
  // true). Inert unless safety is armed AND no monitor is assigned: a cloudy
  // verdict measured on the rig's own exposures then HOLDS the run — stand down
  // the guider, probe, resume on a clear streak — instead of parking it. Optional
  // on the wire because an older server omits it; a consumer must degrade to "the
  // hold is on" rather than blanking the control.
  sky_fallback_hold?: boolean;
}

/** Opt-in preparation of a saved profile at dusk (server: config.DuskConfig). */
export interface DuskConfig {
  enabled: boolean;
  profile_id: string | null;
  sun_alt_deg: number;
}

/** Cooler warm-down policy (server: config.CoolingConfig). Lives beside the
 *  safety block and is gated on the SAME capability (config.safety), because
 *  the sentence it makes true — "park, then warm the camera at a safe ramp" —
 *  is a safety-panel promise. Optional on the wire: the WS `hello` bootstrap
 *  and any older server omit it, and every consumer must degrade to "the
 *  default 2 °C/min ramp is on" rather than blanking the control. */
export interface CoolingConfig {
  setpoint_c?: number | null;
  // #239 stage A: how long to wait for the setpoint before escalation decides.
  cool_timeout_s?: number;
  warm_ramp: boolean;            // false = cut the TEC dead (the pre-2026-08-04 bug, opt-in)
  warm_rate_c_per_min: number;   // ramp rate; server clamps to 0.1..20
  warm_ambient_c: number | null; // null = work it out (measured, else assumed 20 °C)
}

/** PRO-1 master-library matching + stacking tolerances. Mirrors backend
 *  config.CalibrationConfig; every bound is enforced server-side too. */
export interface CalibrationConfig {
  exposure_tol_pct: number;   // 0..100 — how far a master's exposure may differ
  temp_tol_c: number;         // 0..50  — how far its sensor temperature may differ
  temp_bin_c: number;         // 0..50  — stacking bucket width; must be >= temp_tol_c
  stack_sigma: number;        // >0..10 — sigma-clip threshold when combining
  max_stack_frames: number;   // 1..1000 — cap on frames per master
  /** #176 (WP-122): the rotator-angle bin a FLAT's master is keyed by, 0..30
   *  degrees, 0 = no binning, else at least the matcher's 1 degree tolerance.
   *  Optional: an older server sends none, and the tolerance editors do not
   *  show it - they carry it through a SAVE unchanged and leave it out of the
   *  "already the defaults" comparison (`atTolDefaults`). */
  rotator_bin_deg?: number;
}

export interface EscalationConfig {
  // #239 stage A: the threshold hfr_reject_action acts on. 0 = off.
  hfr_reject_factor?: number;
  require_cooling: boolean;
  cooling_action: "warn" | "abort" | "skip";
  require_guiding: boolean;
  guiding_action: "warn" | "abort" | "skip";
  af_failure_action: "warn" | "abort" | "skip";
  hfr_reject_action: "warn" | "discard" | "retake";  // retake = Advanced-only
  hfr_retake_limit_per_target: number;               // cap per target (C1-7)
  no_progress_watchdog_s: number;                     // 0 = off
  reconnect_resume: boolean;                          // Alpaca-only; off by default
  reconnect_retries: number;
  // An ABSENT safety monitor, treated as a disconnected one (server config.py:252,
  // default false). Off, the run proceeds and the gap is SAID once per run at
  // warning level; on, it drives `on_unsafe` exactly like a monitor that went
  // unsafe. Optional on the wire — an older server omits it.
  require_safety_monitor?: boolean;
}

// SiteConfig is the persisted lat/lon/elevation shape the automation config carries.
// (Distinct from the existing Site interface, which is the settings-panel view, and
// from SiteInfo, which is the live status view.) Mirrors backend config.SiteConfig.
export interface SiteConfig {
  latitude: number;
  longitude: number;
  elevation_m: number;
}

// ----------------------------------------------------------------- session report
// The server's own models, generated (tools/gen_report_types.py): a field added
// to `FilterBreakdown` or `TargetBreakdown` in sequence/report.py reaches these
// names by construction, and a test fails when the generated file lags (#797).
import type { FilterBreakdown, TargetBreakdown } from "./types.report.generated";
export type { FilterBreakdown, TargetBreakdown };

// ----------------------------------------------------- PRO-10 stacking bundle
// Slim per-group preview (GET /api/reports/{id}/bundle) — no per-light rows, so
// a 2000-frame report stays a small JSON. The full manifest + weights CSV +
// build scripts ship only inside the .zip download.
export interface BundleGroupSummary {
  dir: string;
  target: string;
  filter: string | null;
  exposure_s: number;
  gain: number | null;
  binning: number | null;
  light_count: number;
  accepted_count: number;
  kept_count?: number;                  // subs with weight >= keep_threshold
  masters: Record<string, boolean>; // {dark:true, flat:true, bias:false}
  /** The mosaic the group's panel belongs to (#188), null or absent for a
   *  group that is no panel. */
  mosaic?: string | null;
  panel?: string | null;
  /** The ids behind the two labels (#796): two mosaics can share a name, and
   *  these are what tell their groups apart. Null or absent for a report
   *  written before them. */
  mosaic_id?: string | null;
  panel_id?: string | null;
}
export interface BundlePreview {
  report_id: string;
  plan_name: string;
  layout: string;
  weight_altitude: boolean;             // was the opt-in sin(alt) term applied
  keep_threshold?: number | null;       // normalized-weight tail cutoff, if any
  groups: BundleGroupSummary[];
  warnings: string[];
}
/** POST /api/reports/{id}/bundle/materialize — the server laid the actual FITS
 *  out under captures/exports/<id>/. No file body; counts + the export path. */
export interface BundleMaterializeResult {
  export_dir: string;
  layout: string;
  linked: number;                       // hardlinked (no extra bytes on disk)
  copied: number;                       // copy2 fallback (cross-device etc.)
  bytes_copied: number;
  failed: { src: string; reason: string }[];
  groups: { dir: string; linked: number; copied: number }[];
  hardlink_note: string;
}

// List-row summary (GET /api/reports) — header fields only, no per-frame payload.
export interface SessionReportSummary {
  id: string;                           // "<plan>-<YYYYMMDD-HHMMSS>"
  plan_name: string;
  started_at: number;                   // unix seconds
  ended_at: number | null;
  end_reason: string | null;            // complete|aborted|error|unsafe|dawn_cutoff
  /** What ended the run, in words (#1313); null for a complete run. Absent
   *  from a server older than the field. */
  end_cause?: string | null;
  /** Which boundary closed the last window of a `dawn_cutoff` run (#1302):
   *  dawn|time|max_run|set|none. Absent from a server older than the field. */
  window_end?: string | null;
  frames_captured: number;
  frames_rejected: number;
  integration_s: number;
}

// Full detail (GET /api/reports/{id}) — trends DERIVED from frames at read time.
export interface SessionReport extends SessionReportSummary {
  by_filter: FilterBreakdown[];         // plan-wide per-filter totals (headline)
  targets: TargetBreakdown[];
  safety_events: { ts: number; reason: string; action: string }[];
  trends: {
    hfr: [number, number][];            // (ts, value) pairs
    temp: [number, number][];
    rms: [number, number][];
  };
}

export interface SkyInfo {
  sun_alt_deg: number;
  dark_window: { start_iso: string; end_iso: string } | null;
  place_hint: string;
  lst_str: string;
}

// ============================================================================
// ATLAS — Sky Atlas + Framing + Mosaic + Visibility (design spec §4.1).
// Owner A freezes these; lanes B–E compile against them. All additive.
// NOTE: `Optics` is the EXISTING px-suffixed interface above (sensor_width_px /
// sensor_height_px) — these types reference it, they do NOT redefine it.
// ============================================================================

export interface FovRect {                 // single sensor footprint
  ra_hours: number;
  dec_deg: number;
  fov_x_deg: number;
  fov_y_deg: number;
  rotation_deg: number;                    // position angle, N-up E-left
}

export interface MosaicSpec {
  ra_hours: number;
  dec_deg: number;
  rows: number;                            // 1..10
  cols: number;                            // 1..10
  overlap: number;                         // 0..0.5 (default 0.25)
  rotation_deg: number;                    // PA applied to whole mosaic
  fov_x_deg: number;                       // single-frame FOV at bin 1
  fov_y_deg: number;
}

export interface MosaicPanel {
  row: number;
  col: number;
  ra_hours: number;                        // server returns ra already %24-wrapped
  dec_deg: number;
  /** The LAYOUT angle, the one the Atlas draws the panel's rectangle at. */
  rotation_deg: number;
  /** Meridian convergence at this panel, degrees from +eta toward +xi (#175). */
  convergence_deg: number;
  /** The camera's sky position angle for this panel, in [0,360): the layout
   *  angle plus `convergence_deg` (#175). */
  pa_deg: number;
  transit_alt?: number;                    // peak alt tonight (NOT instantaneous "now" alt)
  /** Why this panel has no `transit_alt`, in the server's words
   *  (`framing._stamp_transit_alt`). Present exactly when a night was asked
   *  for and this panel could not be answered; a mosaic nobody asked a night
   *  about carries neither key, which is how "not asked" differs from "could
   *  not". `mosaicNightSummary.ts` reads it from here (#174). */
  transit_alt_error?: string;
}

export interface MosaicResult {
  panels: MosaicPanel[];
  total_fov_x_deg: number;                 // tangent-plane extent
  total_fov_y_deg: number;
  frame_fov_x_deg: number;
  frame_fov_y_deg: number;
  pixel_scale_arcsec: number;
}

/** One mosaic panel of `GET /api/flows/{id}/coverage` (server
 *  sequence/coverage.py `_panel_row`; the keys are held to an allow-list by
 *  server/tests/test_w16_coverage_route.py). Counts of the panel's banked
 *  lights, never a sky coordinate: a viewer reads the route. `row` and `col`
 *  are 0-based, as every progress cell is. `stamped` lights could be laid on
 *  the tile (they carry a plate solve), `unstamped` could not and are NOT
 *  counted as covered, `flagged` of the stamped cover less of the tile than
 *  the group's `threshold`. The three `worst_*` are null where nothing was
 *  stamped, and the angle where the plan has none. */
export interface CoveragePanel {
  target_id: string;
  name: string;
  row: number | null;
  col: number | null;
  frames: number;
  stamped: number;
  unstamped: number;
  flagged: number;
  /** Fraction of the panel the worst stamped light covers, 0..1. */
  worst_overlap_frac: number | null;
  /** The furthest a stamped light's centre is from the panel's, arcminutes. */
  worst_offset_arcmin: number | null;
  worst_angle_off_deg: number | null;
}

/** One mosaic group of the coverage answer: `group_id` is the plan group the
 *  progress route names on the block (`FlowProgressBlock.group_id`). `threshold`
 *  is the least fraction of its panel a light may cover without being
 *  flagged. */
export interface CoverageGroup {
  group_id: string;
  name: string;
  threshold: number;
  panels: CoveragePanel[];
}

/** `GET /api/flows/{id}/coverage` (`view.status`) and `GET
 *  /api/sequence/coverage`. `session` is null, and `groups` empty, when the
 *  flow has no session to read. `note` is the server's sentence for a mosaic
 *  that runs with `stamping` off (no light then carries a solve to check). */
export interface CoverageAnswer {
  session: { id: string; status: string } | null;
  stamping: boolean;
  note: string | null;
  groups: CoverageGroup[];
}

export interface FramingSession {
  target?: CatalogEntry;                   // origin object (undefined = free-roam)
  center: { ra_hours: number; dec_deg: number };
  rotation_deg: number;
  survey: string;                          // "CDS/P/DSS2/color" | "CDS/P/DSS2/red" | "CDS/P/2MASS/color"
  stretch: "linear" | "asinh";
  fovZoomDeg: number;                      // survey crop angular width
  prev_zoom_deg?: number;                  // zoom saved by the FOV-lock toggle (in-memory; not persisted)
  mosaic: { rows: number; cols: number; overlap: number };
  panels: MosaicPanel[];                   // generated; length 1 when 1x1
  freeroamId?: string;                     // stable mosaic-group id for free-roam (no target) sends
}

export interface MoonInfo {
  illumination: number;                    // 0..1
  phase_name: string;                      // "Waning Gibbous"
  alt: number;
  az: number;                              // at session time
  separation_deg: number;                  // from target
  rise_unix: number | null;                // tonight, null if always up/down
  set_unix: number | null;
}

export interface VisibilitySample {
  t_unix: number;
  alt: number;
  moon_alt: number;
  sun_alt: number;
}

export interface VisibilityNight {
  date: string;
  transit_unix: number;
  transit_alt: number;                                 // peak within dark window (see §9)
  transit_in_daylight: boolean;                        // true if geometric transit is in daylight
  dark_start_unix: number | null;                      // astro-dark start (null if none)
  dark_end_unix: number | null;
  darkness_kind: "astronomical" | "nautical" | "none"; // fallback ladder
  samples: VisibilitySample[];
  moon: MoonInfo;
  best_window: { start_unix: number; end_unix: number; mean_alt: number } | null;
  alt_limit_deg: number;                               // horizon limit (default 30)
  never_rises_above_limit: boolean;
}

export interface VisibilityTarget {
  name: string;
  ra_hours: number;
  dec_deg: number;
  transit_unix: number;
  max_alt: number;
  best_window: { start_unix: number; end_unix: number } | null;
  moon_sep_deg: number;
}

// ------------------------------------------------ tonight picker (NOV-3)
// GET /api/catalog/tonight — the ranked "what can I image tonight?" list. Each
// pick is a CatalogEntry-shaped object plus tonight's visibility summary and a
// difficulty tag; ordered best-window-first by the server (score desc).
export interface TonightPick {
  id: string;
  name: string;
  type: string;
  ra_hours: number;
  dec_deg: number;
  mag: number;
  size_arcmin: number;
  difficulty: DifficultyTier;
  surface_brightness: number;
  difficulty_source: "heuristic" | "curated";
  max_alt: number;
  transit_unix: number;
  best_window: { start_unix: number; end_unix: number } | null;
  moon_sep_deg: number;
  never_rises_above_limit: boolean;
  score: number;                            // server ranking key (visibility)
}

export interface TonightResponse {
  date: string;
  site_is_default: boolean;
  picks: TonightPick[];
}

// ---------------------------------------------------- onboarding: site + checks
// SiteInfo is the LIVE/status view of the site (distinct from the persisted Site).
export interface SiteInfo {
  name?: string;
  latitude?: number;
  longitude?: number;
  elevation_m?: number;
  is_default: boolean;
  horizon_min_deg: number;
  // S1: the ACTIVE horizon polyline (config.safety.horizon) as [az, alt] pairs.
  // Only GET /api/site fills it; the status/summary site block does not carry
  // it. Retained for every role, exactly like horizon_min_deg -- the four
  // precise keys above are the ones view.site_precise strips.
  horizon_points?: [number, number][] | null;
}

// Saved observing location (server astrodeck/locations.py SavedLocation). Served
// ONLY by /api/locations — never embedded in config/status/WS payloads.
export interface SavedLocation {
  id: string;
  name: string;
  latitude: number;   // +N (signed)
  longitude: number;  // +E (East-positive)
  elevation_m: number;
  horizon_min_deg: number | null;
  // S1: the drawn horizon PROFILE for this site, sorted by azimuth with one
  // point per azimuth. `null`/absent = no line drawn (applying the location
  // leaves the configured profile alone); `[]` = no obstructions, an explicit
  // clear. Copied into config.safety.horizon when the location is applied.
  horizon_points?: [number, number][] | null;
  // Which bins of that line a scan measured (#1117), bin 0 starting at azimuth 0.
  // Null/absent = drawn by hand. A line edited since is saved without it.
  horizon_bins?: HorizonBinStatus[] | null;
  created_ts: number;
  updated_ts: number;
}

export interface PreflightAlt {
  alt: number | null;
  az: number | null;
  verdict: "ok" | "low" | "below" | "unknown";
  horizon_min_deg: number;
  site_is_default: boolean;
  sets_in_min?: number | null;
}

export type CheckStatus = "ok" | "warn" | "blocked" | "checking" | "skipped" | "disabled";

export interface CheckItem {
  id: string;
  label: string;
  status: CheckStatus;
  word: string;               // redundant text token, always set
  detail?: { value: string; unit?: string };
  help?: string;              // HelpKey (the HELP map lives in the onboarding lane)
  fix?: { label: string; view?: ViewName; onClick?: () => void | Promise<void>; inPlace?: boolean };
}

// --------------------------------------------------- design-system display primitives
export type LedState = "off" | "on" | "warn" | "bad" | "busy";
export type Tone = "good" | "warn" | "bad";

// -------------------------------------------------------- profiles / plans (frozen)
// `backend` is a free string (registry name): the server allows "native", "sim",
// "nina", "alpaca" (legacy alias for "native"), etc. — NOT a closed union. `extra`
// carries backend-specific options (e.g. the managed-PHD2 toggle writes
// extra.managed) and is persisted verbatim; mirrors server profiles.ProfileDevice.
export interface ProfileDevice {
  role: string;
  backend: string;
  host: string;
  port: number;
  dev_type: string;
  dev_num: number;
  name: string;
  extra: Record<string, unknown>;
  // Reference to AppConfig.drivers[].id (spec §3.3/§4.4); server-persisted
  // (profiles.ProfileDevice.driver_id, default ""). Optional here so
  // pre-drivers profile payloads type-check unchanged.
  driver_id?: string;
}

export interface Profile {
  id: string;
  name: string;
  // The RigSpec primary (default backend for any role with no explicit per-device
  // override). Server defaults to "sim"; the picker writes the primary selection
  // here. Mirrors server profiles.Profile.primary_backend.
  primary_backend: string;
  devices: ProfileDevice[];
  nina_host: string | null;
  nina_port: number;
  phd2_host: string | null;
  phd2_port: number;
  optics: Optics | null;
  site_name: string | null;
  // Per-rig task overrides (spec §4.4) — wins over global config when this
  // profile is ACTIVE (server providers._override). Partial dict server-side;
  // absent on old profiles.
  providers?: Partial<ProvidersConfig> | null;
}

export interface ProfileRow {
  id: string;
  name: string;
  mode: "alpaca" | "nina" | "mixed" | "empty";
  devices_count: number;
  site_name: string | null;
  active: boolean;
  // #129: the two blocks that BEAT global config when this profile is active.
  // The row used to drop both, which made it structurally impossible for the
  // Profiles tab to show that a profile pins a capability or a focal length —
  // the list endpoint returns these rows and nothing on that screen fetches the
  // full model. `providers` keeps a literal "auto" (it still beats a global
  // "astap", so it IS an override); `optics` is the whole dump, because a
  // profile optics block is swapped WHOLE and overrides every optics field at
  // once, including the ones the profile left at its own defaults.
  providers?: Partial<ProvidersConfig> | null;
  optics?: Optics | null;
}

/** `GET /api/profiles` lists a profile file the server could not read as this
 *  row and nothing else: no `mode`, `devices_count` or `active`. `unreadable`
 *  is the whole reason (the field's path and the rule, never the value);
 *  `name` is present only when the file held a readable string name. A readable
 *  row never has the key (server `profiles.ProfileLibrary.list`). */
export interface UnreadableProfileRow {
  id: string;
  name?: string;
  unreadable: string;
}

export interface ApplyResult {
  summary: RigStatus;
  results: { role: string; ok: boolean; error?: string }[];
  connected: number;
  total: number;
}

// ============================================================================
// PLUGGABLE BACKENDS + RBAC (W1.C / W1.6 / W2.x). The one true client shape,
// verified against server: devices/backend.list_backends (BackendInfo),
// devices/orchestrator.RoleResult (RoleResult), hub.backend_links (BackendLink),
// devices.backend.RigSpec/ConnSpec (RigSpec/ConnSpec), hub.connect_rigspec
// (ConnectRigResult), auth/principal.Principal.to_public (Principal), and
// auth/capabilities (Capability). All additive — old code ignores them.
// ============================================================================

// GET /api/backends row — devices.backend.list_backends().
export interface BackendInfo {
  name: string;          // registry key, stored in ConnSpec.backend ("sim"|"nina"|"native"|...)
  label: string;         // human name for the UI
  roles: string[];       // subset of ROLES this backend can fill
  discoverable: boolean; // true => discover() does real network work
  // Native-hardware on-ramp (2026-07-21): USB/serial backends (zwo-am5,
  // wanderer-snowflake, zwo-usb, zwo-asi, player-one) carry these so the
  // client can offer them in "Scan for USB/serial hardware" without a
  // per-backend switch statement. Optional — network backends (sim/nina/
  // native/phd2) omit `driver_type` (falsy => not a configurable driver_type).
  hardware?: boolean;    // real hardware (device-borne safety flag), not a network service
  driver_type?: string;  // the `type` to pass to addDriver() when configuring this backend
  transport?: string;    // "network" | "serial" | "local"
}

// One per-role connection override in a RigSpec (mirrors server ConnSpecBody /
// devices.backend.ConnSpec). Only `backend` is required; the rest carry the
// addressing a given backend needs (native: host/port/dev_*; nina: host/port;
// sim/phd2: nothing). `extra` carries backend options (e.g. {managed:true}).
export interface ConnSpec {
  backend: string;
  host?: string | null;
  port?: number | null;
  dev_type?: string | null;
  dev_num?: number | null;
  role?: string | null;
  driver_id?: string | null; // reference to AppConfig.drivers[].id (spec §3.3)
  extra?: Record<string, unknown>;
}

// POST /api/connect/rig body (mirrors server RigSpecBody / devices.backend.RigSpec):
// a `primary` backend that fills every ROLE it can + optional per-role overrides.
export interface RigSpec {
  primary: string;
  roles: Record<string, ConnSpec>;
}

// The tri-state outcome for ONE requested role, as returned in
// /api/connect/rig.results (devices.orchestrator.RoleResult — no live `connected`).
// attempted=false => never tried (unfillable / not requested) => NOT a red LED.
// attempted=true, ok=true => connected. attempted=true, ok=false => failed (error).
export interface RoleResult {
  role: string;
  ok: boolean;
  error: string | null;
  attempted: boolean;
}

// The per-role boot-LED surface (hub.backend_links): a retained RoleResult joined
// with the role's LIVE `connected` state. Present on every `status` poll AND
// `hello`, plus inside ConnectRigResult. `[]` until a RigSpec/profile connect
// happened (the legacy connect_* paths leave it empty).
export interface BackendLink {
  role: string;
  ok: boolean;
  error: string | null;
  attempted: boolean;
  connected: boolean;
}

// POST /api/connect/rig response (hub.connect_rigspec).
export interface ConnectRigResult {
  summary: RigStatus;
  results: RoleResult[];
  backend_links: BackendLink[];
}

// The 16 capability strings (auth/capabilities.py). view.* read; control.* device
// motion/imaging; config.* settings writes; admin.* auth/remote admin.
export type Capability =
  | "view.status"
  | "view.preview"
  | "view.media"
  | "view.site_precise"
  | "view.site_derived"
  | "view.weather"
  | "control.capture"
  | "control.mount"
  | "control.guide"
  | "control.power"
  | "control.reconnect"
  | "config.safety"
  | "config.solar_override"
  | "config.backend"
  | "config.site_optics"
  | "config.alerts"
  | "admin.users"
  | "system.update";

export type PrincipalRole = "viewer" | "syncer" | "operator" | "admin";

// GET /api/me — auth/principal.Principal.to_public(). FAIL-CLOSED on the server:
// 401 on any resolution failure (never default-admin). Under provider="none"
// every caller resolves to admin + ALL caps, so the default LAN UI is unchanged.
export interface Principal {
  role: PrincipalRole;
  email: string | null;
  caps: Capability[];
}

// Non-secret auth state on the REDACTED GET /api/config (config.redacted()). Only
// present when the server has an `auth` block; *_configured booleans replace the
// scrubbed secrets. `auth` is optional on AppConfig because the WS `hello`
// bootstrap config may omit it.
//
// MULTI-METHOD (W2.3-bis/W2.6): `methods` is the source of truth — a subset of
// {"local","google"}. EMPTY ⇒ OPEN/admin-for-all (today's LAN default; NO login
// screen). `provider` is the LEGACY single-provider field, kept for read-time
// migration only. Both `local` and `google` can be enabled at once. The redacted
// block is a full model_dump of the server AuthConfig with secrets scrubbed, so it
// also carries google_client_id/redirect (non-secret), session_ttl_s, and the
// first-run flag.
export interface AuthState {
  // Source of truth for enabled login methods. [] ⇒ open/admin (no login).
  methods: string[];
  // LEGACY single-provider field (migrate-only; methods wins when non-empty).
  provider: "none" | "google";
  google_configured: boolean;
  admin_token_configured: boolean;
  session_signing_configured: boolean;
  role_allowlist: Record<string, string>; // email -> role
  default_role: string | null;
  // Session lifetime (seconds) for BOTH local + google logins.
  session_ttl_s?: number;
  // First-run create-admin path is allowed while the user store is empty.
  local_enabled_first_run?: boolean;
  // G4: False => a loopback (127.0.0.1) caller no longer auto-resolves to admin
  // under the open/no-method default — it must sign in like any other client.
  // Test-mode knob for verifying operator/viewer gating from this machine.
  // Default true; not a secret, passes through redaction unscrubbed.
  trust_loopback?: boolean;
  // Non-secret google fields pass through redaction (the client_secret is blanked).
  google_client_id?: string;
  google_redirect_uri?: string;
  google_hd?: string;
}

// GET /api/auth/methods — the tiny UNAUTHENTICATED "what login UI do I render?"
// signal (auth/local_routes.py). Read by the Login screen BEFORE any session
// exists. `methods == []` ⇒ no login at all (open LAN). `first_run` is true only
// while local is enabled, the first-run flag is on, AND the user store is empty.
export interface AuthMethods {
  methods: string[]; // subset of {"local","google"}
  google_configured: boolean;
  first_run: boolean;
  // A break-glass admin token is configured → the login screen offers the
  // "access token" field. Optional so older payloads/test doubles omit it.
  admin_token_configured?: boolean;
}

// A local user record as returned by the admin user-management routes
// (User.to_public() — auth/users.py). `password_hash` is structurally ABSENT.
export interface User {
  id: string;
  username: string;
  email: string | null;
  role: PrincipalRole;
  enabled: boolean;
  created: number; // epoch seconds
}

// -------------------------------------------------------- multi-night sessions
// Mirrors server sequence/session.py (sessions spec §2/§6).
export interface SessionFrame {
  id: string;
  ts: number;
  night: string;                       // report_id captured under
  target_id: string;
  step_id: string;
  path?: string;                       // ABSENT for principals w/o config.backend (§8)
  thumb: string | null;
  metrics: Record<string, number>;     // hfr, stars, guide_rms, sensor_temp_c, ...
  auto_accepted: boolean;
  override: "accept" | "reject" | null;
}

export interface Session {
  id: string;
  schema_version: number;
  name: string;
  created_ts: number;
  updated_ts: number;
  status: "active" | "dormant" | "complete" | "abandoned";
  plan: SequencePlan;                  // frozen snapshot WITH ids
  nights: string[];
  frames: SessionFrame[];
  auto_resume: boolean;
  // --- S2 (#189, #208; additive, SESSION_SCHEMA still 1). Optional because a
  //     server older than S2 does not send them.
  /** Panels and steps set aside, each with the night it happened under. A
   *  current-night record means "not retried tonight" UNLESS it is
   *  `expired` (#534, H4 orchestrator ruling 2): that one is history too,
   *  and its panel is retried like any other night's. */
  set_aside?: SetAsideRecord[];
  /** Ruling 9's locked angles, by target id: the first solve's angle for an
   *  unframed TARGET, commanded from then on like a planned one. */
  locked_angles?: Record<string, LockedAngle>;
}

/** One `Session.set_aside` entry, as `Session.note_set_aside` writes it. */
export interface SetAsideRecord {
  target_id: string;
  /** null when the whole panel was set aside; a step id for the reject guard. */
  step_id: string | null;
  /** Words only, for the report. */
  reason: string;
  /** The night key (`YYYY-MM-DD`, noon to noon) it was set aside under. */
  night: string;
  /** What set it aside, one word: "centring" | "panel" | "floor" |
   *  "rejects" (#534, H4 orchestrator ruling 2, amended by backlog WP-07
   *  #564). Absent on a record written before H4; only "centring" can
   *  expire. */
  kind?: string;
  /** Unix seconds, the clock time it was set aside, which a "centring"
   *  kind's 45 minute expiry counts from. Absent on a record written
   *  before H4. NOTHING SITE-DERIVED: this is a clock reading, never an
   *  altitude (6.9). */
  ts?: number;
  /** Set once a "centring" set-aside's 45 minutes run out
   *  (`Session.note_set_aside_expired`): the record stays, as history, and
   *  `set_aside_on` no longer reads it, so the panel is tried again
   *  tonight. Absent (never true) on every other kind, and on a record
   *  that has not expired. */
  expired?: boolean;
}

/** One `Session.locked_angles` value, as `Session.lock_angle` writes it. The
 *  first lock wins, so this is the angle every later night commands. */
export interface LockedAngle {
  /** Degrees, CROTA2 convention. 0 is a real angle, never "unset". */
  pa_deg: number;
  /** Unix seconds when the solve that measured it finished. */
  solved_at: number;
  /** Unix seconds when that solve's frame was exposed; null when unknown. */
  exposed_at: number | null;
  /** Which solve measured it, in words, for "where the angle came from". */
  source: string;
}

export interface SessionRow {
  id: string;
  name: string;
  status: "active" | "dormant" | "complete" | "abandoned";
  created_ts: number;
  updated_ts: number;
  nights: number;
  accepted: number;
  total: number;
  auto_resume: boolean;
  /** The id of the session this one WAITS BEHIND, to be armed when that one
   *  COMPLETES (#598, backlog ruling D-04); null or absent when it waits for
   *  nothing. Absent from a server that predates the queue, which reads as no
   *  wait. The shelf reads it through `rowQueuedBehind`, which accepts only a
   *  non-empty string. */
  queued_behind?: string | null;
  /** The mosaics the night shot (#188), one per group, keyed by the group's id
   *  and with its panels' "r-c" labels in grid order. Absent when the plan
   *  holds none, and from a server that predates it. */
  mosaics?: SessionMosaic[];
}

/** One mosaic in a session's list row (server `session.mosaics_of`). */
export interface SessionMosaic {
  id: string;
  name: string;
  panels: string[];
}

/** A session file the store cannot read (#242): corrupt JSON, a file that is
 *  not a valid Session, or one that states no status (#218, H2 orchestrator
 *  ruling 12). `GET /api/sessions` lists it so the operator can see it and
 *  DELETE it; before that, it was invisible and a shell on the rig was the
 *  only way to remove it.
 *
 *  DELIBERATELY NOT A `SessionRow`. It has no counts, no nights and no
 *  auto-resume flag, because the file that would carry them is the thing that
 *  is broken (server `session.py` `_unreadable_row`). Typed apart, a list that
 *  forgot to check `status` cannot draw it as a session with 0 of 0 frames or
 *  offer it RESUME: the compiler refuses the field reads. */
export interface UnreadableSessionRow {
  /** The file's stem: what `DELETE /api/sessions/{id}` addresses. */
  id: string;
  /** The name inside the file when it has one, else the stem. */
  name: string;
  status: "unreadable";
  /** The store's own words for the damage ("not valid JSON", "fails
   *  validation", "it has no status"), shown as sent. Never the parser's
   *  detail: that can quote a frame's absolute path, and viewers read this. */
  unreadable: string;
  /** The FILE's mtime, which the server sorts the row in by. It is not a
   *  session date, so it is not shown as one. */
  updated_ts: number;
}

/** One entry of `GET /api/sessions` as the server sends it. Only the two
 *  session lists read this (`listSessionRows`); everything else reads
 *  `listSessions`, which never returns an unreadable row. */
export type SessionListRow = SessionRow | UnreadableSessionRow;

/** One entry of `GET /api/plans`: a saved plan's headline numbers or, since
 *  #378, a plan FILE this build cannot read as a plan.
 *
 *  AN UNREADABLE ROW IS `{id, name?, status: "unreadable", unreadable, mtime}`
 *  (server `plans.py` `PlanLibrary.list`). The server used to skip such a file,
 *  so a damaged plan looked deleted; it is listed now so it can be seen and
 *  deleted, and `GET /api/plans/{id}` and its export answer it 422. It carries
 *  no `frames`, `integration_min`, `shutter_min` or `targets`, because nothing
 *  was read to count. Those numbers stay typed as present because a plan row
 *  always has them, and the readers written before #378 do arithmetic on
 *  them: EVERY READER MUST ASK `planUnreadableReason` (`lib/planLibrary.ts`)
 *  BEFORE IT READS ONE, and a row it answers for offers DELETE and nothing
 *  else. That is also why this is one type with optional keys rather than a
 *  union like `SessionListRow`. Not yet kept everywhere: the #/next Plan
 *  hub's library (`next/hubs/session/plan/PlanLibrary.tsx`) shows the reason
 *  through `planRowSummary` but still offers LOAD and EXPORT on the row, and
 *  reads the list without `listPlans` (recorded on #378). */
export interface PlanRow {
  /** The file's stem: what GET, export and DELETE address. */
  id: string;
  /** Always a string once `listPlans` has read the row: the server leaves it
   *  out of an unreadable row whose file gives no name a person could read,
   *  and `listPlans` names that row by its id. */
  name: string;
  frames: number;
  /** Light frames only (plans.py `_summarize`, UX #39). */
  integration_min: number;
  /** Every exposure, calibration included. The server has always sent it on a
   *  plan row; nothing on screen reads it yet. */
  shutter_min?: number;
  targets: number;
  /** The FILE's mtime, which the server sorts the list by. */
  mtime: number;
  /** Present only on an unreadable row, and always "unreadable" there: a key
   *  no plan row has. */
  status?: "unreadable";
  /** The server's reason, the same words its 422 carries ("fails validation:
   *  targets.0.steps.0.frame_type: ...", "not valid JSON", "it holds no
   *  plan"). Shown as sent. Read it through `planUnreadableReason`. */
  unreadable?: string;
}

// ------------------------------------------------------------- touch ergonomics
/** The four speed CLASSES a stop can belong to, which is what the pad's shape
 *  glyph encodes (never colour). `pulse`/`fine`/`set` are the three stops that
 *  ship; `ceiling` is a stop that exists only because THIS mount reported a
 *  faster ceiling than the shipped ladder assumed (`hubs/rig/lib/slewStops.ts`,
 *  `Telescope.max_rate_deg_s`). `#/classic` offers the first three and nothing
 *  else, so adding the fourth cannot change what it renders. */
export type SlewRateId = "pulse" | "fine" | "set" | "ceiling";

export interface SlewRateOption {
  id: SlewRateId;
  label: string;
  rateDegS: number;
  pulseMs?: number;
}

export interface MountCaps {
  max_rate_deg_s?: number;
}

export interface TouchSettings {
  hapticsEnabled: boolean;
  touchSizing: "auto" | "on" | "off";
  reverseRa: boolean;
  reverseDec: boolean;
  autoLockMs: null | 180000 | 300000;
}

// ===================================================================== weather
// Sub-project C (weather spec §7): the GET /api/weather + WS `weather` event
// payload. ALL weather data is view.weather-gated server-side (2026-07-17
// decisions wave I2 -- split off view.site_precise so operators see it too;
// WS events are DROPPED for non-holders), so these only ever populate for
// holders (operator + admin). site_lat/site_lon are the one deliberate
// coordinate exception (the radar map needs them to center its tiles) --
// every OTHER coordinate-bearing surface stays view.site_precise-gated
// (admin only), unchanged.
export interface WeatherForecast {
  times: string[];        // ISO-8601 Z, 15-min grid, <= 192 samples (48 h)
  cloud: number[];        // TOTAL cloud cover % — the breach metric
  cloud_low: number[];
  cloud_mid: number[];
  cloud_high: number[];
}

export interface WeatherAstrospheric {
  times: string[];        // ISO-8601 Z, hourly (81 h horizon)
  seeing: (number | null)[];
  transparency: (number | null)[];
  fetched_ts: number | null;
  stale: boolean;         // > 12 h old (two 6-hourly model cycles)
  credits_used_today: number | null;  // 5 credits/call on a 100/day Pro budget
}

export interface WeatherAlert {
  kind: "high_cloud";
  start_iso: string;
  end_iso: string;
  peak_pct: number;
  dominant_layer: "low" | "mid" | "high";
}

export interface WeatherState {
  enabled: boolean;
  fetched_ts: number | null;   // Open-Meteo fetch time (unix s)
  stale: boolean;              // client re-derives FAIL-CLOSED (> 45 min)
  ignore_tonight: boolean;
  threshold_pct: number;
  sustain_minutes: number;
  // Site fix for the radar map (RadarMap.tsx) to center on -- null on the
  // default (0,0) site. The one deliberate exception to "coordinates are
  // view.site_precise-gated everywhere else" (see the module comment above).
  site_lat: number | null;
  site_lon: number | null;
  forecast: WeatherForecast | null;
  astrospheric: WeatherAstrospheric | null;
  alert: WeatherAlert | null;
  // --- surface conditions (server wave S2, 2026-09-10) -----------------------
  // Optional because they are additive: a payload from an older engine, or one
  // whose upstream dropped the hourly block, carries neither and every existing
  // reader keeps working. HOURLY, unlike `forecast`'s 15-minute grid, which is
  // why they have their own `times` instead of sharing that index space.
  surface?: WeatherSurface | null;
  now?: WeatherNow | null;
}

/** Hourly surface observations at the site. Every series is parallel to
 *  `times` and to each other, `null` where the upstream had no value. */
export interface WeatherSurface {
  times: string[];                  // ISO-8601 Z, hourly
  temp_c: (number | null)[];        // 2 m air temperature, Celsius
  dewpoint_c: (number | null)[];    // 2 m dew point, Celsius
  humidity_pct: (number | null)[];  // 2 m relative humidity, %
  wind_kmh: (number | null)[];      // 10 m wind speed, km/h
  /** 10 m wind direction, degrees, METEOROLOGICAL convention: where the wind
   *  comes FROM. Turn it around before drawing an arrow that points downwind. */
  wind_dir_deg: (number | null)[];
  gust_kmh: (number | null)[];      // 10 m gusts, km/h
  /** Estimated cloud base above the site, metres. DERIVED, not observed: the
   *  lifting-condensation approximation 125 m per degree of temperature/dew-
   *  point spread. Says nothing about a layer advected in from elsewhere. */
  cloud_base_m: (number | null)[];
}

/** The surface reading nearest this moment; null when the hourly series does
 *  not cover now (more than an hour away). `ts` is the ISO-Z stamp of the hour
 *  it actually came from -- "nearest" is up to half an hour off. */
export interface WeatherNow {
  ts: string;
  temp_c: number | null;
  dewpoint_c: number | null;
  humidity_pct: number | null;
  wind_kmh: number | null;
  wind_dir_deg: number | null;
  gust_kmh: number | null;
  cloud_base_m: number | null;
}

// ============================================================================
// IMAGE GALLERY (gallery design 2026-08-03). Mirrors the ten /api/gallery/*
// routes 1:1. Read the route docstrings in server/astrodeck/api/app.py before
// changing a field name here — these are the wire shapes, not a view model.
// ============================================================================

/** One row of the capture library. `night` is the NOON-TO-NOON observing night
 *  the frame belongs to, derived server-side from `ts` (its DATE-OBS, else its
 *  mtime) — NOT parsed out of the filename. The default naming template writes
 *  the calendar date, so a 00:10 frame's name says "today" while it belongs to
 *  the night that opened yesterday afternoon; `ts` is returned precisely so the
 *  UI can show what decided that when the two disagree. */
export interface GalleryFrame {
  /** library-relative, forward-slashed: "M42/Light_M42_L_…_0001.fits". The
   *  identity every other gallery route takes. */
  path: string;
  name: string;
  /** target directory, "" for a frame sitting at the library root. */
  folder: string;
  night: string;                 // "YYYY-MM-DD" night key
  /** Capture instant, unix seconds — what the server sorted and derived the
   *  night from. NOT for display: rendering it here formats it in the VIEWER's
   *  timezone, which is the bug `local_date`/`local_clock` exist to close. */
  ts: number;
  /** `ts` in the OBSERVATORY's timezone — "YYYY-MM-DD" and "HH:MM".
   *
   *  Sent by the server rather than derived here because `night` was computed
   *  with the RIG's `localtime`, and a browser on the relay is in its own
   *  timezone. Formatting `ts` client-side would compare London's calendar date
   *  against Arizona's night and announce a rollover on every frame in the
   *  library, at a clock time the frame was never taken at. Both dates have to
   *  be the observatory's or the comparison means nothing. */
  local_date: string;
  local_clock: string;
  target: string;                // OBJECT header, falling back to the folder name
  filter: string;                // "" when the header was unreadable
  frame_type: string;            // "Light" | "Flat" | … ; "" when unknown
  exposure_s: number | null;     // null when the header did not say
  width?: number | null;
  height?: number | null;
  bin_x?: number | null;
  bin_y?: number | null;
  file_version?: string;
  bytes: number;
  mtime: number;
}

export interface GalleryGeometryGroup {
  target: string;
  filter: string;
  frame_type: string;
  width: number | null;
  height: number | null;
  bin_x: number | null;
  bin_y: number | null;
  exposure_s: number | null;
  count: number;
  bytes: number;
}

export interface GalleryFramesPage {
  frames: GalleryFrame[];
  snapshot?: string;
  next_cursor?: string | null;
  /** Counts across the full filter, including frames on later pages. */
  geometry_groups?: GalleryGeometryGroup[];
  geometry_truncated?: boolean;
  /** The WHOLE filtered set, not this page — so a download's size can be shown
   *  without a second round trip. Same resolver the summary route uses. */
  total: number;
  bytes: number;
  offset: number;
  limit: number;
  /** The walk hit its file ceiling: this is a PREFIX of the library, not the
   *  library. Must be said out loud rather than presented as the whole thing. */
  truncated: boolean;
  scan_ms: number;
}

export interface GalleryNight {
  night: string;
  frames: number;
  bytes: number;
}

export interface GalleryNightsResponse {
  /** Tonight's key by the same noon rollover — so "tonight" is highlightable at
   *  01:00, when the calendar date has already moved on and the night has not. */
  current: string;
  nights: GalleryNight[];
  truncated: boolean;
}

/** A per-path refusal. Never merged into the happy path: a selection that
 *  partly failed must not be able to look like a complete one. */
export interface GalleryFailure {
  path: string;
  reason: string;
}

/** `/api/gallery/summary`. Kept as the route's documented shape even though this
 *  UI never calls it: the frames listing already returns `total`/`bytes` for the
 *  whole filtered set from the same server-side resolver, so asking again would
 *  buy a second library walk for two numbers already on the button. The route is
 *  for callers with no listing — a script pricing a stream before committing to
 *  it. See the note in api/gallery.ts. */
export interface GallerySummary {
  count: number;
  bytes: number;
  failed: GalleryFailure[];
}

export interface TrashedFrame {
  /** TRASH-relative, and possibly suffixed "-1" on a name collision. This — not
   *  `original` — is what restore and purge take. */
  path: string;
  original: string;
  bytes: number;
  deleted_at: number;
}

export interface GalleryTrashResult {
  trashed: TrashedFrame[];
  failed: GalleryFailure[];
  bytes: number;
}

export interface TrashItem {
  path: string;                  // trash-relative (the id for restore/purge)
  original: string;              // where it will go back to
  name: string;
  deleted_at: number;
  expires_at: number;            // auto-purge instant (deleted_at + ttl)
  bytes: number;
  /** false when something already occupies `original` — restore would have to
   *  overwrite a live frame, and it never will. */
  restorable: boolean;
}

export interface GalleryTrashListing {
  items: TrashItem[];
  count: number;
  bytes: number;
  ttl_days: number;
}

export interface GalleryRestoreResult {
  restored: { path: string; restored_to: string }[];
  failed: GalleryFailure[];
}

export interface GalleryPurgeResult {
  purged: number;
  bytes: number;
  failed: GalleryFailure[];
}


// ------------------------------------------------------------- remote / relay
// S3: GET /api/remote/status (view.status). `connected` is the TUNNEL's state;
// `via` is how THIS request arrived, which is a different question -- a LAN
// browser reads "direct" while the tunnel is up. Carries no secret: `relay_host`
// is the hostname parsed out of relay_url, never the url and never the device
// token.
export interface RemoteStatus {
  enabled: boolean;
  home_id: string | null;
  relay_host: string | null;
  connected: boolean;
  last_error: string | null;
  since_unix: number | null;
  gen: number | null;
  via: "direct" | "relay";
}


// ------------------------------------------- session files index (S5)
// GET /api/sessions/{id}/files and GET /api/sessions/current/files
// (view.preview, so an operator sees frame grades). The server folds the
// ledger against the plan; no on-disk path appears in this payload in any
// form -- `bytes` is what the file contributes, and `thumb` is a URL onto
// the existing per-frame thumb route, not a location.

export interface SessionFileFrame {
  /** The ledger frame id -- the argument to PATCH
   *  /api/sessions/{id}/frames/{frame_id}, so a row here can be regraded. */
  id: string;
  ts: number;
  /** Size on disk; 0 when the frame was never saved locally or is gone. */
  bytes: number;
  /** The EFFECTIVE verdict: `override` when set, else the auto grade. */
  accepted: boolean;
  override: "accept" | "reject" | null;
  hfr: number | null;
  stars: number | null;
  guide_rms: number | null;
  /** URL of the rendered thumbnail, or null when none exists on disk. */
  thumb: string | null;
}

export interface SessionFilterFiles {
  /** Filter name; "" when the step names no filter, "?" when the frames'
   *  step is no longer in the plan (a dormant session's plan is editable). */
  filter: string;
  count: number;
  accepted: number;
  /** The step's exposure, or the median of the frames' when the step is gone. */
  exposure_s: number;
  bytes: number;
  /** Seconds summed over ACCEPTED frames only. */
  integration_s: number;
  frames: SessionFileFrame[];
}

export interface SessionFilesTotals {
  frames: number;
  accepted: number;
  bytes: number;
  integration_s: number;
}

export interface SessionFilesIndex {
  target: string;
  totals: SessionFilesTotals;
  /** In plan step order; any dangling-step bucket last. */
  by_filter: SessionFilterFiles[];
}

// ============================================================================
// WAVE S7 / U7b - the wire the U7b tasks consume.
//
// Every field here was read off the server tree, and the comment on each block
// names the file and line it came from so a reviewer can check it against the
// code rather than against this file. Where the tree and the wire table in the
// plan disagreed, the tree won and the difference is called out.
//
// A field marked `// S7c` is one the status bus does NOT publish in the working
// tree yet (WAVE2-RULINGS line 63 commissioned it): typed from the plan, and
// optional, so a consumer degrades instead of blanking a screen.
//
// THE RULE FOR THIS WHOLE SECTION: the rig on the other end may be an older
// engine. A required field on an optional wire is how a whole screen goes
// blank, so anything S7L has not landed yet is optional here.
// ============================================================================

// ------------------------------------------------------------- ephemerides
// (D-SKY-1). Server: server/astrodeck/catalog/ephemeris/.

/** One cache's state - what has been downloaded, when, and whether it is old
 *  enough to be worth a warning. Server: `elements.py:247-269 cache_state`.
 *
 *  `age_days` is computed on every read from `fetched_unix`, never stored: a
 *  stored staleness flag is a claim that stops being true the moment the clock
 *  moves and nobody rewrites it. */
export interface EphemerisCacheState {
  which: "satellites" | "comets";
  present: boolean;
  /** Where the file came from ("celestrak", "mpc"), or null when there is none. */
  source: string | null;
  fetched_unix: number | null;
  age_days: number | null;
  /** True when there is no cache AT ALL as well as when the one on disk is old
   *  - `present` is what separates the two. */
  stale: boolean;
  count: number;
  /** THE SERVER'S OWN SENTENCE, and null when the cache is neither absent nor
   *  stale. Render it VERBATIM: the stale notes carry the drift magnitude in
   *  numbers ("a pass time this old can be a minute out") and both of them end
   *  "Refresh them from Sky settings when the rig is online.", which is what
   *  decides where the REFRESH ELEMENTS control lives.
   *  `elements.py:121-129` (absent) and `:132-143` (stale). */
  note: string | null;
}

/** `GET /api/ephemeris/status`. Server: `elements.py:546-552 snapshot`, routed
 *  at `catalog/ephemeris/routes.py:50-57` (`view.status`).
 *
 *  Cache state only - no positions. A status surface that quietly computed one
 *  would be a site-derived answer behind a status capability. */
export interface EphemerisStatus {
  satellites: EphemerisCacheState;
  comets: EphemerisCacheState;
  /** Which fetches are in flight right now. POLL ONLY WHILE THIS IS NON-EMPTY
   *  and stop on the first tick where it is empty. */
  fetching: string[];
  /** which -> the last outcome, as the exception class name for a failure.
   *  Diagnostic; not a sentence to show. */
  last_outcome: Record<string, string>;
}

/** One satellite row from `GET /api/catalog`. Server:
 *  `catalog/ephemeris/satellites.py:421-441`.
 *
 *  THE SOLAR-SYSTEM NAMING CONVENTION, and this is the third row family to use
 *  it: `id` is the LABEL ("ISS (ZARYA)") and `name` is a composed SENTENCE. A
 *  card that printed `name` would print a paragraph.
 *
 *  ALT/AZ USED TO BE WRONG THROUGH `/api/catalog`: the route recomputed both
 *  from the row's RA/Dec for a `view.site_derived` caller, but a satellite's
 *  RA/Dec is GEOCENTRIC (`satellites.py:414-416`) while its alt/az are
 *  TOPOCENTRIC (`:411`), so at 400 km the recompute overwrote the right answer
 *  with one tens of degrees away. S7L landed the `kind == "satellite"` guard
 *  (`api/app.py:7473-7482`) and these are correct again - AS OF THE INSTANT
 *  `ephemeris_unix` names. They decay at about four degrees of sky a second, so
 *  a marker drawn from a cached row is still wrong; see
 *  `next/hubs/sky/finder/targets.ts SATELLITE_MARKERS`. */
export interface SatelliteRow extends CatalogEntry {
  kind: "satellite";
  type: "Satellite";
  /** NULL FOREVER, by ruling 3: there is no open magnitude source for
   *  satellites, and an invented one would be indistinguishable from a measured
   *  one on screen. */
  mag: null;
  norad_id: number;
  alt: number;
  az: number;
  range_km: number;
  sunlit: boolean;
  /** "sunlit" / "penumbra" / "umbra" - the shadow state in the server's word. */
  shadow: string;
  elements_age_days: number;
  ephemeris_unix: number;
}

/** One comet row from `GET /api/catalog`. Server:
 *  `catalog/ephemeris/comets.py:453-490`. Same id/name convention as above.
 *
 *  A comet is served to EVERY caller (`comets.py:511`), unlike a satellite. A
 *  non-holder of `view.site_derived` simply gets no `alt`/`az` and
 *  `topocentric: false` - and a geocentric comet must not be drawn on the
 *  horizon dome at all, because there is no horizon it was computed against. */
export interface CometRow extends CatalogEntry {
  kind: "comet";
  type: "Comet";
  r_au: number;
  delta_au: number;
  /** null when the elements carry no epoch to age against. */
  elements_age_days: number | null;
  ephemeris_unix: number;
  /** False = computed from the centre of the Earth. `alt`/`az` are then ABSENT,
   *  not zero. */
  topocentric: boolean;
  /** Why it fell back to geocentric, in the server's words, or null. */
  geocentric_reason: string | null;
}

/** One visible pass. Server: `catalog/ephemeris/passes.py:291-306`.
 *
 *  Times are unix seconds, azimuths degrees, refined to one second against the
 *  exact horizon. A pass clipped by the edge of the search window keeps the
 *  window's own boundary rather than an invented crossing. */
export interface SatellitePass {
  norad_id: number;
  name: string;
  start_unix: number;
  peak_unix: number;
  end_unix: number;
  start_az: number;
  peak_az: number;
  end_az: number;
  max_alt_deg: number;
  duration_s: number;
  /** 0..1, the fraction of the pass the satellite is in sunlight. Render it as
   *  WORDS: it is a fraction of THIS pass, and a bare percentage is a
   *  percentage of nothing. 1 = sunlit throughout, 0 = in shadow the whole pass
   *  and therefore not visible. */
  sunlit_fraction: number;
  /** When it crosses into / out of the Earth's shadow, or null when it does not
   *  cross within the pass. Both null with a fraction between 0 and 1 is a real
   *  case (the crossing sits outside the refined window) - say "partly sunlit"
   *  rather than computing a number out of nulls.
   *
   *  ORDER MATTERS when both are present: `leaves` before `enters` means the
   *  satellite ROSE in the Earth's shadow and came out of it part-way across,
   *  which is the opposite advice from the other way round. */
  enters_shadow_unix: number | null;
  leaves_shadow_unix: number | null;
  /**
   * The window worth going outside for: up AND sunlit AND the sky dark,
   * bisected the same way the horizon crossings are (`passes.py`).
   *
   * NOT the same as `start_unix`/`end_unix`, which are the horizon crossings
   * and stay exactly that. A pass that rises into the Earth's shadow is above
   * the skyline for ten minutes and visible for four, and a card that showed
   * the ten would send someone out at the wrong time.
   *
   * OPTIONAL because they are additive: an engine older than the release that
   * added them sends neither, and a client must render the horizon pair in
   * that case rather than a blank. Treat a half-answer (one field, or an end at
   * or before the start) as absent.
   */
  visible_start_unix?: number | null;
  visible_end_unix?: number | null;
  elements_age_days: number;
}

/** `GET /api/satellites/passes`. Server: `passes.py:255-259`, routed at
 *  `catalog/ephemeris/routes.py:78-110` (`view.site_derived` for the WHOLE
 *  route; a non-holder gets 403, not an empty list).
 *
 *  THE TREE WINS over the wire table in wave-s7.md:108, which omits `elements`:
 *  it is `cache_state` again, and it is the staleness source for the passes
 *  list.
 *
 *  OFF THE EVENT LOOP and thousands of SGP4 evaluations - DO NOT POLL IT.
 *  Fetch once per lock. */
export interface PassesResponse {
  passes: SatellitePass[];
  /** Which horizon the crossings were measured against. */
  horizon_source: string;
  elements: EphemerisCacheState;
  /** The server's own sentences (no elements, stale elements, the site unset).
   *  Render verbatim. */
  notes: string[];
}

// -------------------------------------------------------------- SER video
// (D-RIG-1). Server: server/astrodeck/imaging/video.py + video_routes.py.

/** A subframe, in UNBINNED sensor pixels, with the binning that applies to it.
 *  The server rounds a request onto `lcm(caps.roi_align, bin)`
 *  (`video.py:133-160 align_roi`), so the ROI on a RESPONSE is authoritative and
 *  the one the client asked for is only a request. */
export interface VideoRoi {
  x: number;
  y: number;
  w: number;
  h: number;
  bin: number;
}

/** The states a recording moves through, the two it ends on, and the idle
 *  shape's own word. Server: `video.py` (`TERMINAL_STATES`, `IDLE_STATUS`). */
export type VideoRecordingState =
  | "idle"
  | "arming"
  | "recording"
  | "finalising"
  | "done"
  | "cancelled"
  | "failed";

/** `GET /api/capture/video`. Server: `video.py:241-253` (live) and
 *  `video.py:255-262 IDLE_STATUS` (before anything has run).
 *
 *  THE IDLE SHAPE IS SMALLER THAN THE LIVE ONE, which is why five of these are
 *  optional: `requested_fps`, `actual_fps`, `clamped`, `clamp_reason` and
 *  `camera` exist only once a recording has been prepared.
 *
 *  `fps` AND `actual_fps` ARE DIFFERENT NUMBERS AND MUST NOT SHARE A LABEL.
 *  `fps` is MEASURED - frames divided by elapsed, the rate achieved so far
 *  (`video.py:225-229`). `actual_fps` is the PLAN - what the recorder decided it
 *  could deliver after clamping the request. A screen that showed one under the
 *  other's caption would report a healthy recording as a slow one, or the
 *  reverse. */
export interface VideoState {
  /** `state` is not terminal. The one field to gate a poll on. */
  active: boolean;
  id: string | null;
  state: VideoRecordingState;
  frames: number;
  target_frames: number;
  elapsed_s: number;
  /** MEASURED frames per second so far. See the block comment above. */
  fps: number;
  dropped: number;
  bytes: number;
  /** null in the idle shape. */
  roi: VideoRoi | null;
  /** What the caller asked for. */
  requested_fps?: number;
  /** What the recorder PLANNED after clamping. See the block comment above. */
  actual_fps?: number;
  clamped?: boolean;
  /** The server's sentence for the clamp. Show it whenever `clamped`: a file
   *  slower than the one that was asked for is news, and delivering it silently
   *  is the failure the field exists to prevent. */
  clamp_reason?: string | null;
  camera?: string;
  started_ts: number | null;
  finished_ts: number | null;
  error: string | null;
}

/** The `video` bus event, published at about 2 Hz while recording. Server:
 *  `video.py:231-240 event()`. A STRICT SUBSET of VideoState with one field of
 *  its own: `path`, which is non-null only in the `done` event. */
export interface VideoEvent {
  id: string;
  state: VideoRecordingState;
  frames: number;
  target_frames: number;
  elapsed_s: number;
  /** MEASURED, like `VideoState.fps`. */
  fps: number;
  dropped: number;
  bytes: number;
  /** Capture-root-relative, and null until the file is closed. */
  path: string | null;
}

/** 202 from `POST /api/capture/video`. Server: `video.py:345-360 start`.
 *
 *  The tree also carries `roi`, which the wire table at wave-s7.md:113 omits:
 *  it is the ALIGNED subframe, and it is what the picker should display once a
 *  recording starts. */
export interface VideoStarted {
  started: "video";
  id: string;
  target_frames: number;
  actual_fps: number;
  clamped: boolean;
  clamp_reason: string | null;
  est_bytes: number;
  roi: VideoRoi;
}

/** `POST /api/capture/video/stop`. Server: `video.py:362-376 stop`.
 *  `cancelled: false` with a non-null id is the "it had already finished"
 *  answer, not a failure. */
export interface VideoStopped {
  cancelled: boolean;
  id: string | null;
  frames: number;
  bytes: number;
}

/** One row of `GET /api/captures/video`. Server: `video.py:580-592`. Newest
 *  first. `roi` is null for a file whose sidecar and header are both
 *  unreadable. */
export interface VideoRecording {
  id: string;
  ts: number;
  bytes: number;
  frames: number;
  /** The ACHIEVED rate recorded in the sidecar; 0 when it is unknown. */
  fps: number;
  roi: VideoRoi | null;
  camera: string;
  /** Is there a `<id>.stack.png` beside it? Gates the stack preview and the
   *  QUICK STACK label. */
  has_stack: boolean;
}

/** 202 from `POST /api/captures/video/{id}/stack`. Server:
 *  `video_routes.py:204-215`. The RESULT arrives on the `video_stack` bus
 *  event, not here. */
export interface VideoStackStarted {
  started: "video_stack";
  id: string;
}

/** The `video_stack` bus event. Server: `video.py:627-641`. `done` is the only
 *  state that carries the tally. A NON-BLOCKING lane (`hub.py:346-352`):
 *  stacking touches no device, so it must never read as "the camera is busy". */
export interface VideoStackEvent {
  state: "running" | "done" | "cancelled" | "failed";
  id: string;
  keep_pct?: number;
  frames?: number;
  kept?: number;
  aligned?: number;
  /** Capture-root-relative. */
  path?: string;
  error?: string;
}

// --------------------------------------------------------------- planning
// (D-FU-1). Server: server/astrodeck/planning.py + config.py:1094-1189.

/** What the quick-plan sheet was left set to, so the next night opens where the
 *  last one did. Server: `config.py:1094-1152 QuickDefaults`.
 *
 *  Remembered rather than defaulted because the answer is a property of the rig
 *  and the operator, not of the software: which filters this wheel has, how long
 *  this f/5 refractor needs per sub, whether this operator dithers. */
export interface QuickDefaults {
  /** Hours the quick plan runs. IGNORED when `dawn` is set. 0 < h <= 24. */
  hours: number;
  /** "until dawn" was CHOSEN, and it is a different thing from a number of
   *  hours: dawn is a different length every night, so remembering the hours it
   *  happened to work out to last time would silently shorten or overrun
   *  tonight. */
  dawn: boolean;
  /** Per-slot "shoot this filter", keyed by WHEEL SLOT NAME. ABSENT MEANS
   *  CHECKED - a wheel that gains a slot, or a rig whose slot names are
   *  re-typed, must not silently drop the new filter out of every plan. */
  on: Record<string, boolean>;
  /** Per-slot exposure in seconds, keyed the same way. FINITE POSITIVES ONLY;
   *  the server rejects NaN explicitly (`config.py:1145-1151`), because NaN
   *  survives float() and every bound pydantic can express and then reaches the
   *  camera as a NaN. */
  exp: Record<string, number>;
  /** The sheet's other toggles (dither, autofocus, and whatever it grows), keyed
   *  by name so this block does not have to move when the sheet does. */
  extras: Record<string, boolean>;
  /** Dither every N frames, 0 = never. NOTE THE SPELLING: the wire key is
   *  `dither_n` and the shipped localStorage key was `ditherN`; the migration in
   *  T-U7b-11 crosses that gap. 0..100. */
  dither_n: number;
  /** Has anything ever been learned here? Without it an operator who genuinely
   *  wants every filter unchecked is indistinguishable from a rig that has never
   *  had a quick plan built on it, and the sheet cannot tell whether to seed
   *  itself from the wheel or to honour the empty maps.
   *
   *  IT IS THE CLIENT'S FLAG. `PUT /api/planning` never sets it implicitly
   *  (`planning.py:190-198`) - the sheet that learns the defaults sends it. */
  learned: boolean;
}

/** `GET /api/planning` (`view.status`) and the answer to `PUT /api/planning`
 *  (`control.capture`, NOT relay-fenced). Server: `config.py:1154-1189
 *  PlanningConfig`, routed at `planning.py:173-180` and `:182-205`. */
export interface PlanningConfig {
  quick: QuickDefaults;
  /** The operator's shortlist of target ids, IN THEIR ORDER. A list and not a
   *  set: the order is the shortlist's running order, and re-sorting it would
   *  throw away the only thing the user actually did. At most 200 entries, each
   *  1..64 characters after trimming; duplicates are dropped SILENTLY (a
   *  double-tap on "add" is not an error), while an empty or over-long id is a
   *  422. */
  pool: string[];
}

/** A PARTIAL planning update. Both blocks are optional, and the two of them
 *  merge by DIFFERENT rules - see `putPlanning` in api/planning.ts, which is the
 *  only place that should build one. */
export interface PlanningPatch {
  quick?: Partial<QuickDefaults>;
  pool?: string[];
}
