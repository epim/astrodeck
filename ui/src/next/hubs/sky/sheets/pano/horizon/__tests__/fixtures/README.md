# Frozen panoramas for the tracer (WP 16.1, #1058, #1117)

Three finished panoramas of the photosphere simulator (`tools/photosphere_sim`) and, beside each, the 720-bin horizon a
perfect scan would publish. `w16_1CaseRasters.test.ts` runs the tracer and `binProfile` on them and pins the counts of
false-open Measured, Measured, Low and Unknown bins.

The panoramas are frozen inputs to the tracer. They are not rebuilt in CI (the cases take 40 to 70 s each to render with
Three.js in headless Chromium and the replay is not part of any workflow), and nothing checks them against a rebuild: if the
simulator's renderer or the scanner's panorama changes, these files stay what they were, and refreshing them is a decision
with the numbers in the test.

Built from origin/main e430d497 (the scanner before WP 16.1; the panorama does not depend on the tracer). The case JSONs are
`tools/photosphere_sim/cases/<case>.json`. For each case, from `tools/photosphere_sim` with the Python that has Playwright:

    python -m sim make-case <case> --out <cases root>

then, from `ui`:

    node --import tsx src/next/hubs/sky/sheets/__sim__/replay.ts <cases root>/<case> --scanner pano

`result/panorama.png` of that directory is the panorama file; `truth/reference-horizon.json` field `alt_max` (3600 bins of 0.1
degree) gives the truth file: each value clamped to 0..90, then bin i of 720 is the maximum of truth bins 5 i to 5 i + 4,
rounded to 4 decimals.

| file | case | bytes |
|---|---|---|
| `chartyard-pan1-41.panorama.png` | `chartyard-pan1-41` (committed case: 2 percent gyro scale error, stabiliser on, margin 1.8 degrees) | 228324 |
| `chartyard-pan1-41.truth720.json` | its truth | 4127 |
| `treeline-pan1-41.panorama.png` | `treeline-pan1-41` (committed case, no stabiliser) | 254080 |
| `treeline-pan1-41.truth720.json` | its truth | 4297 |
| `chartyard-pan1-41-noeis.panorama.png` | `chartyard-pan1-41` with `eis: null`, not a case in the repository | 218660 |
| `chartyard-pan1-41-noeis.truth720.json` | its truth (the same scene, so the same as the chart yard's but for the case id) | 4133 |

`chartyard-pan1-41-noeis` is the committed `cases/chartyard-pan1-41.json` with one difference: `realism.frames.eis` is `null`
instead of `{"tau_s": 0.2, "margin_deg": 1.8, "jitter_deg": 0.05}`, and `case_id` is `chartyard-pan1-41-noeis`. It is the control
that shows the chart yard's 1.8 degree registration offset is the stabiliser's (#1055): the landmark error median is 0.23 degree
without it and 1.69 with it.

The raster has no placement sigma (the PNG does not carry the sigma plane), so the test gives the tracer a flat 0.10 degree.
The false-open counts through that path equal the full replay's (18, 2 and 4 before WP 16.1).

Also here: `chartyard-reference-720.json`, the truth of the committed `chartyard-shortpan-60` fixture, used by `simplify.test.ts`.
