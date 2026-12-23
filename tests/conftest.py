"""Each scenario is a tiny repo: one commit with `before`, one with `after`, then arch-impact runs on it."""

from __future__ import annotations

import itertools
import shutil
import subprocess
from pathlib import Path

import pytest

from arch_impact.analyze import analyze


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def write(root: Path, files: dict[str, str]) -> None:
    """Make the working tree hold exactly `files`."""
    for child in root.iterdir():
        if child.name != ".git":
            shutil.rmtree(child) if child.is_dir() else child.unlink()
    for path, content in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(tmp_path):
    """repo(before) -> path of a new repo with `before` committed on main."""
    counter = itertools.count()

    def make(before: dict[str, str]) -> Path:
        root = tmp_path / f"repo{next(counter)}"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        for key, value in (("user.email", "test@example.com"), ("user.name", "test"), ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
            git(root, "config", key, value)
        write(root, before)
        git(root, "add", "-A")
        git(root, "commit", "-qm", "before")
        return root

    return make


@pytest.fixture
def run(repo):
    """run(before, after) -> the report for the commit that turns `before` into `after`."""

    def run(before: dict[str, str], after: dict[str, str], **options):
        root = repo(before)
        write(root, after)
        git(root, "add", "-A")
        git(root, "commit", "-qm", "after")
        return analyze(str(root), base="HEAD~1", head="HEAD", **options)

    return run


def findings(report, rule: str | None = None, **fields):
    return [f for f in report.findings if (rule is None or f.rule == rule) and all(getattr(f, k) == v for k, v in fields.items())]


def change(report, name: str):
    return next(c for c in report.changes if c.id.endswith("::" + name))
