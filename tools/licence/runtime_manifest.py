# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Build tools/licence/release-reviewed-runtime.json from the official CPython source.

    python tools/licence/runtime_manifest.py --provenance frozen-provenance.json \\
        --cpython-source Python-3.12.16.tgz --tarball-sha256 <hex from python.org> \\
        --out tools/licence/release-reviewed-runtime.json

The frozen build reads the interpreter's standard library (about 450 modules
inside PYZ.pyz and base_library.zip) as build inputs. release_provenance.py will
not call such a file CPython's unless a reviewed manifest row names its exact
bytes, and a row needs a source_url and a review. This tool writes a row only
for a file whose bytes are identical to the same file of the CPython source
release for the interpreter's own version, and the source release is accepted
only when its SHA-256 equals the digest the operator copied from python.org.
Anything the source release does not contain byte for byte (generated
sysconfigdata modules, DLLs, libpython, files someone added) gets no row and
stays a blocker. The tool never executes the interpreter's code.

A manifest is valid for exactly one interpreter version: release_provenance.py
ignores rows whose `python` differs from the running interpreter, so a CPython
patch release on the runner needs this command run again.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import posixpath
import re
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE_URL = "https://www.python.org/ftp/python/{v}/Python-{v}.tgz"
MAX_MEMBER = 64 * 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_library(tarball, version):
    """{path below Lib/: sha256} for the standard library of the CPython source release, and its digest."""
    raw = Path(tarball).read_bytes()
    top = "Python-" + version
    library = {}
    with tarfile.open(tarball, "r:*") as archive:
        for item in archive:
            if not item.isfile():
                continue
            name = posixpath.normpath(item.name)
            if not name.startswith(top + "/Lib/") or ".." in name.split("/"):
                continue
            if item.size > MAX_MEMBER:
                raise ValueError("oversized standard library member: " + name[:120])
            library[name[len(top + "/Lib/"):]] = sha(archive.extractfile(item).read())
    return library, sha(raw)


def library_path(relative):
    """The path below Lib/ of an interpreter file named relative to sys.base_prefix, or None.

    Windows keeps the library in Lib/, POSIX builds in lib/python3.X/. Anything in
    site-packages is not the standard library, whatever the layout.
    """
    parts = relative.split("/")
    if "site-packages" in parts or "dist-packages" in parts:
        return None
    if parts[0] == "Lib":
        return "/".join(parts[1:])
    if len(parts) > 2 and parts[0] == "lib" and re.fullmatch(r"python3\.[0-9]+", parts[1]):
        return "/".join(parts[2:])
    return None


def build(provenance, library, tarball_digest):
    """(rows, unmatched): manifest rows for provable files, and the paths that got none."""
    version = provenance["python"]
    rows, unmatched, seen = [], [], set()
    for entry in provenance["files"]:
        source = entry.get("source", "")
        if not source.startswith("runtime-unreviewed:"):
            continue
        relative = source[len("runtime-unreviewed:"):]
        if relative in seen:
            continue
        seen.add(relative)
        inside = library_path(relative)
        if inside is not None and library.get(inside) == entry.get("source_sha256"):
            rows.append({
                "path": relative, "sha256": entry["source_sha256"], "python": version,
                "source_url": SOURCE_URL.format(v=version), "source_sha256": tarball_digest,
                "review": ("Byte-identical to Lib/" + inside + " in the CPython " + version
                           + " source release whose SHA-256 is " + tarball_digest
                           + ", the digest the operator took from python.org."),
            })
        else:
            unmatched.append(relative)
    return sorted(rows, key=lambda r: r["path"]), sorted(unmatched)


def merge(existing, rows, version):
    """Rows of other interpreter versions are kept; this version's rows are replaced."""
    kept = [r for r in existing if r.get("python") != version]
    return sorted(kept + rows, key=lambda r: (r["python"], r["path"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provenance", type=Path, required=True, help="frozen-provenance.json from release_provenance.py")
    parser.add_argument("--cpython-source", type=Path, required=True, help="Python-<version>.tgz from python.org")
    parser.add_argument("--tarball-sha256", required=True, help="the SHA-256 python.org publishes for that tarball")
    parser.add_argument("--out", type=Path, default=ROOT / "tools/licence/release-reviewed-runtime.json")
    args = parser.parse_args()
    provenance = json.loads(args.provenance.read_text(encoding="utf-8"))
    version = provenance["python"]
    library, digest = read_library(args.cpython_source, version)
    if digest != args.tarball_sha256.strip().lower():
        print("The source release's SHA-256 is not the digest given; nothing written.", file=sys.stderr)
        return 2
    if not library:
        print("The source release holds no Lib/ for Python " + version + "; nothing written.", file=sys.stderr)
        return 2
    rows, unmatched = build(provenance, library, digest)
    existing = []
    if args.out.is_file():
        existing = json.loads(args.out.read_text(encoding="utf-8")).get("files", [])
    manifest = {"schema_version": 1, "files": merge(existing, rows, version)}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("Runtime manifest for Python %s: %d rows written; %d interpreter files have no row" % (version, len(rows), len(unmatched)))
    for name in unmatched[:50]:
        print("  no row: " + name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
