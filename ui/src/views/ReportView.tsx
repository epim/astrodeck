// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// views/ReportView.tsx — end-of-night session report viewer (report viewer
// spec §3 Task 3). Thin render over the Task-1 tested `reportChart` helpers +
// the existing api/graphs/ui primitives: a report picker, header block,
// per-filter table, per-target breakdown, safety-event timeline, three
// TrendLines, and a frames.csv download link.
//
// A READ (CAP_VIEW_STATUS) — viewable by every role, no gated controls, no
// writes. Not a primary-nav entry (App.tsx VIEWS comment); reached from the
// SequenceView run-complete link and the NavMoreSheet overflow.

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "../api";
import { listReports, getReport, getBundlePreview, materializeBundle } from "../api/reports";
import { useStore, useLastReportId } from "../store";
import { Panel, EmptyState, Stat, Toggle, Disclosure, InfoDot, LockedChip } from "../components/ui";
import { Icon } from "../components/icons";
import { TrendLine } from "../components/graphs";
import { fmtDuration } from "../lib/eta";
import { endCauseLine, endReasonMeta } from "../lib/reportChart";
import {
  masterChips,
  bundleDisabledReason,
  bundleQuery,
  keptSummary,
  layoutOptions,
  materializeDisabledReason,
  materializeSummary,
  relayoutDirs,
  type BundleLayout,
} from "../lib/bundleView";
import { accessPhrase, useCanControlCapture } from "../lib/caps";
import { BASE } from "../lib/base";
import { groupTargetsByMosaic, type MosaicTarget } from "../next/hubs/session/report/FilterRows";
import { groupLine } from "../next/hubs/session/report/reportModel";
import type {
  BundleGroupSummary,
  BundleMaterializeResult,
  BundlePreview,
  FilterBreakdown,
  SessionReport,
  SessionReportSummary,
} from "../types";

/** `<filter> · <frames> frames · <integration> · HFR <median>` + optional
 *  `<rejected> rejected` — mirrors SequenceView's finished-panel language and
 *  the Sessions bar rollup (report viewer spec §1 "Copy tables"). */
function FilterRow({ f }: { f: FilterBreakdown }) {
  return (
    <div className="flex items-center justify-between gap-3 text-xs py-1.5 border-b border-line/40 last:border-0">
      <span className="mono text-ink shrink-0">{f.filter}</span>
      <span className="text-dim text-right">
        {f.frames} frames · {fmtDuration(f.integration_s)} · HFR{" "}
        {f.hfr_median != null ? f.hfr_median.toFixed(2) : "—"}
        {f.rejected > 0 && <span className="text-warn"> · {f.rejected} rejected</span>}
      </span>
    </div>
  );
}

/** One target's block in the by-target panel: its name and totals, then its
 *  filters. A mosaic's panel is the same block under the mosaic's header,
 *  headed by its panel label (#188). */
function TargetBlock({ t, heading, testid }: {
  t: MosaicTarget;
  heading: string;
  testid: string;
}) {
  return (
    <div className="flex flex-col gap-1" data-testid={testid}>
      <div className="flex items-center justify-between gap-2 text-sm flex-wrap">
        <span className="text-ink font-medium">{heading}</span>
        <span className="text-xs text-dim mono">
          {t.frames} frames · {fmtDuration(t.integration_s)}
          {t.rejected > 0 && ` · ${t.rejected} rejected`}
        </span>
      </div>
      <div className="overflow-x-auto pl-3 border-l border-line/40">
        <div className="min-w-[400px]">
          {t.by_filter.map((f, fi) => (
            <FilterRow key={`${f.filter}-${fi}`} f={f} />
          ))}
        </div>
      </div>
    </div>
  );
}

/** One group line in the stacking-bundle panel:
 *  `M42 · Ha · 300s · g100 · 42 lights · Dark ✓ · Flat ✓ · Bias —`. Master
 *  status uses Icon + kind (never color-only): check when matched, x when not. */
