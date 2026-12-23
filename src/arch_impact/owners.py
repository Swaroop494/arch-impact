"""CODEOWNERS: who owns the files a change touches or reaches. The last matching line wins, as on GitHub."""

from __future__ import annotations

import re
from collections import defaultdict

from . import git

LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")  # GitHub's search order


def load(root, rev: str | None) -> list[tuple[re.Pattern, list[str]]]:
    found = git.read_files(root, rev, list(LOCATIONS))
    text = next((found[p] for p in LOCATIONS if p in found), b"").decode("utf-8", errors="replace")
    rules = []
    for line in text.splitlines():
        line = line.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        pattern, *owners = line.split()
        rules.append((re.compile(to_regex(pattern)), owners))  # no owners = explicitly unowned
    return rules


def to_regex(pattern: str) -> str:
    """A CODEOWNERS (gitignore-style) pattern as a regex over repo-relative paths."""
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    directory = pattern.endswith("/")
    body = pattern.strip("/")
    # `docs/*` covers files directly in docs/, not deeper (GitHub's rule); anything else covers subfolders too
    deeper = "" if body.endswith("/*") else "(?:/.*)?"
    out, i = [], 0
    while i < len(body):
        if body.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("**", i):
            out.append(".*")
            i += 2
        elif body[i] == "*":
            out.append("[^/]*")
            i += 1
        elif body[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(body[i]))
            i += 1
    return ("^" if anchored else "(?:^|.*/)") + "".join(out) + ("/.*" if directory else deeper) + "$"


def owners_of(rules: list[tuple[re.Pattern, list[str]]], path: str) -> list[str]:
    for pattern, owners in reversed(rules):
        if pattern.match(path):
            return owners
    return []


def summary(rules, changed: set[str], impacted: set[str], area_of) -> list[dict]:
    """One row per owner: how many changed and impacted files they own, and in which areas."""
    rows: dict[str, dict] = defaultdict(lambda: {"changed": 0, "impacted": 0, "areas": set()})
    for files, key in ((changed, "changed"), (impacted - changed, "impacted")):
        for path in files:
            for owner in owners_of(rules, path):
                rows[owner][key] += 1
                rows[owner]["areas"].add(area_of(path))
    table = [{"owner": o, "changed": r["changed"], "impacted": r["impacted"], "areas": sorted(r["areas"])} for o, r in rows.items()]
    return sorted(table, key=lambda r: (-r["impacted"], -r["changed"], r["owner"]))
