# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Four checks that nothing ran, or that ran by accident, now gate a pull request (WP 15.1).

#1156  the photosphere simulator's suite runs from ci.yml behind its own area and `ci-ok` needs it
#1269  `windows-com` no longer tests a tag condition that ci.yml's triggers can never satisfy
#1294  the release gate's own tests run on a pull request that touches the gate
#1338  one pinned Rust toolchain in ci.yml and release.yml, so a new clippy arrives on purpose

Every claim about what a job runs or skips is read from the workflow text and from
tools/ci/areas.json here, never assumed. Run with:
    python -B -m unittest discover -s tools/ci -p 'test_*.py'
The workflow classes need PyYAML (the `changes` job installs it).
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
WORKFLOWS = REPO / ".github" / "workflows"
sys.path.insert(0, str(HERE))

import already_green  # noqa: E402
import changed_areas  # noqa: E402

SIM = "photosphere-sim"
GATE = "release-gate"


def load_workflow(name: str) -> dict:
    import yaml  # PyYAML: installed by the `changes` job

    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # The `on:` key loads as True under YAML 1.1.
    return workflow.get("on", workflow.get(True))


def as_list(value) -> list:
    return [value] if isinstance(value, str) else list(value or [])


def pick(paths, config, event="pull_request"):
    return changed_areas.select_areas(paths, event, config, ref="refs/pull/7/merge")


class SimulatorGateTests(unittest.TestCase):
    """#1156: a red simulator run blocks the pull request that caused it; an untouched one costs nothing."""

    def setUp(self):
        self.config = changed_areas.load_config(HERE / "areas.json")
        self.ci = load_workflow("ci.yml")
        self.job = self.ci["jobs"][SIM]

    def test_the_simulator_has_its_own_area(self):
        self.assertIn(SIM, self.config["areas"])

    def test_a_change_to_the_simulator_selects_its_job(self):
        for path in ("tools/photosphere_sim/sim/score.py",
                     "tools/photosphere_sim/fixtures/chartyard-shortpan-60/manifest.json",
                     "tools/photosphere_sim/tests/test_score.py",
                     "ui/src/next/hubs/sky/sheets/__sim__/replay.ts"):
            self.assertIn(SIM, pick([path], self.config), path)

    def test_a_change_the_simulator_cannot_see_costs_it_nothing(self):
        for path in ("server/astrodeck/hub.py", "relay/relay/server.py", "ui/src/App.tsx",
                     "native/Cargo.toml", "tools/licence/audit_release.py",
                     "docs/superpowers/plans/2026-11-30-open-issue-plan-3.md"):
            self.assertNotIn(SIM, pick([path], self.config), path)

    def test_the_scanner_sources_are_not_in_the_area_because_no_simulator_test_imports_them(self):
        # tests/test_independence.py fails the suite when a simulator file names ui/src; the UI
        # tests under pano/ are what grade the scanner, and the ui job runs them.
        self.assertNotIn(SIM, pick(["ui/src/next/hubs/sky/sheets/pano/horizon/horizonTrace.ts"], self.config))

    def test_a_workflow_or_map_change_runs_it_with_everything_else(self):
        for path in (".github/workflows/photosphere-sim.yml", "tools/ci/areas.json"):
            self.assertIn(SIM, pick([path], self.config), path)

    def test_every_repo_path_a_simulator_test_reads_outside_its_package_is_in_the_area(self):
        # `ROOT` in tests is tools/photosphere_sim, so ROOT.parents[1] is the repository root.
        # A new read of ui/ or server/ must join the area, or the suite stops guarding it.
        pattern = re.compile(r"ROOT\.parents\[1\]((?:\s*/\s*\"[^\"]+\")+)")
        found = {}
        for path in sorted((REPO / "tools" / "photosphere_sim").rglob("*.py")):
            if "node_modules" in path.parts or "fixtures" in path.parts:
                continue
            for match in pattern.finditer(path.read_text(encoding="utf-8")):
                parts = re.findall(r"\"([^\"]+)\"", match.group(1))
                found["/".join(parts)] = path.relative_to(REPO).as_posix()
        self.assertTrue(found, "the scan found no read outside the package: has the pattern gone blind?")
        for directory, reader in sorted(found.items()):
            self.assertIn(SIM, changed_areas.owners(directory + "/probe.ts", self.config),
                          "%s (read by %s)" % (directory, reader))

    def test_the_job_runs_the_called_workflow_behind_its_area_and_the_already_green_rule(self):
        self.assertEqual(self.job["uses"], "./.github/workflows/photosphere-sim.yml")
        self.assertIn("changes", as_list(self.job["needs"]))
        condition = str(self.job["if"])
        self.assertIn("needs.changes.outputs.%s == 'true'" % SIM, condition)
        self.assertIn("needs.changes.outputs.already-green-%s != 'true'" % SIM, condition)

    def test_ci_ok_waits_for_the_simulator(self):
        self.assertIn(SIM, as_list(self.ci["jobs"]["ci-ok"]["needs"]))

    def test_the_called_workflow_is_not_also_a_trigger_of_its_own(self):
        # Two triggers would run the suite twice on one pull request, and the standalone
        # run would be the path-filtered one that blocks nothing.
        on = triggers(load_workflow("photosphere-sim.yml"))
        self.assertEqual(sorted(on), ["workflow_call", "workflow_dispatch"])

    def test_the_called_workflow_has_no_concurrency_block_of_its_own(self):
        # A called workflow shares its caller's concurrency context: a group here would
        # cancel the caller's own run.
        self.assertNotIn("concurrency", load_workflow("photosphere-sim.yml"))

    def test_the_job_is_named_so_the_already_green_rule_can_find_it(self):
        # A job that calls a workflow is reported as `<name> / <called job>`. already_green
        # matches `<job>` or `<job> (...)`, so the name carries the runner in brackets.
        name = self.job["name"]
        self.assertTrue(name.startswith(SIM + " ("), name)
        answer = {"total_count": 1, "jobs": [
            {"name": name + " / sim", "status": "completed", "conclusion": "success", "run_attempt": 1}]}
        self.assertIsNone(already_green.job_refusal(SIM, {"run_attempt": 1}, answer))
        answer["jobs"][0]["conclusion"] = "failure"
        self.assertIn("failure", already_green.job_refusal(SIM, {"run_attempt": 1}, answer))

    def test_the_suite_stays_on_the_runner_where_it_is_green(self):
        # #1331: the Windows-recorded fixtures differ on Linux. Until the float JSON is
        # compared with a tolerance (WP 15.6) the called workflow stays on Windows.
        jobs = load_workflow("photosphere-sim.yml")["jobs"]
        self.assertEqual({job["runs-on"] for job in jobs.values()}, {"windows-latest"})
        self.assertIn("windows", self.job["name"])


