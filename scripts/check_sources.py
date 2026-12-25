#!/usr/bin/env python3
"""Source, licence and hygiene self-check for the VelaPay delivery.

1. verifies every sha256 in docs/sha256-manifest.json and that the manifest
   covers exactly the shipped source/documentation files;
2. requires the licence, provenance, third-party notice and SBOM documents;
3. scans every text file for credentials, loopback hosts, raw IPs, 40-hex
   commit hashes and e-mail addresses that are not reserved example.invalid.

Prints "SOURCES PASS ..." and exits 0 only when all checks hold.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs" / "sha256-manifest.json"
TOP = ["README.md", "LICENSE", "NOTICE.md", "THIRD_PARTY.md", "task.toml", "Dockerfile", "instruction.md"]
DIRS = ["environment", "tests", "verifier", "solution", "scripts", "checkpoints", "docs"]
TEXT_SUFFIXES = {".py", ".sh", ".md", ".txt", ".toml", ".json", ".jsonl", ".svg", ".yml", ".yaml", ".cfg", ".ini", ".log", ".patch", ".ndjson", ".csv"}
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", "tmp"}
SKIP_NAMES = {"sha256-manifest.json"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def covered_files():
    out = []
    for name in TOP:
        p = ROOT / name
        if p.is_file():
            out.append(p)
    for d in DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            if any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
                continue
            if p.name in SKIP_NAMES or p.name == ".DS_Store":
                continue
            out.append(p)
    return out


def text_files():
    out = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
            continue
        if p.suffix.lower() in TEXT_SUFFIXES or p.name in ("LICENSE", "Dockerfile", ".gitignore"):
            if p.stat().st_size <= 4 * 1024 * 1024:
                out.append(p)
    return out


def main():
    problems = []
    if not MANIFEST.is_file():
        print("SOURCES FAIL manifest missing")
        return 1
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    listed = manifest["files"]
    for rel, digest in listed.items():
        p = ROOT / rel
        if not p.is_file():
            problems.append("manifest lists missing file " + rel)
        elif sha256(p) != digest:
            problems.append("hash mismatch " + rel)
    actual = {p.relative_to(ROOT).as_posix() for p in covered_files()}
    for rel in sorted(actual - set(listed)):
        problems.append("file not covered by manifest: " + rel)
    for rel in sorted(set(listed) - actual):
        problems.append("manifest entry not in covered tree: " + rel)

    required = ["README.md", "LICENSE", "NOTICE.md", "THIRD_PARTY.md", "docs/provenance.md",
                "docs/sbom.cdx.json", "docs/milestones.md", "docs/dependency-graph.svg",
                "docs/trial-audit.md", "docs/sha256-manifest.json"]
    for rel in required:
        if not (ROOT / rel).is_file():
            problems.append("required document missing: " + rel)
    lic = (ROOT / "LICENSE").read_text(encoding="utf-8")
    if "Apache License" not in lic or "Version 2.0" not in lic:
        problems.append("LICENSE is not the Apache-2.0 text")
    prov = (ROOT / "docs" / "provenance.md").read_text(encoding="utf-8")
    for needle in ("Apache-2.0", "AI training", "synthetic", "seed.py"):
        if needle not in prov:
            problems.append("provenance.md lacks statement: " + needle)
    try:
        json.loads((ROOT / "docs" / "sbom.cdx.json").read_text(encoding="utf-8"))
    except ValueError as exc:
        problems.append("SBOM is not valid JSON: %s" % exc)

    # Banned strings are assembled at runtime so this file does not match itself.
    banned = [
        ("clawhunt credential prefix", "cph" + "_"),
        ("bearer header", "Authorization" + ": Bearer"),
        ("github token prefix", "gh" + "p_"),
        ("aws key prefix", "AK" + "IA"),
        ("private key block", "BEGIN " + "PRIVATE KEY"),
        ("loopback hostname", "local" + "host"),
        ("loopback ipv4", "127." + "0.0.1"),
        ("unspecified ipv4", "0." + "0.0.0"),
    ]
    ipv4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
    sha40 = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{40}(?![0-9a-fA-F])")
    email = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
    url = re.compile(r"https?://([^/\s)\"'>]+)")
    checked = 0
    for p in text_files():
        rel = p.relative_to(ROOT).as_posix()
        try:
            blob = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        checked += 1
        low = blob
        for label, needle in banned:
            if needle in low:
                problems.append("%s: banned %s" % (rel, label))
        m = ipv4.search(low)
        if m:
            problems.append("%s: raw IPv4-like string" % rel)
        m = sha40.search(low)
        if m:
            problems.append("%s: 40-hex commit-like string" % rel)
        for m in email.finditer(low):
            if m.group(1).lower() != "example.invalid":
                problems.append("%s: non-reserved e-mail domain %s" % (rel, m.group(1)))
        for m in url.finditer(low):
            host = m.group(1).lower()
            if host not in ("www.apache.org", "www.w3.org"):
                problems.append("%s: unexpected URL host %s" % (rel, host))

    if problems:
        for line in problems[:40]:
            print("SOURCES PROBLEM", line)
        print("SOURCES FAIL problems=%d files=%d manifest_files=%d" % (len(problems), checked, len(listed)))
        return 1
    print("SOURCES PASS files=%d manifest_files=%d hashes_ok=%d banned=0 emails=reserved-only"
          % (checked, len(listed), len(listed)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