function BundleGroupRow({ g }: { g: BundleGroupSummary }) {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs py-1.5 border-b border-line/40 last:border-0">
      <span className="mono text-ink shrink-0">{groupLine(g)}</span>
      <span className="text-dim">
        {g.light_count} lights
        {g.accepted_count !== g.light_count && ` (${g.accepted_count} accepted)`}
        {g.kept_count != null && g.kept_count !== g.light_count && (
          <span className="text-warn"> · {g.kept_count} kept</span>
        )}
      </span>
      <span className="ml-auto flex items-center gap-2.5">
        {masterChips(g.masters).map((c) => (
          <span
            key={c.kind}
            className={`inline-flex items-center gap-0.5 ${c.ok ? "text-good" : "text-dim"}`}
            title={c.ok ? `${c.kind} master matched` : `no ${c.kind} master`}
          >
            <Icon name={c.ok ? "check" : "x"} size={11} />
            <span className="capitalize">{c.kind}</span>
          </span>
        ))}
      </span>
    </div>
  );
}

/** The collapsed "Advanced" disclosure for the stacking-bundle panel (PRO-10
 *  enrichments). Progressive disclosure on purpose: a novice never sees a layout
 *  picker, a weight threshold, or a hardlink — the one-click Download bundle.zip
 *  above stays the whole novice path and its default URL is unchanged. Nothing
 *  in here is persisted; every option is query-at-request-time. */
