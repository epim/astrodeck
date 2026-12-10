# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""tools/docs/mutation_check.py leaves the tracked report alone unless asked (#1427).

The tool used to ignore its arguments and rewrite `tools/docs/mutation-evidence.md`
on every run, so even looking at it dirtied a tracked file (the defect #802
closed for two siblings). It now takes only `--record`, and `-h`/`--help` answer
before the multi-minute baseline suite starts.

Each case drives the real module against a throwaway tree; the module's own
suite runner is replaced, so nothing here runs the docs suite or mutates a
tracked source file.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = _load("astrodeck_w19_docs_mutation_check", _ROOT / "tools" / "docs" / "mutation_check.py")


class _Done:
    def __init__(self, returncode: int, stderr: str) -> None:
        self.returncode, self.stderr = returncode, stderr


def _one_mutant_tree(tmp_path: Path, monkeypatch) -> Path:
    """A throwaway `tools/docs` holding one mutable file and the tracked report,
    with `suite` answering as unittest would: green unmutated, one named
    assertion failing when mutated."""
    here = tmp_path / "tools" / "docs"
    here.mkdir(parents=True)
    (here / "thing.py").write_text("keep = 1\n", encoding="utf-8")
    tracked = here / "mutation-evidence.md"
    tracked.write_text("tracked evidence\n", encoding="utf-8")
    monkeypatch.setattr(check, "HERE", here)
    monkeypatch.setattr(check, "ROOT", tmp_path)
    monkeypatch.setattr(check, "MUTANTS", [
        ("ONE", "thing.py", "keep = 1", "keep = 2", "T.test_one", "wrong value")])

    def fake_suite(target=None):
        if target is None:
            return _Done(0, "OK")
        return _Done(1, "AssertionError: wrong value\nFAILED (failures=1)")

    monkeypatch.setattr(check, "suite", fake_suite)
    return tracked


def test_a_plain_run_leaves_the_tracked_report_alone(tmp_path, monkeypatch):
    """A verifier must not dirty tracked state: by default the report goes to
    `.probe/` and the tracked evidence file keeps its bytes.

    MUTATION: `report_path` returns the tracked path whatever `record` says.
    Observed: the tracked file's bytes changed and `.probe/` held no report.
    """
    tracked = _one_mutant_tree(tmp_path, monkeypatch)
    before = tracked.read_bytes()
    assert check.main([]) == 0
    assert tracked.read_bytes() == before, "the tool rewrote a tracked file"
    probe = tmp_path / ".probe" / "docs-mutation-evidence.md"
    assert "ONE" in probe.read_text(encoding="utf-8"), "the report was not written"


def test_record_rewrites_the_tracked_report(tmp_path, monkeypatch):
    """`--record` is the explicit way to refresh the committed evidence.

    MUTATION: ignore `--record`. Observed: the tracked file kept its old bytes.
    """
    tracked = _one_mutant_tree(tmp_path, monkeypatch)
    assert check.main(["--record"]) == 0
    assert "ONE" in tracked.read_text(encoding="utf-8")
    assert not (tmp_path / ".probe").exists()


def test_help_prints_usage_before_any_suite_runs(tmp_path, monkeypatch, capsys):
    """`--help` must not start the baseline suite or touch a file.

    MUTATION: drop the `-h`/`--help` branch. Observed: the usage text is
    refused as an unknown argument and no usage line is printed to stdout.
    """
    tracked = _one_mutant_tree(tmp_path, monkeypatch)
    before = tracked.read_bytes()

    def forbidden(target=None):
        raise AssertionError("the suite ran for --help")

    monkeypatch.setattr(check, "suite", forbidden)
    assert check.main(["--help"]) == 0
    assert "--record" in capsys.readouterr().out
    assert tracked.read_bytes() == before
    assert not (tmp_path / ".probe").exists()


def test_an_unknown_argument_is_refused_before_any_suite_runs(tmp_path, monkeypatch):
    """An unknown flag exits with the usage line instead of starting a run.

    MUTATION: drop the unknown-argument check. Observed: the run proceeded and
    the suite was called.
    """
    tracked = _one_mutant_tree(tmp_path, monkeypatch)
    before = tracked.read_bytes()

    def forbidden(target=None):
        raise AssertionError("the suite ran for an unknown argument")

    monkeypatch.setattr(check, "suite", forbidden)
    with pytest.raises(SystemExit) as exc:
        check.main(["--recrod"])
    assert "--record" in str(exc.value)
    assert tracked.read_bytes() == before


def test_the_docker_page_says_no_release_carries_a_wheel_or_an_image():
    """The Docker page must not tell the reader to download a wheel from a
    release asset, or to pull an image, as if either existed (#1426); it says
    plainly that neither does and names the build route that works. The claims
    ledger carries the same sentence, so the page is held to it by the docs gate.

    MUTATION: restore "Download the wheel ... from the assets of the release
    you are building" and drop the note. Observed: the page promised a release
    asset no release has carried.
    """
    import json

    page = (_ROOT / "docs" / "guide" / "install-docker.md").read_text(encoding="utf-8")
    flat = " ".join(page.split())
    assert "No release carries a native wheel yet" in flat
    assert "no image has been published from a release since v0.3.28" in flat
    assert "python packaging/build_native.py --out native-wheels" in flat
    assert "from the assets of the release you are building" not in flat
    assert "To skip the build, pull the published image" not in flat
    ledger = json.loads((_ROOT / "tools" / "docs" / "setup-claims.json").read_text(encoding="utf-8"))
    rows = [r["claim"] for r in ledger if r["page"] == "docs/guide/install-docker.md"]
    assert any("No release carries a native wheel yet" in claim for claim in rows)
    assert any("packaging/build_native.py --out native-wheels" in claim for claim in rows)
    assert not any("from the assets of the release you are building" in claim for claim in rows)


def test_the_dockerfile_error_does_not_claim_a_published_image():
    """The REQUIRE_NATIVE failure message sent the reader to a published image
    that no release builds (#1426); it now names the build route instead, and
    the reverse-proxy compose comment no longer says "the release's wheel".

    MUTATION: restore "the published image ghcr.io/epim/astrodeck already
    carries the engine" in the message. Observed: the error pointed at an image
    that does not exist for the current release.
    """
    dockerfile = " ".join((_ROOT / "Dockerfile").read_text(encoding="utf-8").split())
    assert "already carries the engine" not in dockerfile
    assert "published image ghcr.io" not in dockerfile
    assert "packaging/build_native.py --out native-wheels" in dockerfile
    proxy = (_ROOT / "deploy" / "reverse-proxy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "the release's wheel" not in proxy


def test_the_docs_readme_names_record_as_the_refresh():
    """The README that tells a person to run the tool says which flag refreshes
    the tracked evidence."""
    readme = (_ROOT / "tools" / "docs" / "README.md").read_text(encoding="utf-8")
    assert "mutation_check.py --record" in readme
