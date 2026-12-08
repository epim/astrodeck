// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// LiveScreen.tsx - MONITOR - LIVE. The 3 a.m. glance.
//
// Read order is the order the questions get asked: is the night OK (health
// strip), is anything wrong right now (incident-shaped cards), is the camera
// still landing frames (stall strip), is the guiding holding (trace), and then
// the six numbers that decide whether to go back to bed.
//
// WHAT THIS SCREEN REUSES RATHER THAN REBUILDS, and why each one is a defect
// already paid for:
//   HealthStrip/deriveHealthIssues  the Tier-2/1/0 ladder, pure and DOM-free.
//   GuideGraph/GuideScatter/RmsVerdict  fixed +-4" scale, RA solid / DEC dashed,
//                                  and a `stale` that downgrades the verdict
//                                  regardless of the number.
//   PreviewTile                    the two-tier fetch: DISPLAY bytes first,
//                                  160 px thumb only on a 404. Reversing that
//                                  was a 4x-stretched thumbnail on every rig.
//   ThermometerBar                 degrades to LED + word when the camera
//                                  cannot report cooler power.
//   LiveTrendStrip                 four trends over ONE ring, not two.
//
// The weather panels are mounted by the CALLER's cap gate (they do no cap check
// of their own), and only at tablet/desktop: on a phone the WEATHER hub is one
// tab away and the design gives Monitor no weather block (plan §F.10).
//
// The cap gate is not the only gate the radar needs. `RadarMap` takes no props
// and reads the weather slice itself, but it does NOT check `weather.enabled`:
// mounted with weather switched off it lays out a tile grid and fires a
// `/api/weather/tile/...` request per cell, every one of which the server
// answers `{"detail":"weather disabled"}`, and its own TTL timer keeps re-firing
// them for as long as the component stays mounted - which on this screen is the
// whole night. `WEATHER · RADAR` already refuses to mount it for exactly that
// reason (`hubs/weather/radar/RadarScreen.tsx:44-68`); this screen asks the same
// question, in the same words, so the two mounts of one component cannot
// disagree about when it is allowed to fetch.

import { useCallback, useEffect, useMemo, useRef, useState, type JSX } from "react";
import { u } from "../../../../lib/base";
import {
  useStore, useSeq, useStatus, useCamera, useMount, useGuideRecent, useGuideRms, useLiveness,
  usePreview, useLogs, useSafety, useNight, useWsConnected, useTelemetryStale, useWeather,
  useBackendLinks, useBootConnectFailed, useProviders, usePhotometry, useSnapshotPreviewId,
} from "../../../../store";
import { newestPreviewId, showingLivePreview } from "../../../../lib/lastFrameId";
import { snapshotStamp } from "../../../../ws";
import { accessPhrase, useCan, useCanViewWeather } from "../../../../lib/caps";
import { believedPointing } from "../../../../lib/slewController";
import { useLock } from "../../../lib/gateHook";
import { explainLock } from "../../../shell/explain";
import {
  deriveHealthIssues, HealthStrip, LiveTrendStrip, PreviewTile, RmsVerdict, ThermometerBar,
  useReducedMotion,
} from "../../../../components/monitor";
import { GuideGraph, GuideScatter } from "../../../../components/graphs";
import { pushLiveSample, type LiveSample } from "../../../../lib/reportChart";
import {
  moreSubsForSnrMultiple, skyElectronsPerSub, skyLimitedSubSeconds, skyRateEPerSec,
  subLengthVerdict, subNoise,
} from "../../../../lib/photometry";
import { frameIsLive, GUIDE_STALE_S, THUMB_BRIGHTNESS_NIGHT_DEFAULT } from "../../../../lib/eta";
import { humanizeLog } from "../../../../lib/humanize";
import { diagnoseFailure } from "../../../../lib/troubleshoot";
import { fmtLogTime } from "../../../../lib/logFormat";
import { getDomeState, type DomeState } from "../../../../api/backends";
import SkyConditionsPanel from "../../../../components/weather/SkyConditionsPanel";
import RadarMap from "../../../../components/weather/RadarMap";
import { WEATHER_OFF_HINT, WEATHER_OFF_TITLE } from "../../weather/conditions/verdict";
import type { MonitorSnapshot, PreviewInfo } from "../../../../types";
import { ActionButton, Card, Label, Mono, Pill, Segmented } from "../../../ui";
import { nav } from "../../../router";
import { useBreakpoint } from "../../../breakpoint";
import { useIncidents } from "../../../shell/useIncidents";
import { monState } from "../monState";
import { VitalsBand } from "./VitalsBand";
import { StallStrip, FailureCard } from "./StallStrip";
import { InterruptedRunCard, RunArmedCard, RunControls } from "./RecoveryCards";
import { RunProgress } from "./RunProgress";
import { LockControls } from "./LockControls";