function BundleAdvanced(p: {
  reportId: string;
  framesCaptured: number;
  preview: BundlePreview | null;
  layout: BundleLayout;
  setLayout: (v: BundleLayout) => void;
  weightAlt: boolean;
  setWeightAlt: (v: boolean) => void;
  keepOn: boolean;
  setKeepOn: (v: boolean) => void;
  keepThreshold: number;
  setKeepThreshold: (v: number) => void;
  keepParam: number | null;
  canCapture: boolean;
  materializing: boolean;
  setMaterializing: (v: boolean) => void;
  matResult: BundleMaterializeResult | null;
  setMatResult: (v: BundleMaterializeResult | null) => void;
  previewLoading: boolean;
  previewErr: string | null;
  retryPreview: () => void;
}) {
  const enqueueToast = useStore((s) => s.enqueueToast);
  const dirs = relayoutDirs(p.preview, p.layout);
  // Honest-disabled (§11.8): "not on the capture box" and "you lack the write
  // capability" are DIFFERENT truths and each gets its own sentence. A FAILED
  // preview is a third: `materializeDisabledReason` only knows `preview == null`
  // and says "Still loading…", which after a dropped request is a wait that
  // never ends and a button that never comes back (#87 rider) — so the failure
  // names itself here, next to the Retry that clears it.
  const matReason = !p.canCapture
    ? `Writing to the capture box needs ${accessPhrase("control.capture")}.`
    : p.previewErr
      ? `Couldn't read this session's bundle preview: ${p.previewErr}`
      : materializeDisabledReason(p.framesCaptured, p.preview);

  async function onMaterialize() {
    p.setMaterializing(true);
    try {
      const r = await materializeBundle(p.reportId, {
        layout: p.layout,
        weightAlt: p.weightAlt,
        keepThreshold: p.keepParam,
      });
      p.setMatResult(r);
    } catch (e) {
      p.setMatResult(null);
      enqueueToast({
        level: "error",
        title: "Couldn't materialize the bundle",
        detail: e instanceof ApiError ? e.message : undefined,
      });
    } finally {
      p.setMaterializing(false);
    }
  }

  // The house disclosure, not <details>/<summary>: the app's other disclosures
  // are aria-expanded buttons with a >=44px hit area and the ▸/▾ caret, and a
  // native <summary> renders the UA's own marker at whatever height it likes
  // (this one was 32px — under the touch floor).
  return (
    <Disclosure
      className="border border-line/50 px-2.5 py-1.5"
      summary="Advanced (layout, weighting, materialize)"
      label="advanced bundle options"
    >
      <div className="flex flex-col gap-3 pt-2.5">
        {/* ---------------------------------------------------------- layout */}
        <label className="flex flex-col gap-1 text-xs text-dim">
          <span>Folder layout for your stacker.</span>
          <select
            className="field"
            value={p.layout}
            onChange={(e) => p.setLayout(e.target.value as BundleLayout)}
            aria-label="Bundle folder layout"
          >
            {layoutOptions().map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
          <span className="text-dim">
            {layoutOptions().find((o) => o.value === p.layout)?.hint}
          </span>
          {dirs.length > 0 && (
            <span className="mono text-[10px] text-dim truncate">{dirs[0]}/…</span>
          )}
        </label>

        {/* ------------------------------------------------------ weight alt.
            Toggle, not a bare <input type=checkbox>: the UA checkbox renders a
            white box that turns system-blue, which on :root.night is the only
            non-red thing on screen.

            The explanation is an InfoDot, not `title=` on the row: "sin(altitude)
            transparency term" is exactly the kind of jargon a user has to be able
            to look up, and title never fires on touch. */}
        <div className="flex items-center gap-2 text-xs text-dim">
          <Toggle
            checked={p.weightAlt}
            onChange={p.setWeightAlt}
            label="Weight subs by altitude"
          />
          <span>Weight subs by altitude</span>
          <InfoDot
            label="About weighting subs by altitude"
            content="Folds a sin(altitude) transparency term into each sub's weight — higher subs (less air to shoot through) score higher. Off by default: the weight is sharpness (HFR) + roundness (ecc) + guide RMS."
          />
        </div>

        {/* -------------------------------------------------- keep_threshold */}
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center gap-2 text-xs text-dim">
            <Toggle
              checked={p.keepOn}
              onChange={p.setKeepOn}
              label="Flag the weakest subs"
            />
            <span>Flag the weakest subs</span>
          </div>
          {p.keepOn && (
            <label className="flex flex-col gap-1 text-xs text-dim pl-6">
              <span className="flex items-center gap-2">
                Weight cutoff
                <input
                  type="number"
                  className="field w-24"
                  min={0}
                  max={1}
                  step={0.05}
                  value={p.keepThreshold}
                  onChange={(e) => {
                    const v = Number(e.target.value);
                    if (Number.isFinite(v)) p.setKeepThreshold(Math.min(1, Math.max(0, v)));
                  }}
                  aria-label="Keep threshold (normalized weight)"
                />
                {/* The kept counts in the group rows and the "N of M rated good"
                    line are the SERVER's answer for the cutoff it was last asked
                    about; until the new one lands they describe the previous
                    number, not the one in this box (#87). */}
                {p.previewLoading && (
                  <span className="text-accent" aria-live="polite">recounting…</span>
                )}
              </span>
              <span>
                Subs whose weight is below this are marked <span className="mono">keep=false</span>{" "}
                in the manifest and weights.csv. Weights are normalized per group
                (best sub = 1.0). Nothing is deleted — every sub is still exported.
              </span>
            </label>
          )}
        </div>

        {/* ----------------------------------------------------- materialize */}
        <div className="flex flex-col gap-1.5">
          {/* Plain language, and the DANGER first: "hardlink" is jargon, and
              "costs no extra disk" reads as "safe" to someone who does not know
              that the export files ARE the originals. */}
          <p className="text-xs text-dim">
            Sorts tonight&apos;s photos into stacker-ready folders under{" "}
            <span className="mono">captures/exports/</span> on this machine,
            without using extra disk space.
          </p>
          <p className="text-xs text-warn flex items-start gap-1.5">
            <Icon name="alert" size={12} className="shrink-0 mt-0.5" />
            <span>
              The photos in the exports folder are the SAME files as your
              originals, not copies — deleting or editing one there deletes or
              edits your original capture. Stack from this folder; don&apos;t
              tidy up inside it.
            </span>
          </p>
          <div className="flex justify-end items-center gap-2">
            {/* The one blocked reason the user can clear from here. */}
            {matReason && p.previewErr && (
              <button
                type="button"
                className="btn !py-1 !px-2 !text-[11px] min-h-[44px]"
                onClick={p.retryPreview}
              >
                Retry preview
              </button>
            )}
            {matReason ? (
              // LockedChip, not a hand-dimmed <span>: it carries the one app-wide
              // dimming token plus tabIndex={0} + aria-disabled + a Tooltip, so a
              // keyboard user lands on it and hears WHY instead of tabbing past a
              // greyed shape, and a touch user can tap for the same reason (the
              // old `title=` never fired on touch at all).
              <LockedChip reason={matReason} className="btn">
                Make a folder of tonight&apos;s photos here
              </LockedChip>
            ) : (
              <button
                type="button"
                className="btn inline-flex items-center gap-1.5 min-h-[44px]"
                onClick={onMaterialize}
                disabled={p.materializing}
              >
                <Icon name="download" size={12} />
                {p.materializing
                  ? "Sorting…"
                  : "Make a folder of tonight's photos here"}
              </button>
            )}
          </div>
          {p.matResult && (
            <div className="flex flex-col gap-1 text-xs">
              <span className="text-good flex items-center gap-1.5">
                <Icon name="check" size={12} /> {materializeSummary(p.matResult)}
              </span>
              <span className="mono text-dim break-all">{p.matResult.export_dir}</span>
              {p.matResult.failed.map((f, i) => (
                <span key={i} className="text-warn break-all">
                  {f.src}: {f.reason}
                </span>
              ))}
            </div>
          )}
        </div>
      </div>
    </Disclosure>
  );
}

/** End-reason word+tone chip — Icon + WORD always (never color-only), same
 *  idiom as monitor.tsx's StateBadge. */
function ReasonChip({ reason, windowEnd }: { reason: string | null; windowEnd?: string | null }) {
  const m = endReasonMeta(reason, windowEnd);
  const cls = m.tone === "good" ? "text-good" : m.tone === "warn" ? "text-warn" : "text-bad";
  const glyph = m.tone === "good" ? "check" : m.tone === "bad" ? "x" : "alert";
  return (
    <span className={`inline-flex items-center gap-1.5 text-xs font-display font-semibold tracking-[0.15em] uppercase ${cls}`}>
      <Icon name={glyph} size={13} />
      {m.word}
    </span>
  );
}

export default function ReportView() {
  const lastReportId = useLastReportId();
  const enqueueToast = useStore((s) => s.enqueueToast);

  const [list, setList] = useState<SessionReportSummary[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [report, setReport] = useState<SessionReport | null>(null);
  const [preview, setPreview] = useState<BundlePreview | null>(null);
  const [weightAlt, setWeightAlt] = useState(false); // opt-in sin(alt) bundle weighting
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  // The report INDEX has three outcomes, and "No reports yet" is a positive
  // claim about the user's data — it must never stand in for "we haven't asked
  // yet" or "the ask failed" (UX-2026-08-05 #75).
  const [listLoading, setListLoading] = useState(true);
  const [listErr, setListErr] = useState<string | null>(null);
  // Is the bundle preview in flight / did it fail? Both are states the panel has
  // to be able to say out loud: the kept counts and the "N of M rated good" line
  // are answers to the PREVIOUS cutoff until a new preview lands (#87), and a
  // failed preview otherwise leaves the materialize button saying "Still loading
  // this session's bundle preview." forever with nothing to press.
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [previewGen, setPreviewGen] = useState(0);

  // PRO-10 enrichments — all ADVANCED, all default-off, none persisted: the
  // novice one-click .zip below is byte-for-byte the URL it always was.
  const [layout, setLayout] = useState<BundleLayout>("grouped");
  const [keepOn, setKeepOn] = useState(false);
  const [keepThreshold, setKeepThreshold] = useState(0.5);
  const [materializing, setMaterializing] = useState(false);
  const [matResult, setMatResult] = useState<BundleMaterializeResult | null>(null);
  const canCapture = useCanControlCapture(); // materialize WRITES to disk
  const keepParam = keepOn ? keepThreshold : null;
  // Typing "0.55" is four keystrokes; without this the preview fired four
  // server round-trips (each recomputed over the whole night's frames) and the
  // kept counts visibly thrashed. The INPUT still shows keepThreshold live —
  // only the refetch waits for the typing to settle.
  const [keepDebounced, setKeepDebounced] = useState<number | null>(keepParam);
  useEffect(() => {
    const t = setTimeout(() => setKeepDebounced(keepParam), 300);
    return () => clearTimeout(t);
  }, [keepParam]);

  // A later store `lastReportId` change must not yank the selection out from
  // under someone browsing an older report, so the loader reads it through a ref
  // instead of taking it as a dependency — and stays callable from Retry.
  const lastReportIdRef = useRef(lastReportId);
  lastReportIdRef.current = lastReportId;
  const listReq = useRef(0);

  // Load the report index. Defaults to lastReportId or the newest (the list
  // route is already newest-first — report.py:374-394).
  const loadList = useCallback(async () => {
    const req = ++listReq.current;
    setListLoading(true);
    try {
      const l = await listReports();
      if (req !== listReq.current) return;
      setList(l);
      setListErr(null);
      setSel((prev) => prev ?? lastReportIdRef.current ?? l[0]?.id ?? null);
    } catch (e) {
      if (req !== listReq.current) return;
      // The INDEX failed, which says nothing about the reports themselves. Keep
      // the store's last known report id selected so the run that just finished
      // still opens, and state the failure where the list would have been —
      // never as "No reports yet".
      setListErr(e instanceof ApiError ? e.message : "couldn't reach the server");
      setSel((prev) => prev ?? lastReportIdRef.current ?? null);
    } finally {
      if (req === listReq.current) setListLoading(false);
    }
  }, []);

  useEffect(() => { void loadList(); }, [loadList]);

  // Effect B (sel): load the full detail. Cancelled-flag guard against
  // out-of-order responses (MonitorView.tsx cold-load pattern). The stacking-
  // bundle preview loads alongside, best-effort — a preview failure just leaves
  // the panel's download honest-disabled, never blocks the report render.
  useEffect(() => {
    if (!sel) {
      setReport(null);
      return;
    }
    let cancelled = false;
    // Clear FIRST (GalleryView.tsx:388's idiom). Holding the outgoing report on
    // screen while the new one loads left the previous night's title, its
    // integration, its rejected count, its HFR table and its sparklines fully
    // rendered above a frames.csv button already pointing at the night that was
    // just picked — every number on the screen belonging to one session and the
    // download to another (UX-2026-08-05 #74).
    setReport(null);
    setLoading(true);
    setErr(null);
    (async () => {
      try {
        const r = await getReport(sel);
        if (cancelled) return;
        setReport(r);
      } catch (e) {
        if (cancelled) return;
        setReport(null);
        setErr(e instanceof ApiError ? e.message : "Couldn't load report");
        enqueueToast({ level: "error", title: "Couldn't load report" });
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [sel, enqueueToast]);

  // Effect C (sel + bundle options): the stacking-bundle preview, best-effort —
  // a preview failure just leaves the panel's download honest-disabled, never
  // blocks the report render. Re-runs when an Advanced option changes so the
  // server-computed `kept_count` matches the threshold the user just set (the
  // alternative — shipping a 2000-row weight vector to the client — is what this
  // route exists to avoid).
  useEffect(() => {
    if (!sel) {
      setPreview(null);
      setPreviewErr(null);
      setPreviewLoading(false);
      return;
    }
    let cancelled = false;
    setMatResult(null); // a stale "linked 42" must not outlive its options
    // The groups, the kept counts and the "N of M rated good" line on screen
    // right now were computed for the PREVIOUS options. Say so while the new
    // answer is in flight rather than letting them read as the answer to the
    // cutoff that was just typed (#87).
    setPreviewLoading(true);
    (async () => {
      try {
        const p = await getBundlePreview(sel, {
          layout, weightAlt, keepThreshold: keepDebounced,
        });
        if (cancelled) return;
        setPreview(p);
        setPreviewErr(null);
      } catch (e) {
        if (cancelled) return;
        setPreview(null);
        setPreviewErr(e instanceof ApiError ? e.message : "couldn't reach the server");
      } finally {
        if (!cancelled) setPreviewLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [sel, layout, weightAlt, keepDebounced, previewGen]);

  return (
    <div className="px-3 pb-20 sm:px-0 sm:pb-4 flex flex-col gap-3">
      <Panel title="Session Report">
        {listLoading && list.length === 0 ? (
          <p className="text-dim text-xs">Reading the session index…</p>
        ) : listErr && list.length === 0 ? (
          // A dropped request is not an empty library. State which one failed
          // and offer the retry the empty state could never offer.
          <div className="flex flex-wrap items-center gap-2 border border-bad/50 bg-bad/5 px-2 py-1.5">
            <Icon name="alert" size={12} className="text-bad shrink-0" />
            <span className="text-[11px] text-ink flex-1 min-w-0">
              Couldn&apos;t read the list of session reports: {listErr}
            </span>
            <button
              type="button"
              className="btn !py-1 !px-2 !text-[11px] min-h-[44px] sm:min-h-0"
              onClick={() => void loadList()}
            >
              Retry
            </button>
          </div>
        ) : list.length === 0 ? (
          <EmptyState
            icon="plan"
            title="No reports yet"
            hint="A report is generated whenever a sequence finishes, is aborted, or errors out."
          />
        ) : (
          <select
            className="field"
            value={sel ?? ""}
            onChange={(e) => setSel(e.target.value || null)}
            aria-label="Select report"
          >
            {list.map((r) => (
              <option key={r.id} value={r.id}>
                {r.plan_name} · {new Date(r.started_at * 1000).toLocaleString()}
              </option>
            ))}
          </select>
        )}
      </Panel>

      {loading && <p className="text-dim text-xs text-center py-6">loading…</p>}

      {err && (
        <Panel>
          <EmptyState icon="alert" title="Couldn't load report" hint={err} />
        </Panel>
      )}

      {report && !err && (
        <>
          {/* --------------------------------------------------- header block */}
          <Panel title={report.plan_name}>
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="flex flex-col gap-1.5">
                <ReasonChip reason={report.end_reason} windowEnd={report.window_end} />
                {endCauseLine(report.end_reason, report.end_cause) && (
                  <div className="text-xs text-ink/85" data-testid="report-end-cause">
                    {endCauseLine(report.end_reason, report.end_cause)}
                  </div>
                )}
                <div className="text-xs text-dim mono">
                  started {new Date(report.started_at * 1000).toLocaleString()}
                  {report.ended_at != null && (
                    <> · ended {new Date(report.ended_at * 1000).toLocaleString()}</>
                  )}
                </div>
              </div>
              <div className="flex gap-4">
                <Stat label="integration" value={fmtDuration(report.integration_s)} />
                <Stat label="accepted" value={report.frames_captured} />
                <Stat
                  label="rejected"
                  value={report.frames_rejected}
                  tone={report.frames_rejected > 0 ? "warn" : undefined}
                />
              </div>
            </div>
          </Panel>

          {/* -------------------------------------------- per-filter (headline) */}
          <Panel title="By filter">
            {report.by_filter.length === 0 ? (
              <p className="text-dim text-xs">no frames</p>
            ) : (
              <div className="overflow-x-auto">
                <div className="min-w-[420px]">
                  {report.by_filter.map((f, i) => (
                    <FilterRow key={`${f.filter}-${i}`} f={f} />
                  ))}
                </div>
              </div>
            )}
          </Panel>

          {/* ------------------------------------------------- per-target breakdown */}
          <Panel title="By target">
            {report.targets.length === 0 ? (
              <p className="text-dim text-xs">no targets</p>
            ) : (
              <div className="flex flex-col gap-4">
                {groupTargetsByMosaic(report.targets).map((row, gi) =>
                  row.kind === "target" ? (
                    <TargetBlock
                      key={`${row.target.name}-${row.index}`}
                      t={row.target}
                      heading={row.target.name}
                      testid={`report-target-${row.index}`}
                    />
                  ) : (
                    // A mosaic's panels under ONE header with their sum, not
                    // N unrelated targets (#188).
                    <div
                      key={`mosaic-${row.mosaic}-${gi}`}
                      className="flex flex-col gap-2"
                      data-testid={`report-mosaic-${gi}`}
                    >
                      <div className="flex items-center justify-between gap-2 text-sm flex-wrap">
                        <span className="text-ink font-medium">{row.mosaic}</span>
                        <span className="text-xs text-dim mono">
                          {row.panels.length} {row.panels.length === 1 ? "panel" : "panels"} · {row.frames} frames · {fmtDuration(row.integration_s)}
                          {row.rejected > 0 && ` · ${row.rejected} rejected`}
                        </span>
                      </div>
                      <div className="flex flex-col gap-3 pl-3 border-l border-line/40">
                        {row.panels.map((p) => (
                          <TargetBlock
                            key={`${p.target.name}-${p.index}`}
                            t={p.target}
                            heading={p.target.panel ? `Panel ${p.target.panel}` : p.target.name}
                            testid={`report-panel-${p.index}`}
                          />
                        ))}
                      </div>
                    </div>
                  ))}
              </div>
            )}
          </Panel>

          {/* -------------------------------------------------- safety timeline */}
          {report.safety_events.length > 0 && (
            <Panel title="Safety events">
              <div className="overflow-x-auto">
                <div className="min-w-[360px] flex flex-col gap-1.5">
                  {report.safety_events.map((ev, i) => (
                    <div key={i} className="flex items-center gap-2 text-xs">
                      <span className="mono text-dim shrink-0">
                        {new Date(ev.ts * 1000).toLocaleTimeString()}
                      </span>
                      <span className="text-ink truncate">{ev.reason}</span>
                      <span className="ml-auto shrink-0 inline-flex items-center gap-1 border border-warn/50 bg-warn/10 px-1.5 py-0.5 text-[10px] text-warn uppercase tracking-wide">
                        {ev.action}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            </Panel>
          )}

          {/* ------------------------------------------------------------ trends */}
          <Panel title="Trends">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
              <TrendLine values={report.trends.hfr.map((p) => p[1])} label="HFR" />
              <TrendLine values={report.trends.temp.map((p) => p[1])} label="Sensor °C" unit="°C" decimals={1} />
              <TrendLine values={report.trends.rms.map((p) => p[1])} label="Guide RMS" unit="″" />
            </div>
          </Panel>

          {/* ------------------------------------------------- stacking bundle */}
          <Panel title="Stacking bundle">
            {(() => {
              const reason = bundleDisabledReason(report.frames_captured, preview);
              return (
                <div className="flex flex-col gap-3">
                  <p className="text-xs text-dim">
                    One .zip with tonight&apos;s photos already sorted into
                    folders your stacking software understands — PixInsight,
                    Siril or APP — together with the matching calibration
                    frames and a quality score for each photo.
                  </p>
                  {preview && preview.groups.length > 0 && (
                    // Dimmed while a new preview is in flight: these rows still
                    // carry the counts computed for the PREVIOUS options (#87).
                    <div className={`overflow-x-auto ${previewLoading ? "opacity-50" : ""}`}>
                      <div className="min-w-[420px]">
                        {preview.groups.map((g, i) => (
                          <BundleGroupRow key={`${g.dir}-${i}`} g={g} />
                        ))}
                      </div>
                    </div>
                  )}
                  {previewErr && (
                    <p className="text-xs text-warn flex flex-wrap items-center gap-1.5">
                      <Icon name="alert" size={12} className="shrink-0" />
                      <span className="flex-1 min-w-0">
                        Couldn&apos;t work out what this session would bundle:{" "}
                        {previewErr}. The .zip below still streams whatever is on
                        disk; only the per-group breakdown is missing.
                      </span>
                      <button
                        type="button"
                        className="btn !py-1 !px-2 !text-[11px] min-h-[44px] sm:min-h-0"
                        onClick={() => setPreviewGen((g) => g + 1)}
                      >
                        Retry
                      </button>
                    </p>
                  )}
                  {preview?.warnings.map((w, i) => (
                    <p key={i} className="text-xs text-warn flex items-center gap-1.5">
                      <Icon name="alert" size={12} /> {w}
                    </p>
                  ))}
                  {/* informational, not a problem report — an amber alert here
                      read as "photos were thrown away". */}
                  {keptSummary(preview) && (
                    <p className="text-xs text-dim flex items-start gap-1.5">
                      <Icon name="info" size={12} className="shrink-0 mt-0.5" />
                      <span className={previewLoading ? "opacity-50" : ""}>
                        {keptSummary(preview)}
                        {previewLoading && " (recounting for the new cutoff…)"}
                      </span>
                    </p>
                  )}
                  {!reason && (
                    <BundleAdvanced
                      reportId={sel ?? ""}
                      framesCaptured={report.frames_captured}
                      preview={preview}
                      layout={layout}
                      setLayout={setLayout}
                      weightAlt={weightAlt}
                      setWeightAlt={setWeightAlt}
                      keepOn={keepOn}
                      setKeepOn={setKeepOn}
                      keepThreshold={keepThreshold}
                      setKeepThreshold={setKeepThreshold}
                      keepParam={keepParam}
                      canCapture={canCapture}
                      materializing={materializing}
                      setMaterializing={setMaterializing}
                      matResult={matResult}
                      setMatResult={setMatResult}
                      previewLoading={previewLoading}
                      previewErr={previewErr}
                      retryPreview={() => setPreviewGen((g) => g + 1)}
                    />
                  )}
                  <div className="flex justify-end">
                    {reason ? (
                      <LockedChip reason={reason} className="btn">
                        Download bundle.zip
                      </LockedChip>
                    ) : (
                      <a
                        href={`${BASE}/api/reports/${encodeURIComponent(sel ?? "")}/bundle.zip${bundleQuery({ layout, weightAlt, keepThreshold: keepParam })}`}
                        download
                        className="btn inline-flex items-center gap-1.5 min-h-[44px]"
                      >
                        <Icon name="download" size={12} /> Download bundle.zip
                      </a>
                    )}
                  </div>
                </div>
              );
            })()}
          </Panel>

          {/* --------------------------------------------------------- csv link */}
          <div className="flex justify-end">
            <a
              href={`${BASE}/api/reports/${encodeURIComponent(sel ?? "")}/frames.csv`}
              download
              className="btn inline-flex items-center gap-1.5 min-h-[44px]"
            >
              <Icon name="download" size={12} /> Download frames.csv
            </a>
          </div>
        </>
      )}
    </div>
  );
}
