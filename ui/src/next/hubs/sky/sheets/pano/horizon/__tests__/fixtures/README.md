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

## The false-open Measured bins that remain (pinned by `w16_1CaseRasters.test.ts`)

A bin is false-open when it is Measured and published more than 2 degrees under the truth maximum of the bin. After B1 and B2:

| fixture | bins |
|---|---|
| `chartyard-pan1-41` (14) | 48 49 50 213 214 215 216 217 583 584 585 620 621 622 |
| `treeline-pan1-41` (2) | 591 707 |
| `chartyard-pan1-41-noeis` (1) | 506 |

The same lists come from the real scanner's replay of the four built cases (chart yard, treeline, noeis; the gyro-exact variant
has 48 49 50 213 214 215 216 217 583 584 585). Before WP 16.1 the chart yard also had 51, 175, 218 and 219 (18 in all), the
noeis fixture 213, 214 and 215 (4), the treeline the same two.

Chart yard, against the truth at the azimuth 1.8 degrees earlier (the offset the stabiliser causes, #1055; measured by the
landmarks, median 1.69 degrees): the published altitude of 13 of the 14 agrees with it to within 0.5 degree. Those are bins
48 49 50 (west edge of the canopy sphere, published 10.4 to 12.7 where the hill stands), 213 214 215 216 (the wall top at 25
degrees under the roof's end), 583 584 585 (the far end of the 4 degree hill) and 620 621 622 (the near pole, 0.6 degree wide,
published 7.1 where the hill stands). Bin 217 is the roof's first columns: truth 48.1 at 1.8 degrees earlier, 24.7 only at 2.3
or more; its columns hold the wall top and no run above it, and the first run (4.0 degrees tall) is in the next column. The
other bins cannot be put down to an offset: noeis bin 506 is the roof's west end falling inside the bin (the case's offset
is -0.1 degree and 0.1 degree either way leaves it 47.5 under: published 0.0 against truth 47.6 to 47.9) and treeline bin 591 is the notch between two crowns, whose
edge stands in the panorama 0.2 to 0.3 degree later than the bin's columns (a 4.3 degree run in the next column); treeline bin
707 agrees with the truth at the azimuth 0.6 degree later (the case's own offset is -0.6), and 591 is 10.7 under it either way. In none of the 17 bins' columns (28 chart yard columns, 4 treeline, 2 noeis) does a dark floating run of 2 degrees or more stand
above the boundary: the floating runs there are bright (chart stripes, which the walk ignores, and at noeis 506 a 2.7 degree run it
classed bright) or there is none, so neither WP 11.3's rule nor B2 has anything to act on.

Also here: `chartyard-reference-720.json`, the truth of the committed `chartyard-shortpan-60` fixture, used by `simplify.test.ts`.
