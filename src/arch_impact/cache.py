"""Parse each file once: facts are cached by git blob SHA, and big batches are parsed in parallel.

The cache is one pickle file per extractor version. Only entries used by the latest run are kept, so it
stays the size of one checkout. Point it at a folder only you (or your CI cache) can write: loading a
pickle runs code, so never restore one produced by an untrusted job.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .langs import extract
from .model import FileFacts

PARALLEL_FROM = 300  # files to parse before worker processes pay for their start-up


def blob_sha(data: bytes) -> str:
    """The id git gives this content, so a cache warmed from any commit matches every other."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def code_version() -> str:
    """Changes whenever the extractor or the facts it returns change."""
    here = Path(__file__).parent
    digest = hashlib.sha1(sys.version.encode())
    for path in sorted([here / "model.py", *(here / "langs").glob("*.py")]):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


class FactCache:
    def __init__(self, folder: str | os.PathLike | None):
        self.file = Path(folder) / f"facts-{code_version()}.pickle" if folder else None
        self.old: dict = {}
        self.used: dict = {}
        if self.file and self.file.is_file():
            try:
                self.old = pickle.loads(self.file.read_bytes())
            except Exception:  # a cache from an older run or a broken write is just a miss
                self.old = {}

    def parse(self, sources: dict[str, bytes], hashed: set[str]) -> dict[str, FileFacts]:
        out, todo = {}, []
        for path, data in sources.items():
            key = (path, path in hashed, blob_sha(data))
            if key in self.old:
                self.used[key] = self.old[key]
            else:
                todo.append((key, data))
        for (key, _), facts in zip(todo, _extract_all([(k[0], data, k[1]) for k, data in todo])):
            self.used[key] = facts
        for path, data in sources.items():
            facts = self.used[(path, path in hashed, blob_sha(data))]
            if facts is not None:
                out[path] = facts
        return out

    def save(self) -> None:
        if self.file is None or self.used.keys() == self.old.keys():
            return
        self.file.parent.mkdir(parents=True, exist_ok=True)
        for stale in self.file.parent.glob("facts-*.pickle"):  # left by an older extractor
            if stale != self.file:
                stale.unlink(missing_ok=True)
        temp = self.file.with_suffix(".tmp")
        temp.write_bytes(pickle.dumps(self.used, protocol=pickle.HIGHEST_PROTOCOL))
        temp.replace(self.file)  # atomic: a crash never leaves half a cache


def _extract_one(job: tuple[str, bytes, bool]) -> FileFacts | None:
    path, data, hashes = job
    return extract(path, data, hashes=hashes)


def _extract_all(jobs: list[tuple[str, bytes, bool]]) -> list[FileFacts | None]:
    workers = min(os.cpu_count() or 1, 8)
    if len(jobs) >= PARALLEL_FROM and workers > 1:
        try:
            with ProcessPoolExecutor(workers) as pool:
                return list(pool.map(_extract_one, jobs, chunksize=max(1, len(jobs) // (workers * 4))))
        except (OSError, RuntimeError):  # no process support here (some sandboxes): parse in this one
            pass
    return [_extract_one(job) for job in jobs]
