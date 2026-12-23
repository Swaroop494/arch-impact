"""What every language extractor shares: scopes, symbols, uses and code hashes."""

from __future__ import annotations

import hashlib
import re

from ..model import FileFacts, Import, Symbol

TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec|e2e)/"  # test folders
    r"|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$"  # pytest naming
    r"|\.(test|spec)\.[cm]?[jt]sx?$"  # jest / vitest naming
    r"|_test\.go$|Tests?\.java$"  # go test / JUnit naming
)


def is_test(path: str) -> bool:
    return bool(TEST_PATH.search(path))


def line(node) -> int:
    return node.start_point[0] + 1


def text(node) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


class Extractor:
    """Walks one syntax tree once and fills a FileFacts. Subclasses implement `visit`."""

    IMPORTS: tuple[str, ...] = ()  # node types left out of hashes: import edits are not code edits

    def __init__(self, path: str, lang: str, source: bytes, tree, hashes: bool):
        self.path, self.source, self.tree, self.hashes = path, source, tree, hashes
        root = tree.root_node
        self.facts = FileFacts(path=path, lang=lang, symbols={}, is_test=is_test(path), error=root.has_error)
        self.spans: dict[str, tuple] = {}  # qualname -> (definition node, body node, outermost node)
        self.module = self.add(None, "<module>", "module", root)

    def run(self) -> FileFacts:
        self.visit(self.tree.root_node, self.module)
        self.finish()
        if self.hashes:
            self.hash_symbols()
        return self.facts

    def visit(self, node, scope: Symbol) -> None:
        raise NotImplementedError

    def visit_children(self, node, scope: Symbol) -> None:
        for child in node.named_children:
            self.visit(child, scope)

    def finish(self) -> None:
        """Work that needs the whole file: public names, routes that come from the file path."""

    def add(self, scope, name, kind, node, body=None, outer=None, **fields) -> Symbol:
        qualname = name if scope is None or scope.kind == "module" else f"{scope.qualname}.{name}"
        while qualname in self.facts.symbols:  # defined twice: overloads, if/else definitions
            qualname += "'"
        sym = Symbol(qualname=qualname, kind=kind, line=line(node), end_line=node.end_point[0] + 1, **fields)
        self.facts.symbols[qualname] = sym
        self.spans[qualname] = (node, body or node, outer or node)
        return sym

    def use(self, scope: Symbol, name: str, node) -> None:
        scope.names.setdefault(name, line(node))

    def use_attr(self, scope: Symbol, receiver: str, attr: str, node) -> None:
        scope.attrs.setdefault((receiver, attr), line(node))

    def add_import(self, module: str, name: str, alias: str, node, scope: Symbol, reexport: bool = False) -> None:
        self.facts.imports.append(Import(module, name, alias, line(node), reexport, scope.qualname))

    def enclosing_class(self, scope: Symbol) -> Symbol | None:
        parts = scope.qualname.split(".")
        for i in range(len(parts), 0, -1):
            sym = self.facts.symbols.get(".".join(parts[:i]))
            if sym is not None and sym.kind == "class":
                return sym
        return None

    # Hashes let the diff tell real edits from reformatting, and find code that was renamed or moved.

    def hash_symbols(self) -> None:
        nested = {(o.start_byte, o.end_byte) for q, (_, _, o) in self.spans.items() if q != "<module>"}
        for qualname, (node, body, _) in self.spans.items():
            sym = self.facts.symbols[qualname]
            tokens: list[str] = []
            self._tokens(body, nested, tokens, top=True)
            sym.tokens = tokens
            sym.body_hash = _sha1("\x00".join(tokens).encode())
            sym.text_hash = _sha1(self._own_text(node, nested))

    def _tokens(self, node, nested, out: list[str], top: bool = False) -> None:
        if not top and ((node.start_byte, node.end_byte) in nested or node.type in self.IMPORTS):
            return  # a nested symbol hashes its own code
        if node.child_count == 0:
            if "comment" not in node.type:
                out.append(text(node))
            return
        for child in node.children:
            self._tokens(child, nested, out)

    def _own_text(self, node, nested) -> bytes:
        start, end = node.start_byte, node.end_byte
        inner = sorted(s for s in nested if start <= s[0] and s[1] <= end and s != (start, end))
        parts, pos = [], start
        for s, e in inner:
            if s >= pos:
                parts.append(self.source[pos:s])
                pos = e
        parts.append(self.source[pos:end])
        return b"".join(parts)


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]