const THUMB_KEY = "astrodeck-monitor-thumb-brightness";

function loadThumbBrightness(night: boolean): number {
  try {
    const raw = localStorage.getItem(THUMB_KEY);
    if (raw != null) {
      const n = Number(raw);
      if (Number.isFinite(n) && n >= 0.2 && n <= 1) return n;
    }
  } catch { /* unavailable */ }
  return night ? THUMB_BRIGHTNESS_NIGHT_DEFAULT : 1;
}

/** CLIP only when the linear stats hit the driver's `full_well` - NOT a
 *  hardcoded 65535, because a 12/14-bit-in-16-bit CMOS saturates well below
 *  full scale. (`MonitorView.tsx:1402-1406`.) */
function isClipping(p: PreviewInfo | null): boolean {
  if (!p) return false;
  const fw = p.full_well;
  return p.data_is_linear && fw != null && p.stats.max >= fw;
}

/** How old the forecast behind the cloud plot is. `stale` is the store's own
 *  fail-closed re-derivation (> 45 min), so it wins over the arithmetic: a
 *  clock that disagrees with the flag the engine acts on would be worse than no
 *  clock at all. Null `fetched_ts` is the cold-load case and says so rather
 *  than printing "0m old" over a chart drawn from nothing. */
export function weatherAgeLine(
  fetchedTs: number | null,
  stale: boolean,
  nowMs: number,
): string {
  if (fetchedTs == null) return "no fetch yet";
  const mins = Math.max(0, Math.round((nowMs / 1000 - fetchedTs) / 60));
  return stale ? `${mins}m old - stale` : `${mins}m old`;
}

/** SUB QUALITY - is this exposure long enough for this sky?
 *
 *  Gated on `data_is_linear` AND a filled photometry profile, so a NINA frame
 *  (a decoded 8-bit copy, unmeasurable) and an inert profile each say WHICH of
 *  the two is missing rather than printing a number derived from neither. The
 *  arithmetic is `lib/photometry.ts`'s, the same core Capture's Suggest and the
 *  plan editor's advisory chips use - there is no second implementation. */
function SubQuality({ preview, framesDone }: {
  preview: PreviewInfo | null;
  framesDone: number;
}): JSX.Element {
  const profile = usePhotometry();
  const linear = !!preview && preview.data_is_linear;
  const filled = profile.egain > 0 && profile.readNoiseE > 0;

  let body: JSX.Element;
  if (!linear) {
    body = <Mono size={10.5} tone="dim">no linear frame - a decoded preview cannot be measured</Mono>;
  } else if (!filled) {
    body = (
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        <Mono size={10.5} tone="dim">
          Sub SNR needs this camera&apos;s gain and read noise.
        </Mono>
        <ActionButton kind="secondary" onPress={() => nav.go("/rig/capture")}>
          ADD GAIN AND READ NOISE
        </ActionButton>
      </div>
    );
  } else {
    const p = preview as PreviewInfo;
    const skyE = skyElectronsPerSub(p.stats.median, profile.biasAdu, profile.egain);
    const noise = subNoise(skyE, profile.readNoiseE);
    const skyLimitedS = skyLimitedSubSeconds(profile.readNoiseE, skyRateEPerSec(skyE, p.exposure_s));
    const verdict = subLengthVerdict(p.exposure_s, skyLimitedS);
    body = (
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        <Mono size={10.5}>
          {noise.totalNoiseE.toFixed(1)} e- total noise · {(noise.readFraction * 100).toFixed(0)}% of it read noise
        </Mono>
        <Mono size={10.5} tone="dim">
          sky-limited {skyLimitedS != null ? `${Math.round(skyLimitedS)}s` : "--"} vs {p.exposure_s}s actual
        </Mono>
        <Mono size={10.5} tone={verdict === "too_short" ? "warn" : verdict === "good" ? "good" : "dim"}>
          {verdict === "too_short" ? "read-noise limited - the subs are shorter than this sky needs"
            : verdict === "good" ? "sky-limited - this length is right for tonight"
              : verdict === "long" ? "longer than this sky needs"
                : "not enough signal to judge the length"}
        </Mono>
        {framesDone > 0 && (
          <Mono size={10} tone="dim">
            +{moreSubsForSnrMultiple(framesDone, 2)} subs would double the stack SNR
          </Mono>
        )}
      </div>
    );
  }

  return (
    <Card padding={12} data-testid="monitor-subquality">
      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <Label>SUB QUALITY</Label>
        {body}
      </div>
    </Card>
  );
}

