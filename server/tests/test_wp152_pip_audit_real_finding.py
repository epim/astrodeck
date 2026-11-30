# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""tools/pip_audit_retry.py reads a transcript that a real pip-audit printed (#1157).

``fixtures/pip_audit_real_finding.txt`` is the merged stdout and stderr of

    pip-audit -r requirements.txt --no-deps --disable-pip      (pip-audit 2.10.1)

run on 2026-11-30 against a file holding the one line ``requests==2.19.1``, a
release with published advisories (CVE-2018-18074 and later ones). The
hand-written finding in ``test_1106_pip_audit_retry.py`` has the summary on its
first line and in the singular; the real tool prints two warnings first, then
``Found 10 known vulnerabilities in 1 package``, then a table that repeats
rows. The reader must treat that shape as a finding.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "pip_audit_retry.py"
REAL = (Path(__file__).parent / "fixtures" / "pip_audit_real_finding.txt").read_bytes().decode("utf-8").replace("\r\n", "\n")


def _load():
    spec = importlib.util.spec_from_file_location("pip_audit_retry_real", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_the_fixture_is_a_real_transcript_with_the_summary_after_the_warnings():
    lines = REAL.splitlines()
    assert lines[0].startswith("WARNING:pip_audit._cli:")
    assert any(line.startswith("Found 10 known vulnerabilities in 1 package") for line in lines)
    assert "PYSEC-2018-28" in REAL


def test_a_real_finding_is_classified_as_a_finding():
    module = _load()
    assert module.classify(1, REAL) == module.FINDING


def test_a_real_finding_fails_at_once_without_retrying(capsys):
    module = _load()
    calls = []

    def runner(command):
        calls.append(command)
        return 1, REAL

    code = module.run(["pip-audit"], attempts=3, delay=0, runner=runner, sleep=lambda seconds: None)
    assert code == 1
    assert len(calls) == 1
    assert "PYSEC-2018-28" in capsys.readouterr().out