class ReleaseGateAreaTests(unittest.TestCase):
    """#1294 item 1: tools/licence/test_release_gate.py runs on a pull request that touches the gate."""

    # What the tests open outside tools/licence/, from an audit hook over a full run
    # (2026-11-30): the modules they import and the licence texts they read.
    READ_OUTSIDE = (
        "tools/credits_registry.py",
        "tools/gen_credits.py",
        "tools/licence_policy.py",
        "tools/licence_texts/mpl-2.0.txt",
    )

    def setUp(self):
        self.config = changed_areas.load_config(HERE / "areas.json")
        self.ci = load_workflow("ci.yml")
        self.job = self.ci["jobs"][GATE]

    def test_the_gate_has_its_own_area(self):
        self.assertIn(GATE, self.config["areas"])

    def test_a_change_to_what_the_issue_names_selects_it(self):
        for path in ("tools/licence/audit_release.py", "tools/licence/test_release_gate.py",
                     "packaging/build_native.py", ".github/workflows/release.yml"):
            self.assertIn(GATE, pick([path], self.config), path)

    def test_a_change_to_what_the_gate_tests_read_selects_it(self):
        for path in self.READ_OUTSIDE:
            self.assertTrue((REPO / path).is_file(), path)
            self.assertIn(GATE, pick([path], self.config), path)

    def test_a_change_elsewhere_does_not_select_it(self):
        for path in ("server/astrodeck/hub.py", "relay/relay/server.py", "ui/src/App.tsx",
                     "tools/photosphere_sim/sim/score.py", "native/Cargo.toml"):
            self.assertNotIn(GATE, pick([path], self.config), path)

    def test_the_job_runs_the_gate_tests_behind_its_area_and_the_already_green_rule(self):
        self.assertIn("changes", as_list(self.job["needs"]))
        condition = str(self.job["if"])
        self.assertIn("needs.changes.outputs.%s == 'true'" % GATE, condition)
        self.assertIn("needs.changes.outputs.already-green-%s != 'true'" % GATE, condition)
        commands = "\n".join(step.get("run", "") for step in self.job["steps"])
        self.assertIn("unittest discover -s tools/licence -p 'test_release_gate.py'", commands)

    def test_the_command_is_the_one_release_yml_runs_at_a_tag(self):
        # The same line, so the pull request runs what the tag will run.
        release = load_workflow("release.yml")
        commands = "\n".join(step.get("run", "") for step in release["jobs"]["selftest"]["steps"])
        self.assertIn("python -B -m unittest discover -s tools/licence -p 'test_release_gate.py'", commands)
        ours = "\n".join(step.get("run", "") for step in self.job["steps"])
        self.assertIn("python -B -m unittest discover -s tools/licence -p 'test_release_gate.py'", ours)

    def test_ci_ok_waits_for_it(self):
        self.assertIn(GATE, as_list(self.ci["jobs"]["ci-ok"]["needs"]))

    def test_the_job_installs_nothing_because_the_tests_need_only_the_standard_library(self):
        # Measured with a bare interpreter (no site-packages) on a depth-1 clone: 113 tests,
        # about 8 s. An install step would only add a way for the job to fail for the network.
        runs = [step.get("run", "") for step in self.job["steps"]]
        self.assertFalse([r for r in runs if "pip install" in r], runs)