/** One coarse ticker for the derived liveness text ("last frame N ago", the
 *  countdowns). 1 s, not per-frame: everything it feeds is seconds-resolution. */
function useCoarseTick(): number {
  const [n, setN] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setN(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  return n;
}

export function LiveScreen(): JSX.Element {
  const nowMs = useCoarseTick();
  const bp = useBreakpoint();
  const seq = useSeq();
  const status = useStatus();
  const camera = useCamera();
  const mount = useMount();
  const believed = believedPointing(mount);
  const preview = usePreview();
  const liveness = useLiveness();
  const guideRecent = useGuideRecent();
  const guideRms = useGuideRms();
  const logs = useLogs();
  const safety = useSafety();
  const weather = useWeather();
  const night = useNight();
  const wsConnected = useWsConnected();
  const telemetryStale = useTelemetryStale();
  const backendLinks = useBackendLinks();
  const bootConnectFailed = useBootConnectFailed();
  const providers = useProviders();
  const canSeeWeather = useCanViewWeather();
  const reducedMotion = useReducedMotion();
  const incidents = useIncidents(nowMs);

  const state = seq.state;
  const runActive = state === "running" || state === "holding" || state === "paused"
    || state === "aborting";
  const progress = seq.progress;

  // ----- cold-load hydration (one shot, non-fatal; MonitorView.tsx:252-277).
  // Reopening the dashboard mid-run showed LAST FRAME as an empty black box
  // captioned NO FRAME YET with dozens of frames already on disk, because
  // `preview` only ever arrives over the WS on the NEXT frame. The snapshot
  // carries `preview_id`; the tile shows it as STALE - which is the truth: it
  // is the last frame, not a live one.
  //
  // THE ID LIVES IN THE STORE, NOT HERE (#399). This screen used to keep it in
  // local state, read once on mount, and a reconnect never read it again: the
  // phone sat on NO FRAME YET at 50/105 frames while the rig served frame 535.
  // ws.ts now reads the snapshot on every connect, reconnect and relay gap and
  // records the id in `snapshotPreviewId`; this mount read writes to the same
  // field, so a page opened long after the socket came up still asks the rig.
  //
  // THE STAMP IS TAKEN BEFORE THE FETCH (#476, S7 orchestrator ruling 3). The
  // socket keeps delivering while this read is in flight, and the server builds
  // its answer when the request reaches it, so a live event handled after the
  // request went out is newer than the answer. Applied on arrival, the answer
  // wrote the older state over it: a run's `complete`, published once and
  // never again, went back to `running`, and PAUSE and STOP came back for a
  // run that had ended. So each part is applied only while no live event of
  // its type has been handled since the send, the rule ws.ts's
  // rehydrateFromSnapshot and the classic Monitor's first read obey; ws.ts's
  // snapshotStamp says why it counts events rather than timing them.
  const snapshotPreviewId = useSnapshotPreviewId();
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const stamp = snapshotStamp();
        const res = await fetch(u("/api/monitor/snapshot"));
        if (!res.ok) return;
        const snap = (await res.json()) as Partial<MonitorSnapshot>;
        if (cancelled) return;
        const ts = Date.now() / 1000;
        const st = useStore.getState();
        if (snap.status && stamp.fresh("status")) st.handleEvent({ type: "status", data: snap.status as unknown as Record<string, unknown>, ts });
        if (snap.sequence && stamp.fresh("sequence")) st.handleEvent({ type: "sequence", data: snap.sequence as unknown as Record<string, unknown>, ts });
        // Only ever RAISES the field. This read can resolve after a newer one
        // ws.ts made at connect, and an older answer must not pull the tile
        // back. (ws.ts itself replaces: a restarted server counts from 1, and
        // a restart always drops the socket, so a connect read sees it first.)
        if (snap.preview_id != null) {
          st.setSnapshotPreviewId(newestPreviewId(useStore.getState().snapshotPreviewId, snap.preview_id));
        }
      } catch { /* offline - the WS fills this in on the next frame */ }
    })();
    return () => { cancelled = true; };
  }, []);

  // ----- the roof (UX-2026-07-26 #27). Polled at the same 15 s MonitorView
  // used; only rendered when a dome actually exists, so a rig without one never
  // grows a permanent "no roof" row.
  const [dome, setDome] = useState<DomeState | null>(null);
  useEffect(() => {
    let live = true;
    const tick = () => {
      getDomeState()
        .then((d) => { if (live) setDome(d); })
        .catch(() => { /* no dome route / offline - the row stays hidden */ });
    };
    tick();
    const id = window.setInterval(tick, 15000);
    return () => { live = false; window.clearInterval(id); };
  }, []);
  const roofAlarm = !!dome?.connected && runActive && (dome.shutter ?? "unknown") !== "open";

  // ----- one live ring, shared by the trend strip (MonitorView.tsx:225-241).
  const liveRing = useRef<LiveSample[]>([]);
  const lastSubId = useRef<number | null>(null);
  if (preview && preview.id !== lastSubId.current) {
    lastSubId.current = preview.id;
    liveRing.current = pushLiveSample(liveRing.current, {
      t: Date.now(),
      hfr: preview.hfr ?? null,
      stars: preview.stars ?? null,
      rms: guideRms?.rms_total ?? null,
      temp: camera?.temperature ?? null,
    }, 40);
  }

  // ----- run-start anchor for the failure card's log excerpt. There is no
  // run-start field on the wire, but `progress.elapsed_s` is server-computed,
  // so while the run is live the start instant is `now - elapsed`. FREEZE it at
  // the terminal state (elapsed stops advancing, so `now - elapsed` would drift
  // later and later after the fact). Null until a run is observed live: a page
  // opened after the run ended can attribute nothing, and quoting a DIFFERENT
  // run's lines inside a failure card invents an event that never happened.
  const runStartedAtRef = useRef<number | null>(null);
  if (state === "idle") runStartedAtRef.current = null;
  else if (runActive && progress) runStartedAtRef.current = Date.now() / 1000 - progress.elapsed_s;

  const [thumbBrightness, setThumb] = useState(() => loadThumbBrightness(night));
  const setBrightness = useCallback((v: number) => {
    setThumb(v);
    try { localStorage.setItem(THUMB_KEY, String(v)); } catch { /* unavailable */ }
  }, []);

  const frameAgeMs = liveness.frame != null ? nowMs - liveness.frame : null;
  const guideAgeMs = liveness.guide != null ? nowMs - liveness.guide : null;
  const guideStale = guideAgeMs != null && guideAgeMs > GUIDE_STALE_S * 1000;
  const live = frameIsLive(frameAgeMs, progress?.current_exposure_s);
  // The NEWER of the live event and the snapshot, the classic Monitor's rule
  // (lib/lastFrameId.ts). Taking the live event first left the tile on the
  // frame before a drop until the next exposure. The live event's LIVE badge,
  // HFR, stars and age are shown only when they describe the frame on screen.
  const shownPreviewId = newestPreviewId(preview?.id, snapshotPreviewId);
  const shownIsLive = showingLivePreview(shownPreviewId, preview?.id);
  const previewMeta = useMemo(
    () => (preview ? `${preview.exposure_s}s · g${preview.gain} · ${preview.binning}x` : undefined),
    [preview],
  );

  // UX-2026-07-26 #23: the strip raises a red "Sequence aborted" for ANY
  // aborted state, so holding STOP lit the "is my night OK?" verdict red for
  // the one event that is not a problem - the operator's own decision. Feed the
  // helper only what applies; the abort is still stated by the failure card.
  const stoppedByUser = state === "aborted"
    && !!diagnoseFailure(seq.detail, { state }).userInitiated;

  const healthIssues = useMemo(
    () => deriveHealthIssues({
      safety,
      weather,
      disk: status?.disk,
      // The meridian block is a property of a RUN: with no plan loaded the hub
      // reports `flip_disabled` simply because there is no plan to enable it
      // on, and the strip then shouted "Meridian flip disabled" at an idle rig
      // forever. Feed it only while a run is in flight.
      // This gate got LOUDER to remove, so it is now load-bearing rather than
      // merely tidy: a principal without view.site_derived reads
      // `hours_to_flip: null` (redact.py), which lib/health.ts now raises as a
      // tier-2 sticky red banner instead of an amber chip. Drop the gate and
      // every viewer of an idle rig gets that banner, permanently.
      meridian: runActive ? status?.meridian : null,
      ninaLink: status?.nina_link,
      backendLinks,
      bootConnectFailed,
      providers,
      seqState: stoppedByUser ? undefined : state,
      endReason: stoppedByUser ? undefined : seq.end_reason,
      endCause: stoppedByUser ? undefined : seq.end_cause,
      wsConnected,
      telemetryStale,
      // #894: the sun watch's own state, so "Night looks OK" cannot print
      // while the net under the tube is blind or standing down.
      sunWatch: status?.sun_watch,
      mountConnected: !!status?.connected?.telescope?.connected,
    }),
    [safety, weather, status, backendLinks, bootConnectFailed, providers, state, seq.end_reason,
      seq.end_cause, wsConnected, telemetryStale, runActive, stoppedByUser],
  );
  // Mirrors the server's own gate (weather.py tick: `enabled and not
  // site.is_default`) - an enabled monitor on a default (0,0) site fetches
  // nothing, so it is just as unwatched.
  const weatherCfgEnabled = useStore((s) => s.config?.weather?.enabled);
  const siteIsDefault = useStore((s) => s.config?.site?.is_default);
  const weatherMonitored = !!weatherCfgEnabled && !siteIsDefault;

  // The RADAR screen's gate, copied whole: `weather` absent is the cold-load
  // case and `enabled: false` is the operator's own decision, and neither one
  // may fetch a tile. `weatherMonitored` above is a DIFFERENT question (is
  // anything watching?) and is not a licence to fetch - a default (0,0) site
  // leaves it false while the tiles would still be requested.
  const radarOff = !weather || !weather.enabled;
  // `useCan`, NOT `useLock`. This button opens a LOCAL sheet - it issues
  // nothing - and `lockReason` ranks a dropped link above everything else, so
  // the gate answered "the rig is not reachable" and sealed the one door to the
  // switch that turns weather back on. The capability is still named, because
  // the sheet behind it does write. (The same call the USERS screen's two rows
  // make, for the same reason; see `UsersScreen.tsx`'s header.)
  const canWeatherSettings = useCan("config.site_optics");
  const weatherSettingsReason = canWeatherSettings
    ? null
    : `Changing the weather settings needs ${accessPhrase("config.site_optics")}.`;

  const [trace, setTrace] = useState<"trace" | "scatter">("trace");
  const guideLock = useLock({ needsRole: "guider" });
  const recentLog = useMemo(() => [...logs].reverse().slice(0, 6), [logs]);

  // `rms_total` defaults to 0.0 on the server BEFORE the first sample
  // (GuideStats in guide/base.py) - it is never null, so a session that has
  // not guided yet reports the same 0.0 a perfectly-guiding session would
  // envy. The wire carries no sample count either. `recent` is the one signal
  // that distinguishes "nothing measured" from "measured and it is zero", so
  // gate on its length rather than trust the number - an empty ring means no
  // RMS exists yet, not a good one.
  const guideHasSamples = guideRecent.length > 0;
  const guideRmsValue = guideHasSamples ? guideRms?.rms_total ?? null : null;

  return (
    <div data-testid="monitor-live" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      {/* ------------------------------------------------------------- title */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 2, minWidth: 0 }}>
          <Label size={11}>MONITOR</Label>
          <Mono size={10} tone="dim">
            {monState({
              state,
              target: seq.target,
              incidentTitle: incidents.length > 0 ? incidents[0].title : null,
            })}
          </Mono>
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center", flexShrink: 0 }}>
          <LockControls />
          <ActionButton
            kind="secondary"
            onPress={() => nav.go("/session/gallery")}
            data-testid="monitor-gallery"
          >
            GALLERY &rsaquo;
          </ActionButton>
        </div>
      </div>

      {/* ------------------------------------------------------ health strip */}
      <div data-testid="monitor-health">
        <HealthStrip
          issues={healthIssues}
          weatherMonitored={weatherMonitored}
          onEnableWeather={canSeeWeather ? () => nav.sheet("weatherSettings") : undefined}
        />
      </div>

      {roofAlarm && (
        <div role="alert" data-testid="monitor-roof">
          <Card tone="accent" padding={12}>
            <Mono size={11} tone="bad">
              The roof is not open and a run is live - the shutter reads {dome?.shutter ?? "unknown"}.
            </Mono>
          </Card>
        </div>
      )}

      {/* #633, the #24 is_default class (WP-75 guarded VitalsBand.tsx's TO
          DAWN tile the same way): `mount.alt` is measured against the
          PLACEHOLDER (0,0) site when none is saved, so with no site saved
          this is a fact about the Gulf of Guinea, not this rig, and the
          banner must not judge the horizon from it. `siteIsDefault` is
          already read above for `weatherMonitored`. And with the mount not
          knowing where it points (#791, #144) its altitude is the HOME
          reading, the pole, so `believedPointing` withholds it here too. */}
      {believed && !siteIsDefault && believed.alt < 0 && (
        <Pill tone="warn" data-testid="monitor-below-horizon">
          the mount is pointing below the horizon
        </Pill>
      )}

      {/* --------------------------------------------- run state and controls */}
      <RunArmedCard />
      <InterruptedRunCard />
      <FailureCard runStartedAtS={runStartedAtRef.current} />
      {/* How far along, which target, when it ends. It sits ABOVE the controls
          because the answer to "should I press STOP" is on it. */}
      <RunProgress />
      <RunControls />
      <StallStrip nowMs={nowMs} />

      {/* --------------------------------------------------------- guiding */}
      <Card padding={12} data-testid="monitor-guiding">
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <Label>GUIDING · RMS &Prime;</Label>
            <Mono size={11}>
              {guideRmsValue != null ? `${guideRmsValue.toFixed(2)}" total` : "no RMS yet"}
            </Mono>
          </div>
          <Segmented
            label="Guiding view"
            options={[{ value: "trace", label: "TRACE" }, { value: "scatter", label: "SCATTER" }]}
            value={trace}
            onChange={setTrace}
            data-testid="guide-view"
          />
          {guideRecent.length >= 3 ? (
            trace === "trace"
              ? <GuideGraph samples={guideRecent} />
              : <div style={{ display: "flex", justifyContent: "center" }}>
                  <GuideScatter samples={guideRecent} />
                </div>
          ) : (
            <Mono size={10.5} tone="dim" data-testid="guide-empty">
              {guideLock.lockedReason ?? "no guide samples yet"}
            </Mono>
          )}
          <RmsVerdict rms={guideRmsValue} stale={guideStale} />
        </div>
      </Card>

      {/* ---------------------------------------------------------- vitals */}
      <VitalsBand runActive={runActive} nowMs={nowMs} />

      {/* --------------------------------------------------------- thermal */}
      {camera?.can_cool !== false && camera?.cooler && (
        <Card padding={12} data-testid="monitor-thermal">
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <Label>THERMAL</Label>
            <ThermometerBar
              power={camera.cooler.power}
              on={camera.cooler.on}
              target={camera.cooler.target_c}
              atTarget={camera.cooler.at_target}
              canReportPower={camera.cooler.can_report_power}
            />
          </div>
        </Card>
      )}

      {/* ------------------------------------------------------- last frame */}
      <Card padding={12} data-testid="monitor-lastframe">
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <Label>LAST FRAME</Label>
          <PreviewTile
            previewId={shownPreviewId}
            live={live && shownIsLive}
            stale={shownPreviewId != null && !(live && shownIsLive)}
            ageMs={shownIsLive ? frameAgeMs : null}
            hfr={shownIsLive ? preview?.hfr : undefined}
            stars={shownIsLive ? preview?.stars : undefined}
            meta={shownIsLive ? previewMeta : undefined}
            clip={shownIsLive && isClipping(preview)}
            brightness={thumbBrightness}
            onBrightness={setBrightness}
            onOpen={() => nav.go("/rig/capture")}
            reducedMotion={reducedMotion}
          />
        </div>
      </Card>

      <SubQuality preview={preview} framesDone={progress?.frames_done ?? 0} />

      {runActive && liveRing.current.length >= 3 && (
        <Card padding={12} data-testid="monitor-trends">
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <Label>LIVE TREND</Label>
            <LiveTrendStrip ring={liveRing.current} />
          </div>
        </Card>
      )}

      {/* ------------------------------------------------------ log preview */}
      <Card padding={12} data-testid="monitor-logpreview">
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
            <Label>LOG</Label>
            <ActionButton kind="ghost" onPress={() => nav.go("/monitor/log")} data-testid="monitor-open-log">
              FULL LOG &rsaquo;
            </ActionButton>
          </div>
          {recentLog.length === 0 && <Mono size={10.5} tone="dim">no events yet tonight</Mono>}
          {recentLog.map((l, i) => (
            <div key={`${l.ts}-${i}`} style={{ display: "flex", gap: 8, alignItems: "baseline" }}>
              <Mono size={10.5} tone="dim">{fmtLogTime(l.ts)}</Mono>
              <span style={{
                fontFamily: '"IBM Plex Mono", monospace', fontSize: 10.5, lineHeight: 1.5,
                color: l.data.level === "error" ? "var(--bad)"
                  : l.data.level === "warning" ? "var(--warn)" : "var(--text)",
                minWidth: 0, overflowWrap: "anywhere",
              }}>
                {humanizeLog(l.data)}
              </span>
            </div>
          ))}
        </div>
      </Card>

      {/* --------------------------------------------------------- weather */}
      {/* Both widgets are KEEP-AS-IS (wave R7 section 2.3): a cloud-cover plot
          and a tile map are data surfaces the design language has no vocabulary
          for, and redrawing either would re-open maths this codebase has
          already paid for. What R7 replaces is the CHROME around them - each
          now sits in the design's `Card` under a `Label` eyebrow instead of
          arriving as a bare legacy `Panel` in the middle of a rebuilt screen.
          Both take the additive `chrome?: "panel" | "bare"` prop `SkyDomePanel`
          took in 1474867c, and both are mounted `bare` here, so the card's own
          `Label` is the only title and its border the only border. `panel` is
          still the default, so `#/classic`'s monitor grid is unchanged. */}
      {bp !== "phone" && canSeeWeather && (
        <div data-testid="monitor-weather" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <Card padding={12} data-testid="live-weather-card">
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <div style={{
                display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8,
              }}>
                <Label>SKY CONDITIONS</Label>
                {/* The one thing the plot cannot say about itself: how old the
                    forecast behind it is. A 6 h old cloud curve looks exactly
                    like a fresh one. */}
                <Mono size={10} tone={weather?.stale ? "warn" : "dim"}>
                  {weatherAgeLine(weather?.fetched_ts ?? null, weather?.stale ?? false, nowMs)}
                </Mono>
              </div>
              <SkyConditionsPanel chrome="bare" />
            </div>
          </Card>
          {radarOff ? (
            <Card tone="dashed" data-testid="monitor-radar-off">
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <Label size={11}>WEATHER IS OFF</Label>
                <Mono size={11} tone="dim">{`${WEATHER_OFF_TITLE} ${WEATHER_OFF_HINT}`}</Mono>
                <Mono size={10} tone="dim">
                  No radar or satellite tiles are fetched while it is off.
                </Mono>
                <ActionButton
                  kind="secondary"
                  onPress={() => nav.sheet("weatherSettings")}
                  lockedReason={weatherSettingsReason}
                  onExplain={explainLock}
                  data-testid="monitor-radar-off-cta"
                >
                  WEATHER SETTINGS
                </ActionButton>
              </div>
            </Card>
          ) : (
            <Card padding={12} data-testid="live-radar-card">
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                <div style={{
                  display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8,
                }}>
                  <Label>RADAR</Label>
                  {/* The map does not say that it keeps fetching, and this
                      screen is the one that stays open all night. */}
                  <Mono size={10} tone="dim">tiles refresh while this screen is open</Mono>
                </div>
                <RadarMap chrome="bare" />
              </div>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
