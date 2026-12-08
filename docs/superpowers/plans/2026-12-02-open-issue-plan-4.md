# Open-issue plan 4: one wave (wave 17)

Written 2026-12-02 against main at `afa980dd` (tree `7a45a6f5`, CI green), adversarially reviewed twice and corrected,
2026-12-06 and 2026-12-07 (section 12; main was still `afa980dd` on 2026-12-07). The owner's request: do every remaining
issue that needs no input from the owner in one wave; plan it so local test runs are few, so nothing goes upstream that
would waste a CI run, and so Sonnet 5.5 and Haiku 5.5 implementers deliver without rework.

Every number in this document is computed (`plan4/tools/mkplan.py`, `plan4/tools/digest.py`, the ledger) or measured, and
says which. The generated tables are in `plan4/tables.md`; the per-package briefs in `plan4/briefs/`; the per-issue work
orders in `plan4/ground/`; the rules for implementers in `COMMON.md` and `plan4/WAVE17.md`.

## 1. Scope

91 issues were open at planning. Counted by code:

- 43 issues are built, in 36 packages. 31 of them close; 12 advance and stay open, each for a stated reason (a device, a
  recording, or a decision of the owner's). Two more issues, filed during planning and so outside the 91, are built with
  a package and stay open (#1431 with 17.10, #1436 with 17.23): 45 issues in the packages in all.
- 9 issues get an answer without code (a comment carrying the evidence, or a question to the owner): #178, #442, #496,
  #754, #800, #1057, #1061, #1364, #1367.
- 39 issues are not in the wave: 17 wait on the owner (#766 #1055 #1058 #1073 #1119 #1155 #1174 #1201 #1220 #1296 #1333
  #1341 #1358 #1384 #1387 #1390 #1408), 17 need the rig or a real device (#90 #125 #144 #145 #308 #594 #597 #851 #879 #882
  #1071 #1128 #1299 #1344 #1349 #1377 #1401), 5 are umbrellas with a member waiting on one of those (#1108 #1109 #1117
  #1123 #1192).

How the line was drawn. Each of the 51 issues that looked buildable was grounded by a reader (Sonnet) who traced the
defect in the tree at `afa980dd` and wrote a work order. The 40 that did not were reviewed twice by fresh reviewers, the
second time with the issue bodies read from a local cache, because my first instruction to readers omitted the bodies
(`gh issue view --comments` prints comments only). The second review confirmed 24 of 28, found a buildable part in two
(#1388 taken, #1071 declined), and found one already ruled by the owner but held (#1220).

### Rulings on scope (mine, each reversible)

- P1. #1319 and #1361 join: one is the owner's own request, the other states its own design.
- P2. The report-only parts of #1416 and #1417 join as one scorer package. No gate, floor or ruling moves; both stay open.
- P3. #1119 stays out: its done-when is ten loaded full runs, and those are stopped on the owner's word.
- P4. A Linux rehearsal of CI's server job was built during planning (section 6).
- P5. #1388 joins for steps 1 and 3 only: one characterisation test per guard of what a paused run does today, and the
  docstring corrected. Step 2, making a paused run react, is the owner's: an operator often pauses to put hands on the rig.
- P6. #1071's possible part (a flip latch that does not read the pier side) stays out: it is unverified, it changes when
  a meridian flip is judged due, and flips are not validated on the rig. The observation goes on the issue.
- P7. #1220 stays with the owner: ruling D-2 of 2026-11-10 exists, but on 2026-11-12 the owner said it needed looking up.
- P8. #1367 is deferred whole. Its buildable option reorders the calls of the only exposure path of the ASIAIR backend on
  one assumption no fake can prove (the box writes no file before the save command). If the assumption is wrong, every
  ASIAIR exposure fails. A fallback that keeps the old rule when the new one finds nothing would re-open the very case the
  issue is about, so there is no safe half. The design and the reproduction go on the issue.
- P9. #1364 stays out: whether the unused parameter is removed or wired depends on #1350 point 1, the owner's.
- P10. #1057 stays out, as its reader recommends: the cure rests on the simulator's compass-noise model.
- P11. Four verified side findings are small enough, and close enough to a package, to be built with it: the #1422
  defect in two more test files (17.10), the aborted card's cause sentence (17.4), two camera aborts that swallow a
  failed stop without a word (#1436, with 17.23), and, added after the review, a guiding hold whose length leaks into
  the per-frame overhead (#1431, one statement in a branch 17.10 already edits). The other side findings are filed and
  not built (section 9).
- P12. #1395 stays open after its package: the verifier found the simulated panel also ignores filter and gain.
- P13 (after the review). #1357 stays open: its item 5 is a decision nobody has made, so a closing line would have
  closed it with a part unbuilt. #1372 closes instead of staying open: the cap is what its first clause asks for, and
  the docstring now states the range the model was fitted on.

Defaults taken where a work order left a choice to the owner, each stated in the brief. Most keep today's behaviour;
the ones that change what the rig does are marked, and section 10 gives each its cost:

- #1354 (changes behaviour): only a role that dropped out and did not come back skips the ten minute wait. A device call
  that ran past its bound still waits, as today. A stop from before a restart is now waited out too.
- #1352 (changes behaviour): a session whose every candidate has set is spent and the cooler warms; where a panel is
  only waiting out its centring set-aside the cooler is held, as today.
- #1357: items 1 to 4; item 5 a comment correction only, and the issue stays open for it.
- #1370 (changes behaviour): after a failed fit an auto-sweep tries up to two more positions (one cannot produce a fit).
- #1372: the cap on by default. #1376: a visible row, no delete, no overwrite. #1404: `--of` required. #1412: 30 s.
- #1389 (changes behaviour): the rotator's angle is trusted for 900 s, the watch's own bound.
- #1410 (changes behaviour): calibration frames, day darks included, heal a dropped camera like light frames do.
- #1415: Branch A unless the pre-stated rule says otherwise, and then only on my word.
- #1319: the `#/next` sheet keeps its row.

## 2. Packages

36 packages, in `plan4/tables.md` (generated): 33 for Sonnet 5.5, 3 for Haiku 5.5 (test-only or three-line changes whose
code is written out in the work order). No package uses Opus.

The partition rule is ownership by FUNCTION. Two issues that edit the same function are in one package, or in two
packages of which the second starts from the first's merged work. After partition the generator finds 14 files that more
than one package edits and 11 pairs of packages that name the same function; all 11 are serial, none parallel. Every
brief lists, for each shared file, which other package edits which functions and whether it runs before, after or beside.
The generator sees only the names a work order writes in backticks after a path, so this table is a floor, and the
adversarial review of ownership (section 12) was asked to find what it cannot see; it found the generator dropping the
second line of a wrapped bullet, which is corrected, and every order now lists one file per line with every function,
constant and test it touches. The generator also lists 159 names that an order puts in an existing file and that are
not in that file at `afa980dd`; I read the list for the production files and each is a name the package adds.

25 packages start with no predecessor. Eleven wait:

- 17.2 on 17.1, and 17.3 on both (the resume arm; 17.2's tests import helpers from a test file 17.1 rewrites);
- 17.5 on 17.4 (two route handlers), and 17.6 on 17.5 (the UI half of #1376 needs the server half for its browser probe);
- 17.11 on 17.1, and 17.13 on 17.1 and 17.11 (`_hold_for_clear`);
- 17.15 on 17.14, 17.16 on 17.8, 17.14 and 17.15, and 17.17 on 17.16 (the focus host and its harness; the longest
  chain, four packages deep);
- 17.26 on 17.12 (one function of one browser probe);
- 17.29 on 17.28 (17.29 measures what 17.28 changes).

Concurrency: five implementers at a time (the machine's memory is the limit, by the owner's standing rule). Chain heads
and the large packages go first: 17.14, 17.1, 17.4, 17.8, 17.28, then 17.7, 17.18, 17.9, 17.10, 17.19, 17.23, 17.12,
then the rest in number order; a waiting package starts as soon as its predecessors are on the integration branch. The
focus chain sets the wave's length: its four packages run one after another whatever else is free.

## 3. What an implementer is given, and why it should not need rework

1. A work order per issue (54 orders, 7,676 lines; 45 of them, 6,958 lines, are for the issues in a package): the
   defect located in the tree with quoted lines, ONE design, the files and functions one file per line, the tests by
   name with what each asserts and which are red today, the existing test files to run with the grep that found them,
   mutants given as exact `old` and `new` text with the test that kills each, CI hazards for those tests, the
   neighbours, and the closing evidence.
2. A brief per package: base, worktree, rulings that override the order, the computed list of files it may change, the
   computed list of who else is in each shared file.
3. `WAVE17.md`: authority order, what to do when the order and the tree disagree (the tree wins on facts; a design that
   cannot work stops the package instead of being replaced), the test budget, the mutant tool, the CI differences every
   test must survive, the report format.
4. A mutant tool (`plan4/tools/run_mutants.py`) that backs up by bytes, restores, compares sha256, and counts a mutant as
   killed only when the test that should care is the one that fails. It reads the failing lines of pytest, of
   `cargo test` and of the UI runner, passes an environment to every command, and can rebuild the wheel around a mutant
   of Rust code. Self-tested on 32 checks, with real cargo transcripts.
5. For the packages that need the native wheel: a build script proven on main's tree (15 s, tree left clean).

Each package hands back uncommitted. I then check `git status` against the brief's file list, read the report (runs
made, deviations, needs outside its files, findings), and review: a fresh Sonnet reviewer for the 21 packages marked
`sonnet` in the table (large, safety or hardware facing, or shared machinery), my own read of the diff for the 15 small
ones. A reviewer gets the brief, the work order, the issue and the diff, and is asked to refute: is each acceptance point
held by a test that fails without the change; is anything outside the ownership list touched; does any test carry a
real-time bound, a clock, a float golden. Findings go back to the same implementer, at most twice; then I rule.

## 4. Test budget

| Who | Runs | How many |
|---|---|---|
| Implementer | its new test files, red | 1 |
| Implementer | new files + the order's existing files + the pins that apply, green | 1 (2 only if code changed after) |
| Implementer | the mutant tool on its new files and the existing files the order names as a mutant's killer | 1 per kind of command (pytest, cargo, UI) |
| Coordinator, per package | none | 0 |
| Coordinator, integrated tree | static gates; Windows related run; Linux full server run; clock sweep; UI full run; simulator; native; platform gates | 1 each |

No implementer runs a full suite, the UI suite or the simulator suite. That removes 36 UI full runs (about 8 minutes
each) that COMMON rule 12 would have asked for. The full suites run once each, on one frozen committed tree.

## 5. Integration

One branch, `wave17/integration`, from `afa980dd`, in its own worktree. As each package passes review I commit it in its
own worktree with explicit pathspecs (one commit per package; the message names its issues without a closing keyword)
and cherry-pick that commit onto the integration branch in a fixed order: predecessors before followers, otherwise by
package number. A waiting package's worktree is created from the integration branch once its predecessors are on it.

A cherry-pick that conflicts: if it is a shared table (`_ratchet.py`, `_ALLOWED_SILENT_PASS`, `areas.json`) or two
adjacent single lines, I resolve it and note it; anything else goes back to the later package's implementer with the
integrated file. I run no test at a cherry-pick. Three seams get a read at integration because no single package can see
them: the #1376 row contract (17.5 serves what 17.6 reads; 17.6 builds on 17.5, so its browser probe exercises the real
route), `end_cause` (17.4 renders what 17.1 leaves alone), and the cloud-hold bound's exception class (17.1 raises what
17.11 asserts on). Three packages edit `_hold_for_clear` (17.1 a `raise`, 17.11 one loop statement, 17.13 the docstring),
and `test_mosaic_spec_claims.py` reads that function's source: the file is in each of their runs and in stage 2. If
17.29's pre-stated rule says admit, Branch B's replays are run on the integration branch, not on a package tree.

## 6. Before anything goes upstream

The pull request runs, measured on recent runs: `changes`, `server` in three shards on Linux (4 cores, UTC, newest
dependencies, a 60 s ceiling per test), `windows-private-state`, `container-security` on two architectures, `ui`,
`native` (Rust pinned to 1.100.1), `photosphere-sim / sim` (640 tests, about 12 minutes), `privacy`, `docs`. Package
17.32 rewrites a comment in `ci.yml`, and any edit under `.github/` turns every area on, so `relay`,
`orangepi-security` and `release-gate` run too. A second push cancels a running run.

The rehearsal, built and measured during planning:

- A clone of the repository on Linux (WSL Ubuntu 24.04, ext4, LF line ends) with a virtual environment resolved the way
  CI resolves it on the day it was made (numpy 2.5.5, astropy 8.0.3, FastAPI 0.165.0, Pillow 13.0.0, pytest 9.2.0; the
  shared Windows environment has numpy 2.4.6, astropy 7.2.0, FastAPI 0.142.2). The setup script does not upgrade an
  existing environment, so it is rebuilt at the start of stage 3 (section 8): a dependency released since is otherwise
  met first on the hosted runner. `plan4/tools/wsl_setup.sh`, `wsl_run_shards.sh`.
- Baseline on main, three shards pinned to 4 cores with 4 workers (measured: `-n auto` gives 4 under the pin), UTC, the
  ceiling enforced, run alone on the machine: shard 1 257 s, shard 2 343 s, shard 3 241 s of wall clock (248.4, 331.6 and
  232.8 s of pytest time), 14 minutes in all. 20,556 tests collected, the same split as CI.
- One baseline red: `test_connect_api.py::test_connect_rig_primary_derived_role_is_accepted` took 133.9 s in its call
  phase there, over the 60 s ceiling. Measured since: the test posts a real connect for a NINA primary, and how long
  that takes depends on the machine (0.16 s when its file runs alone on Linux, 21.3 s when its file runs alone on
  Windows, 133.9 s inside the full Linux run). On the hosted runner it is not among the 30 slowest tests of its shard in
  four recent runs, so it is not a risk to the wave's CI run. Selected alone by its id it fails in 2 s on both systems
  (`unknown backend 'nina'; registered: []`): it needs an earlier test to have loaded the backend registry. Why the full
  Linux run is the slow case is not established. Filed (section 9). It is the one expected red of a rehearsal run.
- No other test took over 25 s there. The rehearsal machine is faster than a hosted runner by a factor that differs by
  shard. The pytest step of four recent CI runs (46775430074, 46757840584, 46761553980, 46758340318) took 314 to 401 s
  for shard 1, 373 to 420 s for shard 2 and 323 to 443 s for shard 3: 1.26 to 1.61, 1.12 to 1.27 and 1.39 to 1.90 times
  the rehearsal. Shard 2's figure is flattered by the 133.9 s test above, and one test has measured 24, 28, 47 and 60 s
  across four CI runs. So the ceiling of 60 s on a slow runner is about 31 s here. How the integrated run is read:
  stage 3 records every duration (`--durations=0`, as main does) and is compared test by test with the baseline logs. A
  test is flagged if it is over 25 s, or over 10 s and more than 30 percent slower than at the baseline, or new and over
  10 s. A flagged test is run alone three times on Linux; if it stays over 25 s it goes back to its package to be made
  cheaper before anything is pushed.

The gates, each once, on the frozen committed integration tree (merge `origin/main` first if it moved; every gate
wrapped by `scripts/gate_run.py` so a green is tied to a tree):

| Stage | What | Where | Time |
|---|---|---|---|
| 0 | freeze: commit, `git add` new files, `changed_areas.py` read | Windows | 2 min |
| 1 | static: `git diff --check`, ASCII and header lines of new files, privacy scan (both forms) of the files AND of the 36 commit messages and the pull request body, closing-keyword check of the same text (`plan4/tools/prepush_text_check.py`), tools/ci tests after staging, docs checks, `npm run typecheck`, release-gate tests | Windows | 3 min |
| 2 | related run: the server test files the work orders name (computed, `plan4/union-tests.json`) plus the 14 files of main's `windows-com` job, collected through `plan4/tools/only_files.py` (explicit paths cost 0.27 s each per worker), wheel built from the integration tip, `-n 12`; then the copy scanners (`-k "vocabulary or words or copy or wording or promise"`) | Windows | about 10 min, not measured |
| 3 | server full run, three shards, 4 cores, UTC, `CI=true`, shard 3 first, every duration recorded, in the rebuilt environment, with nothing else running; before it, `netstat` must show nothing listening on the Alpaca, NINA and PHD2 default ports (WSL shares the machine's loopback) | Linux | 14 min (baseline) |
| 3b | at eight clock offsets, `TZ=UTC0`, `-p shift_clock`: the wave's own new and edited server test files, and the existing files that reach the hour-dependent code the wave changes (those naming `ResumeArm`, `resume_arm`, `_await_target_window` or `_rotation_already_set`, about 60); beside it, the three #1422 files repeated 30 times at `-n 4` | Windows | about 30 min, behind stage 3 |
| 4 | UI full run with `TZ=UTC`, then `npm run build`; the new UI test files once more on Linux if `npm ci` works in the clone | Windows | 9 min |
| 5 | simulator suite with `CI=1` | Windows | 13.4 min (measured 804 s) |
| 6 | native: `cargo +1.100.1 fmt`, `clippy -D warnings`, `test --workspace`, `test -p astro-star --features parallel` (CI's second command), the integration wheel, `pytest -m native`; `windows-private-state` pair; `docker compose config`; relay and Orange Pi tests; `pip-audit` (in the Linux environment), `npm audit`, `cargo audit` last | Windows, Linux | 12 to 15 min, not measured |
| 7 | prove the tree did not move; `origin/main` unchanged | Windows | 1 min |

Order: 0, 1, 2, then 3 alone, then 3b beside 4, 5 and 6, then 7. About 65 minutes of wall clock. Stage 2 goes before
stage 3 on purpose: eight packages edit `engine.py` and five edit `hub.py`, so the related run is where a seam between
two packages shows first, and a fix there would void a full run started beside it. Stage 3's verdict is not its exit
code (the baseline has one known red): it is "exactly the one known test id failed, and no other".

Why stage 2 exists beside stage 3: CI never runs the server suite on Windows, and the rig is Windows. The related run is
the only Windows evidence for the wave's server changes. It also carries the `windows-com` files, which CI runs only on
main after the merge, where a red is a red main.

A red at any stage: read which test failed and why before touching anything. A fix goes back through its package's
named tests, is committed, and re-runs only what the diff can reach, unless it touches `hub.py`, `engine.py`, `app.py`,
`config.py`, `conftest.py`, `_simhub.py`, `_group_harness.py` or `pyproject.toml`: then stage 3 runs again in full (14
minutes; the wave edits the first three, so a late fix there is the expected cost of a second run).

What the rehearsal cannot show, stated so nobody reads a green as more than it is: the hosted runner's speed and
processor draw; the hosted Windows token; advisory databases and dependency releases between the rehearsal and the push;
whether main's already-green rule skips the simulator job after 17.32 (it fails safe: no skip); and the whole of
`container-security`. That job builds the image and boots the server inside it on Linux, on `python:3.15-slim` with
freshly resolved dependencies, on two architectures; `docker compose config` shows none of it, and its live test refuses
to run off Linux. The wave adds no dependency and the job was green on 2026-12-01 on the same `Dockerfile`, so the risk
is low, but CI is its only grader unless Docker is started here and the image built once (section 8, optional).

One known flake is not the wave's: `test_native_guider_assistant_e2e.py::test_assistant_e2e_on_sim` in the `native` job
failed 5 of 10 loaded runs (#1119, run 42902133046) and has no fix in the tree. A red `native` job is read against that
test before anything is touched.

## 7. Upstream

One pull request from the integration branch, one commit per package, merged with a MERGE COMMIT (not a squash), so
main's already-green rule can skip the jobs the pull request already passed. The body carries one `Closes #N.` line for
each of the 31 issues that close and `Part of #N` for the 14 that stay open, and nowhere else a closing keyword before a
number; `tools/prepush_text_check.py` scans every commit message and the body for that before the push. I read the
`photosphere-sim / sim` job itself, not only `ci-ok`. One run on the pull request, one on main.

Some closing and part-of lines carry a sentence saying what was NOT done, so that a closed issue does not claim more
than was built:

- #1420 closes: the count the issue asks for is in the pull request text, not in a closure-record field, and no count
  was taken on a real recording (none is in the repository). That count is carried to #1344 by a comment.
- #1393 closes: its point 2 ("still ends at the plan's stop time") cannot be met as written, because a target-less hold
  has no plan stop time in this tree; it ends at release, at the 45 minute bound or at the safety gate.
- #1415 stays open: admitted or left by the rule stated before the measurement, on simulator cases only.
- #1357 stays open for its item 5; #1436 for NINA's transport path and the optional busy `last_error`; #1431 for the
  skip gate and a hold on a calibration target.

If the pull request's run is red anyway: read the failing job's log first; fix on the branch through the same gates;
wait for a running run to end before pushing again; record the miss and its class in the usage report.

After the merge: a comment on each of the 14 open issues saying what landed and what is left; the comment on #1344;
the closing-evidence comments for #442, #496 and #754; the owner's questions posted on the issues they belong to;
`program/usage-wave17.md` with usage and wall clock per package, the usage measured from the transcripts by component
(section 11 says why) and the times from clock readings; the plan memory note updated.

## 8. Prerequisites at wave start (on the owner's go-ahead)

1. Install the Rust toolchain CI pins beside the default: `rustup toolchain install 1.100.1 --component clippy rustfmt`.
   A download from the official Rust servers. Without it clippy here cannot vouch for CI (#1338 was that).
2. `npm ci` in `tools/photosphere_sim` of the three worktrees that replay the simulator (17.28, 17.29, 17.30), and once
   in the Linux clone's `ui` for stage 4's second half.
3. Refresh the issue cache and confirm `origin/main` is still `afa980dd`; if it moved, re-run `mkplan.py` against the
   new tree: its name check lists every function a work order names that is not in the file it names.
4. Build the base wheel with 1.100.1; build `wheels-17/after-14` when 17.14 is on the integration branch. Only 17.14
   edits Rust, so that wheel is also the integration wheel of stages 2 and 6.
5. The integration worktree needs what a package worktree gets: the `ui/node_modules` link for stage 4 and `npm ci` in
   its `tools/photosphere_sim` for stage 5 (without it the simulator run dies on renderer errors after 13 minutes).
6. At the start of stage 3: rebuild the Linux environment (`wsl_setup.sh --fresh`, a download from PyPI) and install
   `pip-audit` into it, as CI's first shard does.
7. Optional: start Docker Desktop and build the image once from the integration tree (it pulls two base images). Without
   it `container-security` is graded by CI alone.

## 9. Found during planning, outside the 91 issues

Twelve readers reported fifteen things outside their issues. A verifier checked each against the tree: 14 stand in whole
or part, 1 is refuted. The review and the correction pass found more. I read every draft, and filed sixteen issues
(#1426 to #1441) and six comments between 2026-12-02 and 2026-12-06 (the tracker now has 107 open, counted from a
fresh fetch; the counts in section 1 are of the 91 that were open when planning began).

- Comments on existing issues: #1422 (the same defect in two more test files), #1357 (one more reader of item 4),
  #1359 (the code that makes the tie, with a demonstration), #1395 (the simulated panel ignores filter and gain),
  #1388 (the sun watch, see #1438), #1433 (the bound that makes it unreachable today).
- Built with a package (P11): the three tests of the #1422 comment (17.10), the reader of the #1357 comment (17.4),
  #1436, two camera aborts that swallow a failed stop (17.23), and #1431, a guiding hold that leaks into the overhead
  average (17.10). Both issues stay open for a named remainder (section 7).
- Filed from the review and the correction pass, and not in this wave:
  - #1438 the sun watch stands down for a paused run (it defers to `engine.running`, which stays true across a pause).
    A second question for the owner under #1388; it is a safety question and I did not rule on it;
  - #1439 the UI test runner's short summary never lists a failing case printed with a ballot-x mark (the mutant tool
    now reads those lines itself);
  - #1440 a safety stop out of the end-of-night day darks re-ends a finished night as aborted, and the first
    wind-down's warm ramp is never asked for;
  - #1441 a night whose plan has day darks ends with the published state left at "running" (reproduced by me on the
    unchanged tree: with no day darks the state is `complete`, with three it is `running`).
- Filed from the first readers' reports, and not in this wave, because none has a grounded work order:
  - #1426 the Docker install page names a wheel and an image no release carries (the image job is `skipped` in every
    tag run after v0.3.28, checked run by run);
  - #1427 `tools/docs/mutation_check.py` ignores `--help` and rewrites a tracked file;
  - #1428 the simulated filter wheel sleeps real time under the fast-test flag (0.41 s a move, measured);
  - #1429 an Alpaca transport error bypasses the in-exposure heal;
  - #1430 a cloud hold never heals a dropped camera (needs `reconnect_resume` on; it is off by default);
  - #1432 five of seven calibration-reuse refusals are silent;
  - #1433 the sweep machine can re-emit a move for ever (latent, unreachable today);
  - #1434 the resume arm ends the night while a set-aside panel is about to return;
  - #1435 the Bahtinov spike order is decided by exact ties (54 of 80 synthetic frames changed their picked angles);
  - #1437 the connect test that makes a real connection and fails alone (mine, from the rehearsal's baseline).

## 10. For the owner

Decisions I took that you may want to reverse: P1 to P13 and the defaults under them (section 1). Each default is
stated in its package's brief, so reversing one is a one-line change before dispatch.

### 10.1 The five defaults that change what the rig does at night

- #1354. After a stop caused by a device role that dropped out and did not come back, auto-resume no longer waits ten
  minutes. Every other unsafe stop waits as today, including a device call that ran past its bound: a hung park, slew
  or flip is not a link that was reopened. New with it: a stop recorded before a server restart, and a run that began
  and ended between two checks, are waited out too (today both get no wait). The wait itself is not shortened: after a
  run the arm watched it still counts from the first check that finds the engine idle, so the park's own minutes are
  not taken out of it (the second review pass caught a draft that did take them out). Two questions the order leaves
  you, both defaulted to no: should the config-driven stops (guiding required, cooling required, autofocus failed, an
  instruction's abort, roof reopen failed) skip the wait, and should an expired device call?
- #1352. A session whose every candidate has set for the night is spent, and the cooler warms. Where a panel is only
  waiting out its 45 minute centring set-aside the cooler stays held, as today. The arm itself still ends the night's
  attempts in that second case: that is #1434, filed and not built, and yours to decide.
- #1370. After a failed fit an auto-sweep tries up to two more positions before it fails (the issue says one; one
  cannot produce a fit). Cost: at most two more frames on a sweep that would have failed anyway. It is off for a typed
  step. Its span bound is kept as the issue asks, but cannot be reached in the default direction; the order says so.
- #1389. The rotator shortcut trusts the last solved angle for 900 s, the camera-turn watch's own bound. A refusal
  costs one solve per hop (about 83 s) and never a rotation; it is paid only by a rig whose saved lights are not
  solved, or that has no solved light in the last 900 s. Is 900 s the right age?
- #1410. Calibration frames, day darks included, heal a dropped camera the way light frames do. If the heal fails
  during the day darks, the night that had already finished is ended again as aborted. That is today's ending for any
  safety stop in that phase (#1440, filed); the package records it in a test and does not correct it. I kept day darks
  in because a camera that cannot be reopened cannot be warmed either, and an alert is truer than a silent stop.

### 10.2 Choices inside the orders that the issue text did not make

- #1363 covers a path the issue's list does not name (`measure_guide_offset`): it too sets the "no light" verdict and
  cleared nothing after a good solve. The change only clears a veto after a good solve.
- #1394: the validation frame's exposure no longer draws the fill clock (the ring orbits for the whole frame); a few
  seconds once per sweep.
- #1400: the condition dial's stops become 216 px wide so the three long labels fit, so a drag moves one stop per
  216 px. Keyboard and a tap on a neighbour's visible edge work as before; the filter dial is unchanged.
- #789: the new line in the Target modal reads "rotator: each panel is commanded its own angle, turning up to N deg
  between hops". Is the wording acceptable?
- #1361 keeps two of today's behaviours on purpose: a failed deferred sweep goes on with the warning, and a ladder
  that never slews drops the owed sweep with one log line.

### 10.3 What you lose, and what was not shown

- #1319 on the classic polar screen: the custom exposure box (a non-preset solve exposure can then be set only through
  the API), the always-visible binning, filter and offset readouts (they are two taps deep on the dial), the filter
  pending note, and the idle strip (an idle screen is empty where it was). The binning clamp is kept. The `#/next`
  sheet keeps its row, because it has no speed dial; say if it should go too.
- #1385 marks a camera dropped on one failed transport call or the device's own "not connected". How long may a
  healthy NINA, ASIAIR or Alpaca camera go without answering? Without the devices it cannot be tuned; a too-eager mark
  costs one spurious reconnect. The issue stays open for that.
- #1420 and #1415 are decided on the four simulator cases; no real ring recording is in the repository.
- Two orders hold unit tests of the Rust sweep machine that were traced by hand and not run (#1370 tests 4 and 7,
  #1396 test 6). A second reader traced them again step by step and got the same positions and verdicts (section
  12.4). Each order still says what the implementer does if the first run disagrees.
- `container-security` cannot be rehearsed here without Docker; CI alone grades it. The `native` job has a known
  flake that is not the wave's (section 6).

### 10.4 Questions and actions added to the list already owed to you

- #1388 and #1438, safety: what should a paused run do when the sky turns unsafe, and should the sun watch keep
  watching a paused run? The wave only records today's behaviour in tests.
- #1357 item 5; #1364 remove or keep the parameter (the issue itself says "Decide under #1108"); #1220 does D-2 stand.
- #178 one real Telescopius file; #800 leave open or retarget the dangling reference; #1367 is there an ASIAIR to
  check one fact on.
- #1440 and #1441: two defects in the end-of-night day darks, found while reviewing #1410, not built.
- Usage reports: every `usage-waveN.md` so far, and plan 3's 8,881.8k, are in a unit that understates the flow
  (section 11).

## 11. Cost

### 11.1 Planning, measured

Measured from the session's transcripts by `plan4/tools/planning_cost.py` (result in `plan4/review/planning-cost.json`),
from the owner's request (2026-12-02T03:09Z) to 2026-12-07T08:54Z. The stretch holds three sittings with idle gaps
between them, so it is not a wall-clock cost. All 29 subagents ran on Sonnet 5.5; none on Opus.

| Phase | Subagents | Sum of final contexts | Output | Cache writes | Cache reads |
|---|---|---|---|---|---|
| Grounding, boundary and side-finding readers | 16 | 5,268,494 | 1,527,991 | 5,071,908 | 301,922,400 |
| First adversarial pass and its corrections | 9 | 4,007,815 | 1,280,868 | 8,136,439 | 360,448,000 |
| Second adversarial pass | 2 | 849,867 | 225,189 | 847,797 | 53,955,868 |
| Second-pass corrections | 2 | 372,063 | 96,744 | 322,332 | 11,201,286 |
| All subagents | 29 | 10,498,239 | 3,130,792 | 14,378,476 | 727,527,554 |
| The coordinator (Fable 5.2, 298 turns) | | | 582,438 | 3,011,045 | 78,485,230 |

Uncached input is 5,874 tokens for the subagents and 620 for the coordinator.

### 11.2 The unit of every earlier usage report

A finding of this planning: the `subagent_tokens` figure a finished subagent reports is the size of its LAST context,
not what it processed. Every `usage-waveN.md` so far, and plan 3's 8,881.8k, are sums of that figure. It is the
"sum of final contexts" column above, kept so the numbers can be compared. Measured on this stretch, for each token of
that column the subagents read 69.3 tokens from cache, wrote 1.37 to cache and produced 0.30 of output. Two things
follow:

- In the old unit this planning cost 10.5M, more than plan 3's whole execution (8.9M for 26 pull requests).
- The old unit ranks packages fairly against each other, and understates the flow by the ratios above. From wave 17
  on, `usage-waveN.md` reports all four columns per package, from the transcripts.

### 11.3 Execution, an estimate and not a measurement

In the old unit, so it compares with plan 3: plan 3 spent 341.6k per pull request; 36 packages at that rate is about
12.3M; with 21 reviewers and the integration work, 13M to 17M. Wall clock: five at a time, about 5 to 7 hours of
building, then about 1 hour of gates and 30 minutes of CI.

## 12. Adversarial review of this plan

### 12.1 First pass

Eight reviewers (Sonnet 5.5), read-only, each told to refute and given the rules in `plan4/review/REVIEW17.md`. A
finding counted only with both sides quoted from files the reviewer had opened. Reports: `plan4/review/adv-*.md`.
Counted by code from the report headings (`plan4/tools/review_counts.py`); two reports' own summary lines differ by
one from their headings.

| Reviewer | Scope | Findings | Blocker | Rework | CI risk | Note |
|---|---|---|---|---|---|---|
| A | ownership: who edits which function | 9 | 0 | 3 | 0 | 6 |
| B1 | orders: resume arm and holds | 13 | 1 | 6 | 1 | 5 |
| B2 | orders: engine and devices | 16 | 0 | 8 | 1 | 7 |
| B3 | orders: API and UI | 18 | 2 | 12 | 0 | 4 |
| B4 | orders: focus and guiding | 20 | 0 | 14 | 0 | 6 |
| B5 | orders: simulator and tools | 17 | 0 | 9 | 0 | 8 |
| C | tests, budget, the rehearsal of CI | 15 | 0 | 2 | 4 | 9 |
| D | scope, closing lines, what the owner is told | 15 | 1 | 4 | 1 | 9 |
| all | | 123 | 4 | 58 | 7 | 54 |

The four blockers and their cures:

1. #1357 was to close with its item 5 unbuilt (D). It stays open (P13).
2. #1354: the ten minute wait was measured from a time that moved at every tick, so a sky stop could be waited on
   without end (B1). The deadline is now fixed once per stop and kept, and each line of that has a mutant.
3. #1376: the UI package's browser probe could not be built without the server half (B3). 17.6 now starts after 17.5
   and probes the real route.
4. #789: package 17.27 changed a TypeScript type and owned neither test file that builds a value of it (B3). The
   order now lists both.

### 12.2 What changed

- The orders. I ruled on every finding (`plan4/review/RULINGS.md`); six correction agents applied the rulings and
  recorded each change (`plan4/review/fix-*.md`). 43 of the 52 orders changed and two were written new (#1431, #1436).
  By the fix records: 128 corrections, none withdrawn, one item needing a ruling (given), and 21 items "not settled",
  each a fact only an implementer's first run can show, with the order saying what to do either way.
- The chain. Six waiting packages became eleven (section 2): 17.2 after 17.1, 17.6 after 17.5, 17.17 after 17.16,
  17.26 after 17.12, 17.29 after 17.28.
- Closing lines. #1357 stays open; #1372 closes; #1436 and #1431 join as part-of (P11, P13).
- The generator dropped the second line of a wrapped bullet, so a brief could omit functions its order named. Fixed;
  every order now lists one file per line.
- The mutant tool read only pytest output. It now reads cargo and UI output, takes an environment and a per-mutant
  build step, and reports a failed build as its own verdict (32 self-test checks, run by me).
- The rules (`plan4/WAVE17.md` sections 3 to 5, 8): three guard tests in every GREEN run; one mutant run per kind of
  command; RED by `-k` for tests added to an existing file; the order's file list outranks a shorter brief.
- The gates (section 6): a text check of commit messages and the body before the push; the `windows-com` job's file
  list run locally; stage 3b widened to about 60 files, with the three #1422 files repeated 30 times under load; the
  per-shard ratios recomputed from four CI runs.

### 12.3 What I did not take, and why

- A characterisation test for #1367 (D): it would pin what a fake box does, and the open fact is what the real box
  does. No grounded order exists for it. The proposal goes on the issue.
- Closing #1395 by moving its remainder to a new issue (D): the remainder is the same defect in the same function.
- Building #1434 and #1440: each changes how a night ends, neither has a reviewed order, and #1434 is a decision.
- A switch that leaves day darks out of #1410 (D): reason in section 10.1.
- #1435 (Bahtinov ties, the pattern of #1359): its fixtures would need re-recording; filed, not built.

### 12.4 Second pass

The corrections were themselves design work, so two fresh reviewers (Sonnet 5.5, read-only, told to refute) read what
the correction pass had written: the orders it wrote new or redesigned, and the unit tests of the Rust sweep machine
that had been traced by hand. Reports: `plan4/review/adv2-engine-devices.md`, `plan4/review/adv2-resume-ui-focus.md`.

| Report | Scope | Findings | Blocker | Rework | CI risk | Note |
|---|---|---|---|---|---|---|
| 1 | engine and devices: #1431, #1436, #1422, #1410, #1385, #1194 | 9 | 1 | 2 | 0 | 6 |
| 2 | resume arm, UI, focus: #1354, #1352, #1357, #1370, #1396, #1319, #789 | 18 | 0 | 6 | 0 | 12 |
| all | | 27 | 1 | 8 | 0 | 18 |

What it found:

1. The blocker, #1385: the second half of one test used a stop lane that #1194, built just before it in the same
   package, has already retired by then. It is now a test of its own on its own session, and the mutant it kills is
   named.
2. #1354, safety (rework): the stop's time is stamped before the park, and the arm cannot act while the run's task
   lives, so a wait measured from the stamp gave the wind-down's own minutes away, all of them behind a wind-down of
   ten minutes. My ruling: the wait is not shortened. After a run the arm watched it counts from the first check that
   finds the engine idle, as today. The stamp is the base only where today there is no wait at all: a stop from
   before a restart, and a run that began and ended between two checks.
3. The other seven rework findings: in #1431, a mutant that was two edits where the tool takes one, and a control
   test that would have been red today; in #1354, #1352 and #1357, mutants whose text could not match the code (a
   name not imported, wrong indentation); a wrong function named on a Files line of #1357; and where one line goes
   in #789.

What it confirmed and left alone: the three hand-traced Rust tests (traced again, same positions and verdicts); the
#1352 helper against the five functions it calls; seven sequences of the #1354 deadline (restart, a stamp ahead of
the clock, a clock step, a second stop, a re-arm, a window reopening, stale saves).

How it was applied: report 1 by me (`plan4/review/patch6.py`); report 2 by two correction agents under my rulings
(`plan4/review/RULINGS2.md`, records `fix2-X.md` and `fix2-Y.md`), then by me (`patch7.py`, `patch8.py`). Ten orders
changed, one brief ruling, one ownership entry and one sentence of the brief generator. The briefs regenerate with 0
problems and 0 pairs of packages editing one function at the same time.

Not taken: a guard against a stored stop time that is not a number (report 2, a note). Such a value already gives
no wait, the same answer the guard would give, and a line no test can see is not written; the order says why.

What no second reader has seen: the #1354 rule in its final form. I changed it twice after the second pass, both
times on my own reading. First, a stop counts as the watched run's own only when it is stamped inside the stretch the
arm watched; without that, an old stop record on another session would have waited ten minutes each time any run
ended. Second, the arm's constructor does not read its clock; my first wording did, and two existing tests count the
clock's readings and would have turned red. Each line of the final rule has a mutant with a named killing test
(mutants 8 to 14 of the order), on paper until the implementer's mutant run. For that reason I read package 17.1's
diff myself in addition to its reviewer.