class WindowsComTagTests(unittest.TestCase):
    """#1269: a condition on a tag in a workflow no tag starts."""

    def setUp(self):
        self.ci = load_workflow("ci.yml")

    def test_no_condition_names_a_tag_unless_a_trigger_can_start_on_one(self):
        tags = "tags" in (triggers(self.ci).get("push") or {})
        for name, job in sorted(self.ci["jobs"].items()):
            if "refs/tags/" in str(job.get("if", "")):
                self.assertTrue(tags, "job %s tests a tag, and ci.yml's push trigger has no tags:" % name)

    def test_windows_com_runs_on_main(self):
        self.assertEqual(str(self.ci["jobs"]["windows-com"]["if"]).strip(), "github.ref == 'refs/heads/main'")

    def test_the_comment_names_main_as_the_coverage_of_a_tagged_commit(self):
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        comment = text.split("  windows-com:\n", 1)[1].split("    if:", 1)[0]
        self.assertIn("tag", comment)
        self.assertIn("main", comment)
        self.assertNotIn("and on tags", comment)


class RustToolchainPinTests(unittest.TestCase):
    """#1338: the toolchain is a version, the same in ci.yml and release.yml, never `stable`."""

    ACTION = re.compile(r"^dtolnay/rust-toolchain@([0-9a-f]{40})$")
    FLOATING = re.compile(
        r"rust-toolchain@(stable|beta|nightly)\b|rustup\s+(update|default\s+(stable|beta|nightly))"
        r"|rustup\s+toolchain\s+install\s+(stable|beta|nightly)")

    def pins(self, name):
        """(job, uses, toolchain) for every Rust toolchain step of one workflow."""
        found = []
        for job_name, job in load_workflow(name)["jobs"].items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("dtolnay/rust-toolchain@"):
                    found.append((job_name, step["uses"], (step.get("with") or {}).get("toolchain")))
        return found

    def test_ci_and_release_each_install_the_toolchain_somewhere(self):
        self.assertTrue(self.pins("ci.yml"))
        self.assertGreaterEqual(len(self.pins("release.yml")), 2)

    def test_every_toolchain_step_names_one_exact_version(self):
        for workflow in ("ci.yml", "release.yml"):
            for job, _, toolchain in self.pins(workflow):
                self.assertRegex(str(toolchain), r"^[0-9]+\.[0-9]+\.[0-9]+$", "%s %s" % (workflow, job))

    def test_ci_and_release_use_the_same_version_in_every_job(self):
        versions = {(w, job): toolchain for w in ("ci.yml", "release.yml") for job, _, toolchain in self.pins(w)}
        self.assertNotIn(None, versions.values(), versions)
        self.assertEqual(len(set(versions.values())), 1, versions)

    def test_the_action_is_pinned_by_commit(self):
        # Its `stable` branch is a moving ref; `master` takes the version as an input, and
        # a commit cannot be moved under us.
        for workflow in ("ci.yml", "release.yml"):
            for job, uses, _ in self.pins(workflow):
                self.assertRegex(uses, self.ACTION, "%s %s" % (workflow, job))

    def test_the_native_job_keeps_clippy_and_rustfmt(self):
        native = load_workflow("ci.yml")["jobs"]["native"]["steps"]
        step = next(s for s in native if str(s.get("uses", "")).startswith("dtolnay/rust-toolchain@"))
        self.assertEqual(sorted(x.strip() for x in step["with"]["components"].split(",")), ["clippy", "rustfmt"])

    def test_no_workflow_asks_for_a_floating_toolchain(self):
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(self.FLOATING.search(text), path.name)

    def test_the_pin_says_how_to_bump_it(self):
        text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        lines = text.splitlines()
        at = next(i for i, line in enumerate(lines) if "uses: dtolnay/rust-toolchain@" in line)
        comment = "\n".join(lines[max(0, at - 14):at]).lower()
        self.assertIn("bump", comment)
        self.assertIn("release.yml", comment)
        self.assertIn("one pull request", comment)


class NeedsNameJobsThatExistTests(unittest.TestCase):
    """A `needs:` that names a job nobody defined makes the workflow invalid, and the run never starts."""

    def test_every_needs_in_every_workflow_names_a_job_of_that_workflow(self):
        for path in sorted(WORKFLOWS.glob("*.yml")):
            jobs = load_workflow(path.name)["jobs"]
            for name, job in jobs.items():
                for needed in as_list(job.get("needs")):
                    self.assertIn(needed, jobs, "%s: job %s needs %s" % (path.name, name, needed))


if __name__ == "__main__":
    unittest.main()
