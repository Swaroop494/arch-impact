"""Precise links from a SCIP index (https://github.com/sourcegraph/scip), when the repo has one.

Only what we need is decoded, with a small protobuf wire-format reader that skips everything else:
Index.documents = 2; Document.relative_path = 1, occurrences = 2; Occurrence.range = 1, symbol = 2, symbol_roles = 3.
"""

from __future__ import annotations

from pathlib import Path

from .model import FileFacts, node_id, split_id

DEFINITION = 0x1


class ScipError(ValueError):
    pass


def _varint(buf, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if i >= len(buf) or shift > 63:
            raise ScipError("corrupt index: bad varint")
        byte = buf[i]
        i += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, i
        shift += 7


def fields(buf):
    """(field number, value) for each field of a message: an int for varint and fixed fields, bytes otherwise."""
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        wire = key & 7
        if wire == 0:
            value, i = _varint(buf, i)
        elif wire == 2:
            size, i = _varint(buf, i)
            value, i = buf[i : i + size], i + size
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            value, i = int.from_bytes(buf[i : i + size], "little"), i + size
        else:
            raise ScipError(f"corrupt index: wire type {wire}")
        if i > len(buf):
            raise ScipError("corrupt index: truncated")
        yield key >> 3, value


def _varints(buf) -> list[int]:
    out, i = [], 0
    while i < len(buf):
        value, i = _varint(buf, i)
        out.append(value)
    return out


def read(path: str | Path) -> dict[str, list[tuple[int, str, int]]]:
    """relative path -> its occurrences as (0-based start line, symbol, roles)."""
    docs: dict[str, list[tuple[int, str, int]]] = {}
    try:
        for num, doc in fields(memoryview(Path(path).read_bytes())):
            if num != 2 or isinstance(doc, int):
                continue
            rel, occurrences = "", []
            for dnum, value in fields(doc):
                if dnum == 1 and not isinstance(value, int):
                    rel = bytes(value).decode("utf-8")
                elif dnum == 2 and not isinstance(value, int):
                    span, symbol, roles = [], "", 0
                    for onum, item in fields(value):
                        if onum == 1:  # packed, or one varint per element
                            span += [item] if isinstance(item, int) else _varints(item)
                        elif onum == 2 and not isinstance(item, int):
                            symbol = bytes(item).decode("utf-8")
                        elif onum == 3 and isinstance(item, int):
                            roles = item
                    if span and symbol:
                        occurrences.append((span[0], symbol, roles))
            if rel:
                docs.setdefault(rel.replace("\\", "/").removeprefix("./"), []).extend(occurrences)
    except UnicodeDecodeError as error:
        raise ScipError(f"corrupt index: {error}") from error
    return docs


def apply(graph, facts: dict[str, FileFacts], docs: dict[str, list[tuple[int, str, int]]]) -> tuple[int, int, int]:
    """Makes every link the index proves exact, and drops name-only guesses it doesn't back between files it covers.
    Returns (files used, links made exact, guesses dropped)."""
    docs = {p: occ for p, occ in docs.items() if p in facts}  # a stale index: files no longer in the tree are ignored
    owners = {p: _owners(facts[p]) for p in docs}

    def key(path: str, symbol: str):
        return (path, symbol) if symbol.startswith("local ") else symbol  # local symbols are unique per document only

    defined = {}
    for path, occurrences in docs.items():
        for line, symbol, roles in occurrences:
            if roles & DEFINITION and line + 1 in owners[path]:
                defined.setdefault(key(path, symbol), node_id(path, owners[path][line + 1]))
    proven: dict[tuple[str, str], int] = {}
    for path, occurrences in docs.items():
        for line, symbol, roles in occurrences:
            target = None if roles & DEFINITION else defined.get(key(path, symbol))
            source = node_id(path, owners[path].get(line + 1, "<module>"))
            if target and source != target:
                proven.setdefault((source, target), line + 1)

    made = 0
    for (source, target), line in proven.items():
        old = graph.edges.get((source, target))
        if old is None or old.confidence != "exact":
            name = split_id(target)[1].rsplit(".", 1)[-1]
            calls = any(c.name == name for c in facts[split_id(source)[0]].symbols[split_id(source)[1]].calls)
            graph.link(source, target, "exact", old.reason if old else "calls" if calls else "uses", old.line if old else line)
            made += 1
    dropped = {
        pair for pair, edge in graph.edges.items()
        if edge.confidence == "possible" and edge.reason == "calls" and pair not in proven
        and split_id(edge.source)[0] in docs and split_id(edge.target)[0] in docs
    }
    for pair in dropped:
        del graph.edges[pair]
    graph.calls = [
        (s, call, t, "exact" if (s, t) in proven else confidence)
        for s, call, t, confidence in graph.calls if not (confidence == "possible" and (s, t) in dropped)
    ]
    return len(docs), made, len(dropped)


def _owners(f: FileFacts) -> dict[int, str]:
    """line -> the innermost symbol around it (the module itself excluded)."""
    lines: dict[int, str] = {}
    for qualname, sym in sorted(f.symbols.items(), key=lambda kv: (kv[1].line, -kv[1].end_line)):
        if qualname != "<module>":
            for n in range(sym.line, sym.end_line + 1):
                lines[n] = qualname
    return lines
