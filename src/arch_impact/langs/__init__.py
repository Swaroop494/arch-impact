"""Pick a Tree-sitter grammar for each file and run the matching extractor.

To add a language: a grammar wheel, an Extractor subclass, an entry in EXTENSIONS and GRAMMARS,
and import resolution for it in resolve.py. With the optional tree-sitter-language-pack installed,
the languages in LONG_TAIL get symbols from a generic extractor.
"""

from __future__ import annotations

import re
import sys
from functools import cache
from pathlib import PurePosixPath

import tree_sitter_go
import tree_sitter_java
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
    ".go": "go",
    ".java": "java",
    ".vue": "vue",
    ".svelte": "svelte",
}
GRAMMARS = {
    "python": tree_sitter_python.language,
    "typescript": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
    "javascript": tree_sitter_javascript.language,
    "go": tree_sitter_go.language,
    "java": tree_sitter_java.language,
}
FAMILY = {"python": "Python", "typescript": "TypeScript", "tsx": "TypeScript", "javascript": "JavaScript", "go": "Go", "java": "Java"}
LONG_TAIL = {  # extension -> tree-sitter-language-pack name
    ".rs": "rust", ".rb": "ruby", ".php": "php", ".kt": "kotlin", ".kts": "kotlin", ".swift": "swift", ".scala": "scala",
    ".cs": "csharp", ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".hpp": "cpp", ".dart": "dart", ".lua": "lua",
    ".ex": "elixir", ".exs": "elixir",
}
SKIP_FOLDERS = {"node_modules", "dist", "build", ".next", "out", "coverage", "vendor", "__pycache__", ".venv", "venv", "site-packages"}
MAX_BYTES = 1_000_000  # bigger files are almost always generated or bundled
SCRIPT_BLOCK = re.compile(rb"(<script\b[^>]*>)(.*?)</script\s*>", re.S | re.I)

sys.setrecursionlimit(max(sys.getrecursionlimit(), 10_000))  # the extractors recurse once per syntax-tree level


@cache
def language_pack():
    try:
        import tree_sitter_language_pack
    except ImportError:
        return None
    return tree_sitter_language_pack


def language_of(path: str) -> str | None:
    p = PurePosixPath(path)
    generated = ".gen." in p.name or ".generated." in p.name or p.name.endswith(("_pb2.py", ".d.ts", ".min.js", ".pb.go"))
    if generated or SKIP_FOLDERS.intersection(p.parts[:-1]):
        return None
    return EXTENSIONS.get(p.suffix) or (LONG_TAIL.get(p.suffix) if language_pack() else None)


@cache
def parser(lang: str) -> Parser:
    if lang in GRAMMARS:
        return Parser(Language(GRAMMARS[lang]()))
    return Parser(language_pack().get_language(lang))


def script_block(source: bytes) -> tuple[bytes, str]:
    """A .vue / .svelte file with everything outside its <script> blocks blanked, so lines and offsets stay."""
    out, lang, pos = bytearray(), "javascript", 0
    for m in SCRIPT_BLOCK.finditer(source):
        out += re.sub(rb"[^\n]", b" ", source[pos : m.start(2)])
        out += m.group(2)
        pos = m.end(2)
        found = re.search(rb"""\blang\s*=\s*["']?(tsx|ts|typescript)""", m.group(1))
        if found:
            lang = "tsx" if found.group(1) == b"tsx" else "typescript"
    out += re.sub(rb"[^\n]", b" ", source[pos:])
    return bytes(out), lang


def extract(path: str, source: bytes, hashes: bool = False) -> FileFacts | None:
    """Facts for one file, or None when it isn't code we read (or is too big or too deep to walk)."""
    lang = language_of(path)
    if lang is None or len(source) > MAX_BYTES:
        return None
    component = lang in ("vue", "svelte")
    if component:
        source, lang = script_block(source)
    try:
        tree = parser(lang).parse(source)
    except Exception:  # a language-pack grammar that failed to load
        return None
    if lang == "python":
        from .python import PythonExtractor as Extractor
    elif lang == "go":
        from .go import GoExtractor as Extractor
    elif lang == "java":
        from .java import JavaExtractor as Extractor
    elif lang in FAMILY:
        from .typescript import TypeScriptExtractor as Extractor
    else:
        from .generic import GenericExtractor as Extractor
    try:
        facts = Extractor(path, lang, source, tree, hashes).run()
    except RecursionError:
        return None
    if component:  # the template's uses are invisible: count every import as used by the component
        for imp in facts.imports:
            if imp.alias:
                facts.symbols["<module>"].names.setdefault(imp.alias, imp.line)
    return facts
