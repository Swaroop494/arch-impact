"""Thin wrappers around the git command line. A `rev` of None means the working tree."""

from __future__ import annotations

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def git(root, *args: str, ok: tuple[int, ...] = (0,)) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if result.returncode not in ok:
        message = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git {' '.join(args)}: {message}")
    return result.stdout.decode("utf-8", errors="replace")


def toplevel(path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel").strip())


def default_base(root) -> str:
    """The branch a pull request would merge into: origin/HEAD, else main or master."""
    ref = git(root, "rev-parse", "--abbrev-ref", "origin/HEAD", ok=(0, 128)).strip()
    if ref and ref != "origin/HEAD":
        return ref
    for ref in ("origin/main", "origin/master", "main", "master"):
        if git(root, "rev-parse", "--verify", "--quiet", ref, ok=(0, 1)).strip():
            return ref
    raise GitError("no main or master branch found; pass --base")


def merge_base(root, base: str, head: str | None) -> str:
    return git(root, "merge-base", base, head or "HEAD").strip()


def changed_files(root, base: str, head: str | None) -> list[tuple[str, str, str]]:
    """(status, old path, new path) for every file that differs. Status is A, M, D or R."""
    out: list[tuple[str, str, str]] = []
    fields = git(root, "diff", "--name-status", "-z", "-M", base, *([head] if head else [])).split("\0")
    i = 0
    while i < len(fields) - 1:
        status = fields[i][:1]
        if status in ("R", "C"):
            old, new = fields[i + 1], fields[i + 2]
            out.append(("R", old, new) if status == "R" else ("A", new, new))
            i += 3
        else:
            path = fields[i + 1]
            out.append((status if status in ("A", "D") else "M", path, path))
            i += 2
    if head is None:  # in the working tree, untracked files are new files too
        out += [("A", p, p) for p in _untracked(root)]
    return out


def list_files(root, rev: str | None) -> list[str]:
    if rev is None:
        tracked = [p for p in git(root, "ls-files", "-z").split("\0") if p]
        return [p for p in tracked + _untracked(root) if (Path(root) / p).is_file()]
    return [p for p in git(root, "ls-tree", "-r", "--name-only", "-z", rev).split("\0") if p]


def read_files(root, rev: str | None, paths: list[str]) -> dict[str, bytes]:
    """File contents at `rev`. Files that don't exist there are left out."""
    if rev is None:
        out = {}
        for p in paths:
            try:
                out[p] = (Path(root) / p).read_bytes()
            except OSError:
                pass
        return out
    paths = [p for p in paths if "\n" not in p]  # the batch protocol is line based
    request = "".join(f"{rev}:{p}\n" for p in paths).encode()
    # one `git cat-file --batch` process instead of one `git show` per file
    data = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input=request, capture_output=True, check=True).stdout
    out, pos = {}, 0
    for p in paths:
        end = data.index(b"\n", pos)
        header = data[pos:end].split()
        pos = end + 1
        if header[-1] == b"missing":
            continue
        size = int(header[2])
        out[p] = data[pos : pos + size]
        pos += size + 1
    return out


def lines_changed(root, base: str, head: str | None) -> int:
    total = 0
    for row in git(root, "diff", "--numstat", "-z", base, *([head] if head else [])).split("\0"):
        cells = row.split("\t")
        if len(cells) >= 2 and cells[0].isdigit() and cells[1].isdigit():  # binary files show "-"
            total += int(cells[0]) + int(cells[1])
    return total


def grep_words(root, rev: str | None, words: list[str], globs: list[str]) -> list[tuple[str, int, str]]:
    """(path, line, text) for lines where any of `words` appears as a whole word."""
    if not words:
        return []
    args = ["grep", "-n", "-I", "-w", "-F"]
    for word in words:
        args += ["-e", word]
    out = []
    for row in git(root, *args, *([rev] if rev else []), "--", *globs, ok=(0, 1)).splitlines():
        if rev:
            row = row.split(":", 1)[1]  # drop the "rev:" prefix
        path, number, text = row.split(":", 2)
        out.append((path, int(number), text))
    return out


def _untracked(root) -> list[str]:
    return [p for p in git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if p]
