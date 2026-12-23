"""Changed API specs (OpenAPI, protobuf, GraphQL), checked by their own diff tools when those are installed.

The tools only ever get argument lists and two temp files, never a shell.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from . import git
from .model import Finding
from .rules import Context, tick

TIMEOUT = 60  # seconds per tool run
MAX_FINDINGS = 20  # per spec file
OPENAPI = re.compile(rb'^\s*"?(openapi|swagger)"?\s*:', re.M)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
WHAT = {"oasdiff": "an OpenAPI spec", "buf": "a protobuf file", "graphql-inspector": "a GraphQL schema"}


def tool_for(path: str, data: bytes) -> str | None:
    suffix = PurePosixPath(path).suffix.lower()
    if suffix == ".proto":
        return "buf"
    if suffix in (".graphql", ".gql"):
        return "graphql-inspector"
    # shortcut: a line check, not a YAML parse; a nested `openapi:` key could match too
    if suffix in (".yaml", ".yml", ".json") and OPENAPI.search(data):
        return "oasdiff"
    return None


def find_tool(name: str) -> list[str] | None:
    """The command that runs `name`, if it is on PATH."""
    path = shutil.which(name)
    return [path] if path else None


def spec_changes(ctx: Context) -> list[Finding]:
    if not ctx.config.spec_tools:
        return []
    modified = [(old, new) for status, old, new in ctx.changed if status in ("M", "R") and PurePosixPath(new).suffix.lower() in
                (".proto", ".graphql", ".gql", ".yaml", ".yml", ".json")]
    if not modified:
        return []
    after = git.read_files(ctx.root, ctx.head_rev, [new for _, new in modified])
    before = git.read_files(ctx.root, ctx.base_rev, [old for old, _ in modified])
    out = []
    for old, new in modified:
        if old not in before or new not in after or before[old] == after[new]:
            continue
        name = tool_for(new, after[new])
        if name is None:
            continue
        command = find_tool(name)
        if command is None:
            out.append(Finding("info", "spec-unchecked", f"{WHAT[name]} changed; install `{name}` to check it for breaking changes", new, 1))
            continue
        out += run(name, command, new, before[old], after[new])
    return out


def run(name: str, command: list[str], path: str, old: bytes, new: bytes) -> list[Finding]:
    filename = PurePosixPath(path).name
    with tempfile.TemporaryDirectory() as tmp:
        base, rev = Path(tmp, "base", filename), Path(tmp, "revision", filename)
        for file, data in ((base, old), (rev, new)):
            file.parent.mkdir()
            file.write_bytes(data)
        args = {
            "oasdiff": ["breaking", "-f", "json", str(base), str(rev)],
            "buf": ["breaking", str(rev.parent), "--against", str(base.parent), "--error-format", "json"],
            "graphql-inspector": ["diff", str(base), str(rev)],
        }[name]
        try:
            result = subprocess.run([*command, *args], capture_output=True, timeout=TIMEOUT, cwd=tmp, stdin=subprocess.DEVNULL)
            stdout = ANSI.sub("", result.stdout.decode("utf-8", errors="replace"))
            items = list(PARSERS[name](stdout))
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
            return [Finding("info", "spec-unchecked", f"`{name}` could not check it: {tick(type(error).__name__ + ': ' + str(error))}", path, 1)]
    if not items and result.returncode != 0:
        why = result.stderr.decode("utf-8", errors="replace").strip().splitlines()[:1] or [f"exit code {result.returncode}"]
        return [Finding("info", "spec-unchecked", f"`{name}` could not check it: {tick(why[0])}", path, 1)]
    return [Finding(severity, "spec-change", f"`{name}`: {tick(text)}", path, line or 1) for severity, text, line in items[:MAX_FINDINGS]]


def parse_oasdiff(out: str):
    for item in json.loads(out or "[]"):
        where = " ".join(filter(None, (item.get("operation"), item.get("path"))))
        text = f"{where}: {item['text']}" if where else item["text"]
        yield "breaking" if item.get("level", 3) >= 3 else "info", text, (item.get("revisionSource") or {}).get("line", 1)


def parse_buf(out: str):
    for row in out.splitlines():
        if row.strip():
            item = json.loads(row)
            yield "breaking", item["message"], item.get("start_line", 1)


def parse_graphql_inspector(out: str):
    for row in out.splitlines():
        row = row.strip()
        mark, text = row[:1], row[1:].strip()
        if mark in ("✖", "⚠", "✔") and text and not text.startswith("Detected"):
            yield "breaking" if mark == "✖" else "info", text, 1


PARSERS = {"oasdiff": parse_oasdiff, "buf": parse_buf, "graphql-inspector": parse_graphql_inspector}
