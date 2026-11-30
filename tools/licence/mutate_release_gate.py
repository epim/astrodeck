# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Named release-gate mutants with exact-byte restoration and fresh imports."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
GATE = "tools/licence/audit_release.py"
PROOF = "tools/licence/release_provenance.py"
EVIDENCE = "tools/licence/release_evidence.py"
BUMP = "tools/licence/version_bump_evidence.py"
PREFIX = "tools.licence.test_release_gate."
MUTANTS = [
    ("frozen-private-metadata-bypass", GATE, 'if re.fullmatch(r"(?:astrodeck|astrodeck[_-]native)-[^/]+\\.dist-info/direct_url\\.json", name):', 'if False:', "AdditionalBoundaryTests.test_frozen_app_and_native_direct_url_block_even_with_verified_record"),
    ("native-installer-url-auto-approved", GATE, 'accepted = path in extensions or path in sbom_paths', 'accepted = path.endswith("/direct_url.json") or path in extensions or path in sbom_paths', "NativeFixture.test_frozen_native_direct_url_is_rejected_even_with_wheel_hash"),
    ("ignore-runtime-code-names", PROOF, 'code.co_code.hex(), code.co_name, code.co_qualname,', 'code.co_code.hex(),', "AdditionalBoundaryTests.test_code_name_and_qualname_are_runtime_visible_proof"),
    ("pyz-duplicate-member-bypass", PROOF, '    if name in seen:\n        return "PYZ member name is a duplicate', '    if False:\n        return "PYZ member name is a duplicate', "AdditionalBoundaryTests.test_pyz_duplicate_member_is_rejected_before_dict_conversion"),
    ("pyz-hidden-gap-bypass", PROOF, 'if start != cursor or end <= start:', 'if end <= start:', "AdditionalBoundaryTests.test_pyz_unexplained_payload_bytes_are_rejected"),
    ("native-machine-header-bypass", GATE, 'if not native_machine_matches(binary, platform_id):', 'if False:', "NativeFixture.test_pe_machine_cannot_be_arm_with_x64_tag"),
    ("replace-root-notices-and-reseal", GATE, 'if provenance.normalized_source(notice["THIRD-PARTY-NOTICES.md"]).strip() != provenance.normalized_source((root / "THIRD-PARTY-NOTICES.md").read_bytes()).strip():', 'if False:', "NativeFixture.test_root_notices_cannot_be_replaced_and_resealed"),
    ("replace-native-license-expression", GATE, 'if expected_license != "MPL-2.0" or package_meta.get("License-Expression") != expected_license:', 'if False:', "NativeFixture.test_native_license_expression_must_match_reviewed_project"),
    ("runtime-directory-authenticates-any-bytes", PROOF, 'if rule and sha(path.read_bytes()) == rule.get("sha256"):', 'if True:', "AdditionalBoundaryTests.test_interpreter_directory_does_not_authenticate_added_source"),
    ("binary-license-file", GATE, "    errors += license_file_errors(files, stem, package_meta)", "    errors += []", "NativeFixture.test_declared_license_file_must_be_utf8"),
    ("nul-license-file", GATE, 'if "\\0" in text:', 'if False:', "NativeFixture.test_declared_license_file_cannot_contain_binary_nul"),
    ("record-hash-bypass", GATE, 'if encoded != expected or length != str(len(files[name])):', 'if False:', "NativeFixture.test_record_hash_is_checked"),
    ("engine-seal-bypass", GATE, 'if len(extensions) != 1 or seal.get("extension_sha256") != actual_extensions:', 'if False:', "NativeFixture.test_extension_seal_is_checked_even_after_record_rewrite"),
    ("source-digest-bypass", GATE, 'if seal.get("native_source_sha256") != source_digest.hexdigest():', 'if False:', "NativeFixture.test_source_digest_is_checked"),
    ("source-archive-seal-bypass", GATE, 'if seal.get("source_archive_sha256") != actual_sources or len(actual_sources) != 1:', 'if False:', "NativeFixture.test_source_archive_seal_is_checked"),
    ("metadata-dll-smuggling", GATE, 'accepted = tail in known', 'accepted = True', "AdditionalBoundaryTests.test_server_wheel_cannot_hide_binary_in_dist_info"),
    ("new-data-auto-approved", GATE, 'if kinds.get(name) in {"x", "b"} and not is_native_payload(name, data)', 'if False and not is_native_payload(name, data)', "AdditionalBoundaryTests.test_frozen_new_data_stays_unaccounted_even_with_record"),
    ("fetch-only-grants-retained-use", GATE, 'if applies and component not in {"playerone", "dss2"} and row.get("mode") == "fetch-only":', 'if False:', "AdditionalBoundaryTests.test_fetch_only_does_not_clear_retained_service_or_artwork"),
    ("pending-owner-cleared", GATE, 'if applies and row.get("requires_owner_decision", row.get("mode") == "pending"):', 'if False:', "ArchiveAndPolicyTests.test_pending_vendor_decision_preserves_binary_but_blocks_clearance"),
    ("dss2-policy-bypass", GATE, 'if component == "dss2" and not row.get("include_tiles", True)', 'if False and not row.get("include_tiles", True)', "AdditionalBoundaryTests.test_dss2_fetch_only_policy_rejects_tiles"),
    ("review-current-source-automatically", GATE, '    if original is None:\n        return False', '    if original is None:\n        return True', "ArchiveAndPolicyTests.test_fresh_source_is_not_automatically_a_reviewed_delta"),
    ("runtime-exception-applies-to-every-module", GATE, 'all(r.get("record_verified") and r.get("source", "").startswith(rule[1]) for r in retained)', 'all(r.get("record_verified") for r in retained)', "AdditionalBoundaryTests.test_runtime_exception_does_not_cover_arbitrary_pyinstaller_modules"),
    ("python-cargo-credit-collision", GATE, 'if group is None or container.get("id") == group or moved:', 'if True:', "AdditionalBoundaryTests.test_python_and_cargo_names_do_not_overwrite_each_other"),
    ("inject-auditor-future-flags", PROOF, 'optimize=n, dont_inherit=True', 'optimize=n, dont_inherit=False', "ArchiveAndPolicyTests.test_code_proof_compiles_but_never_executes"),
    ("stale-ledger-digest-accepted", EVIDENCE, '    return row["sha256"] == digest(data)', '    return True', "LedgerTests.test_a_stale_ledger_digest_is_not_approval"),
    ("sync-approves-changed-files", EVIDENCE, '            kept.append(row)', '            kept.append(dict(row, sha256=digest((Path(root) / row["path"]).read_bytes())))', "LedgerCommandTests.test_sync_never_writes_a_digest"),
    ("approve-without-a-named-path", EVIDENCE, '    if not paths:\n        raise SystemExit("approve needs at least one --path")', '    if False:\n        raise SystemExit("approve needs at least one --path")', "LedgerCommandTests.test_approve_refuses_without_naming_what_it_approves"),
    ("stale-row-falls-back-to-base", GATE, '    if verdict is not None:\n        return verdict', '    if verdict:\n        return verdict', "LedgerTests.test_a_stale_row_poisons_a_path_equal_to_the_base"),
    ("carry-unapproved-head-copy", BUMP, '        if not evidence.approved(root, ledger, path, shown.stdout):', '        if False:', "VersionCarryTests.test_carry_refuses_when_heads_copy_was_not_approved"),
    ("ignore-python-exception-table", PROOF, 'getattr(code, "co_exceptiontable", b"").hex()', '""', "ArchiveAndPolicyTests.test_exception_handlers_are_part_of_python_proof"),
]

