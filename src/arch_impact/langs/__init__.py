"""Pick a Tree-sitter grammar for each file and run the matching extractor.

To add a language: a grammar wheel, an Extractor subclass, an entry in EXTENSIONS and GRAMMARS,
and import resolution for it in resolve.py.
"""

from __future__ import annotations

import sys
from functools import cache
from pathlib import PurePosixPath

import tree_sitter_javascript
import tree_sitter_python
import tree_sitter_typescript
from tree_sitter import Language, Parser

from ..model import FileFacts

EXTENSIONS = {
    ".py": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}
GRAMMARS = {
    "python": tree_sitter_python.language,
    "typescript": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
    "javascript": tree_sitter_javascript.language,
}
FAMILY = {"python": "Python", "typescript": "TypeScript", "tsx": "TypeScript", "javascript": "JavaScript"}
SKIP_FOLDERS = {"node_modules", "dist", "build", ".next", "out", "coverage", "vendor", "__pycache__", ".venv", "venv", "site-packages"}
MAX_BYTES = 1_000_000  # bigger files are almost always generated or bundled

sys.setrecursionlimit(max(sys.getrecursionlimit(), 10_000))  # the extractors recurse once per syntax-tree level


def language_of(path: str) -> str | None:
    p = PurePosixPath(path)
    generated = ".gen." in p.name or ".generated." in p.name or p.name.endswith(("_pb2.py", ".d.ts", ".min.js"))
    if generated or SKIP_FOLDERS.intersection(p.parts[:-1]):
        return None
    return EXTENSIONS.get(p.suffix)


@cache
def parser(lang: str) -> Parser:
    return Parser(Language(GRAMMARS[lang]()))


def extract(path: str, source: bytes, hashes: bool = False) -> FileFacts | None:
    """Facts for one file, or None when it isn't code we read (or is too big or too deep to walk)."""
    lang = language_of(path)
    if lang is None or len(source) > MAX_BYTES:
        return None
    tree = parser(lang).parse(source)
    if lang == "python":
        from .python import PythonExtractor as Extractor
    else:
        from .typescript import TypeScriptExtractor as Extractor
    try:
        return Extractor(path, lang, source, tree, hashes).run()
    except RecursionError:
        return None
