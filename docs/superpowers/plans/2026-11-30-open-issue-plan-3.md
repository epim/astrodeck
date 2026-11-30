# AstroDeck open-issue plan 3 (2026-11-30)

Written by the coordinator on the owner's instruction of 2026-11-30: "Pick up wave 12 please and work through all subsequent waves". Plan 2 (`2026-11-09-open-issue-plan-2.md`) ends at wave 12. This plan continues its wave numbers (13 to 16) and its loop unchanged: the coordinator's loop, the relaxation rule for `engine.py`, `app.py` and `hub.py`, the model rule (Sonnet coders, never Opus) and the test rule are the ones plan 2 states, and `program/COMMON.md` holds the rules every package follows.

## State on 2026-11-30

- `origin/main` = 9aacdc33 (v0.3.50) when wave 12 started. The rig is on 0.3.49.
- 66 issues were open (`program/open-issues-1130.tsv`). Wave 12 takes five. #1278 was closed as not reproduced on 2026-11-30 (155 CI runs without a recurrence).
- Every issue below was read in full on 2026-11-30 (`program/plan3/issues/`). None has an owner comment newer than 2026-11-12.

## What is scheduled (27 issues, 21 packages)

R marks a change to a stored or wire representation; R and L packages are design-first (the coder's first hand-back is `design.md` with a reader inventory, and it stops there).

### Wave 13: what the run tells the operator (engine.py owner 13.1; hub.py owner 13.4; app.py owner 13.5)

| WP | Issue | Covers | Main files | Size | Mutant |
|---|---|---|---|---|---|
| 13.1 | #1313, #1302 | A run that ended carries its cause: the aborted state shows why instead of pointing at the event log, and the report stores the cause beside `end_reason` so a stop time or a cap is not labelled DAWN CUTOFF | `sequence/engine.py` (owner: the end-of-run sites and `_finalize_report` callers), the report model, `ui/src/lib/reportChart.ts`, the run-state surface that draws the aborted state | M, R, design-first | the cause dropped at the abort site: the state reads the event-log pointer again |
| 13.2 | #1308 | Auto-resume ends its attempts for a target that has set below its floor, names what it checked, and does not unpark into the cloud that just stopped the run | `sequence/resume_arm.py` (the start-floor check and the first-attempt delay) | M | rising and setting treated alike: the setting case retries every 10 minutes |
| 13.3 | #1321, #1307 | A declined re-sweep probe reads declined, not failed; the trailing-field veto refunds the hop; the resume sweep is guarded like the run's; a good solve clears the no-light verdict | `sequence/engine.py` (shared: `_autofocus`, `_autofocus_sweep`, `_autofocus_for_hop`), `sequence/resume_arm.py` (shared: `_autofocus`), `solve/light.py`, `hub.py` (shared: the solve-success path), `server/tests/fixtures/stage_status_stream.json` | M | declined mapped to failed again |
| 13.4 | #1287 | The preview's star count, HFR and Bahtinov read the lit part of an obstructed frame; a defocused frame is not called obstructed on geometry alone | `hub.py` (owner: `_publish_preview`), the frame classifier module | M | whole-frame detect restored in the preview |
| 13.5 | #1311 | Settings shows the `solve_saved_lights` value the run uses, and says when it follows the solver; an echoed PATCH does not turn a followed value into a hand-set one | `api/app.py` (owner: the config payload and PATCH), the settings UI | S, R | the stored value reported: the toggle disagrees with the run |
| 13.6 | #1271 (items 1 and 3), #1274 | `post_order` is served from `compute_nights`; the scaffold cache key cannot print the site; one shared test `_WallClock` that refuses `monotonic`; `start_guiding` reads one clock; the star, satellite and comet lookups are indexed | `catalog/visibility.py`, `catalog/` search, `guide/native.py` (`start_guiding` only), a test helper | M | the per-target loop restored: the 200-target order request makes 200 night computations |
| 13.7 | #1336 | A pool candidate set aside in a RUNNING session has a retry surface, and the `#/next` editor offers what the classic POOL inspector offers since WP 12.3 | `ui/src/components/flows/PoolSetAside.tsx`, `retrySetAside.ts`, the `#/next` pool sheet, the live group state the classic inspector reads | M, design-first | the live branch removed: a running session's set-aside candidate has no button |

Merge order: 13.6, 13.5, 13.7, 13.2, 13.4, 13.1, 13.3 (13.3 last: it shares `engine.py` with 13.1, `resume_arm.py` with 13.2 and `hub.py` with 13.4, and is rebased and retested after each).

### Wave 14: devices and guiding (engine.py and hub.py owner 14.1)

| WP | Issue | Covers | Main files | Size | Mutant |
|---|---|---|---|---|---|
| 14.1 | #1333 (software part) | A rotator offset that moves with no commanded rotation is reported, not absorbed; a run with a locked angle does not save lights at an angle outside its tolerance; the frame verdict names rotation when the solved angle moved between frames | where the rotator offset is calibrated from a solve (`hub.py`), `sequence/engine.py` (owner), the frame verdict | L, design-first | the offset change absorbed silently again |
| 14.2 | #16 | What is left of the stuck-camera issue after WP-47, WP-89 and WP-103: the coder states it from the tree and closes it, or proves nothing is left | camera devices, `hub.py` (shared: the camera liveness probe) | M | named in the design note |
| 14.3 | #1283 | A NINA guide step is stamped once, when first seen | `devices/nina.py` | S | every step stamped with the poll time |
| 14.4 | #1284 | A guide-optics pair on the profile gives a pixel-reporting guider an arcsecond verdict; the flow editor says when the active profile has no guide scale | the profile model and its validation, the guide verdict, the flow editor's guide-RMS ceiling | M, R, design-first | the derived scale ignored: no verdict again |
| 14.5 | #1281 | A preview file written before its name was learned is found and deleted, and nothing else is | `devices/backends/asiair_backend.py` | S | the late listing removed: the file stays |
| 14.6 | #1306 | The focus sweep tries the points most likely to measure first | `native/crates/astro-focus`, `focus/native.py` | M | outside-in order restored |
| 14.7 | #1297 | A loop stall over 5 s dumps the holder's stack to the night log; the fingerprint write is off the loop; the deploy restart gate retries a timed-out read | the loop-stall watchdog, the device fingerprint writer, `scripts/restart_gate.py` | M | the stack dump removed: a stall names nothing |

### Wave 15: CI and test tooling (no product code; ci.yml owner 15.1)

| WP | Issue | Covers | Main files | Size | Mutant |
|---|---|---|---|---|---|
| 15.1 | #1156, #1269, #1294 (item 1), #1338 | photosphere-sim runs behind an area and `ci-ok` needs it; the windows-com tag half is removed or made real; the release gate's tests run on a pull request that touches them; the Rust toolchain is pinned in `ci.yml` and `release.yml` so a new clippy arrives in a pull request that says so (#1338, found 2026-11-30 when stable moved to 1.100 and turned every pull request red) | `.github/workflows/ci.yml`, `release.yml`, `photosphere-sim.yml`, `tools/ci/areas.json`, `native/rust-toolchain.toml` | M | the area dropped from `ci-ok`'s needs: a red sim run does not block |
| 15.2 | #1294 (items 2 and 3) | The dead mutant row is re-pointed or retired and the harness runs to the end; `audit_artifact.py --build` passes or leaves the README | `tools/licence/**` | S | the dead anchor restored: the harness aborts |
| 15.3 | #1310 | A hung server test fails by name inside a bound; the unbounded wait behind the hung shard is found and bounded | `server/tests/conftest.py` or the pytest config, the test that waits | M | the timeout removed: the shard hangs without a name |
| 15.4 | #1292 | The simulated-night harness costs under 10 s for its slowest test locally; the two allowlist entries go | `server/tests/test_cloud_hold_watch.py` (`_Watched.night`), `test_slow_test_ceiling.py` | M | the profile's top cost restored: the test crosses its bound |
| 15.5 | #1324 | The group harness camera returns the stats the sim camera returns; one flow-rig night shoots a panel flat set | `server/tests/_group_harness.py`, one new test | S | the stats block removed: KeyError again |
| 15.6 | #1331 | The photosphere_sim float JSON is platform-stable (the amplifier of the last-digit difference is found first); the workflow returns to `ubuntu-latest` | `tools/photosphere_sim/**`, after 15.1 | M | the rounding step removed: the Linux bytes differ |
| 15.7 | #1296 (items 1 and 2) | The shards' fixed cost is measured and the weights re-recorded; the shard count stays the owner's | `tools/ci/shard-weights.json`, a measurement note on the issue | S | none (measurement and data) |

### Wave 16: photosphere, second round

| WP | Issue | Covers | Size |
|---|---|---|---|
| 16.1 | #1058, #1117 | The false-open Measured bins left after WP 11.3 (chart yard 18, treeline 2) | L, design-first |
| 16.2 | #1344, then #1201 | The ring closure recovers the focal from a lock 5 % off (re-measure the chain's edges at the closure's candidate focal and adopt them; rig sweep of the prior 0.90 to 1.10). When it holds, the prior-free lock WP 12.1 built and held (branch `wave12/wp-12-1-part-a-held`, c0ee1a6c) lands with it, with the scorer's before-closure figure and the lock's error recorded. The raw overlay gate's threshold stays the owner's (#1341) | L, design-first |

## Not scheduled, and why

Waiting for the owner:

- #1220 (D-2) and #1319: the owner said on 2026-11-12 that both need looking up first.
- #1174: close as not worth doing, or a one-writer session store as a design-first package (options on the issue).
- #1296's shard count; #1271's 4.8 MB answer (ruled: leave it); #1119's ten loaded runs (do not restart them without the owner saying when).
- #1073 and with it #1123, #1155, #800 (the licence plan is written, `program/licence-plan-frozen-exe.md`; its questions Q1 to Q4 are unanswered).
- #442, #754 (D-4: kept open), #1192 (D-5: parked).
- #178, #90, #1055, #1057, #1061: an owner action each (a Telescopius file, a phone scan, a phone pan recording).
- #1341 (filed 2026-11-30 from the WP 12.1 design): a live gyro-scale estimate before the ring closes would take about 0.7 degrees off the live overlay, at the price of trusting the compass for the first half of the ring. The owner decides whether that dependence is acceptable.

Waiting for the rig (D-9; the rig is on 0.3.49 and 0.3.50 is not deployed):

- #125, #1128, #144, #1109, #145, #308, #1108, #496, #594, #597, #789, #851, #882, #1071, #1194, #1299, and the hardware side of #1333.

Other:

- #879 needs NINA with the ASCOM simulator on the dev machine (a bench, not a code package).
- #1157: what is left is a finding fixture captured from a real `pip-audit` run against a deliberately vulnerable pin; folded into 15.2 if it can be captured offline, otherwise left with a note.

## Release

0.3.51 after wave 12 is the owner's call (plan 2). No release is cut in this plan without the owner's word, and nothing is deployed to the rig.

## Changes since this plan was written

Recorded 2026-11-30, after wave 13 closed.

- Wave 13 is closed: seven pull requests merged (#1347, #1348, #1351, #1356, #1360, #1365, #1366), ten issues closed. Usage is in `program/usage-wave13.md` on the dev machine.
- WP 15.4 (#1292, the simulated-night harness cost) was brought forward into wave 14's window, because that harness failed two unrelated pull requests on 2026-11-30.
- WP 15.7 (#1296, the shard weights) runs after 15.3 and 15.4 merge: both change what the server tests cost, so weights recorded before them would be stale.
- WP 16.2 was re-scoped by WP 12.1's outcome: the ring closure (#1344) comes first, then the held prior-free lock (#1201).
- WP 14.6's design changed its premise: the visiting order was not what failed on 2026-10-19. A 56-step grid cannot give two measured points a side on a field that measures 84 steps out, so the package caps the outer point inward instead of re-ordering the sweep.
- WP 14.4's design found the guide focal length already on the profile's optics: only the guide camera's pixel size is new, and the derived scale serves PHD2 only.