KILLED, SURVIVED, BROKEN = "KILLED", "SURVIVED", "BROKEN"

def run_test(root, name, cache):
    return subprocess.run([sys.executable, "-B", "-X", "pycache_prefix=" + str(cache), "-m", "unittest", name, "-q"], cwd=root, capture_output=True, text=True, encoding="utf-8")

def mutated_text(text, name, before, after):
    """The source with one row's mutation applied, or ValueError saying why the row cannot apply."""
    # Git may restore CRLF on Windows. Match the source's newline
    # style without changing unrelated bytes or restoration data.
    newline = "\r\n" if "\r\n" in text else "\n"
    before = before.replace("\n", newline)
    after = after.replace("\n", newline)
    found = text.count(before)
    if found != 1:
        raise ValueError(f"{name}: anchor {'is missing' if not found else 'is ambiguous (' + str(found) + ' matches)'}")
    return text.replace(before, after, 1)

def run_row(root, original, cache, prefix, row):
    name, filename, before, after, test = row
    result = {"name": name, "test": prefix + test}
    try:
        mutated = mutated_text(original[filename].decode("utf-8"), name, before, after)
    except ValueError as error:
        return dict(result, status=BROKEN, killed_by_assertion=False, returncode=None, reason=str(error))
    path = root / filename
    try:
        path.write_bytes(mutated.encode("utf-8"))
        run = run_test(root, prefix + test, cache)
    finally:
        path.write_bytes(original[filename])
    killed = run.returncode != 0 and "FAIL: " + test.split(".")[-1] in run.stderr and "FAILED (failures=" in run.stderr
    return dict(result, status=KILLED if killed else SURVIVED, killed_by_assertion=killed, returncode=run.returncode)

def run_mutants(root, mutants, prefix, baseline, report_path):
    """Run every row and always reach the end: a row that cannot apply is BROKEN, one nothing fails on is SURVIVED."""
    original = {name: (root / name).read_bytes() for name in {m[1] for m in mutants}}
    scratch = root / ".probe/release"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="gate-mutation-cache-", dir=scratch) as directory:
        cache = Path(directory)
        if run_test(root, baseline, cache).returncode:
            raise RuntimeError("unmodified gate tests are not green")
        try:
            results = [run_row(root, original, cache, prefix, row) for row in mutants]
        finally:
            for name, raw in original.items():
                (root / name).write_bytes(raw)
        restored = all((root / name).read_bytes() == raw for name, raw in original.items())
        green = run_test(root, baseline, cache)
        if not restored or green.returncode:
            raise RuntimeError("exact restoration or restored green suite failed")
    report = {"schema_version": 1, "mutants": results, "baseline_green": True, "restored_green": True, "exact_bytes_restored": True,
              "all_killed": all(r["status"] == KILLED for r in results),
              "source_sha256": {n: hashlib.sha256(b).hexdigest() for n, b in original.items()}}
    report_path.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report

def main():
    report = run_mutants(ROOT, MUTANTS, PREFIX, "tools.licence.test_release_gate", ROOT / 'tools/licence/release-gate-mutations.json')
    for row in report["mutants"]:
        if row["status"] != KILLED:
            print(f"{row['status']}: {row['name']}" + (f" ({row['reason']})" if "reason" in row else f" (test {row['test']} did not fail by its own assertion)"))
    counts = {s: sum(r["status"] == s for r in report["mutants"]) for s in (KILLED, SURVIVED, BROKEN)}
    print(f"Release gate mutants: {len(report['mutants'])} rows, {counts[KILLED]} KILLED, {counts[SURVIVED]} SURVIVED, {counts[BROKEN]} BROKEN; exact bytes restored; restored suite green")
    return 0 if report["all_killed"] else 1

if __name__ == '__main__':
    raise SystemExit(main())
