"""Compare each changed file's symbols before and after: added, removed, renamed, moved, or changed
in signature, in body, or in formatting only."""

from __future__ import annotations

from collections import Counter, defaultdict

from .model import Change, FileFacts, Symbol, node_id

MIN_TOKENS = 8  # tiny bodies (`pass`, `return x`) are too common to match renames on
SIMILAR = 0.8  # share of tokens two bodies must have in common to count as the same code, edited


def shape(sym: Symbol, lang: str, types: bool = True) -> str:
    """The parameter list and return type: `(a: int, b=…, *args) -> int`; without types if asked."""
    if sym.kind in ("class", "variable", "type", "module"):
        return f" {sym.bases}".rstrip() if sym.bases else ""
    rest = "*" if lang == "python" else "..."
    parts, keyword_only = [], False
    for i, p in enumerate(sym.params):
        if p.kind == "keyword_only" and not keyword_only:
            keyword_only = True
            if not any(q.kind == "var_positional" for q in sym.params[:i]):
                parts.append("*")
        prefix = {"var_positional": rest, "var_keyword": "**"}.get(p.kind, "")
        typed = f": {' '.join(p.annotation.split())}" if p.annotation and types else ""
        parts.append(prefix + p.name + typed + ("=…" if p.default and not prefix else ""))
        if p.kind == "positional_only" and (i + 1 == len(sym.params) or sym.params[i + 1].kind != "positional_only"):
            parts.append("/")
    return f"({', '.join(parts)})" + (f" -> {' '.join(sym.returns.split())}" if sym.returns and types else "")


def signature(sym: Symbol, lang: str) -> str:
    """`name(a, b=…, *args)`: what a caller has to pass. Types are compared but left out here: they get long."""
    return sym.qualname.rsplit(".", 1)[-1] + shape(sym, lang, types=False)


def diff(pairs: list[tuple[str, str, str, FileFacts | None, FileFacts | None]]) -> list[Change]:
    """`pairs`: (status, old path, new path, facts before, facts after) for each changed code file."""
    changes: list[Change] = []
    removed: list[tuple[str, Symbol, str]] = []
    added: list[tuple[str, Symbol, str]] = []
    for _status, old, new, before, after in pairs:
        b = before.symbols if before else {}
        a = after.symbols if after else {}
        lang = (after or before).lang
        for q in sorted(b.keys() & a.keys()):
            change = compare(old, b[q], new, a[q], lang)
            if change is not None:
                changes.append(change)
        removed += [(old, b[q], lang) for q in sorted(b.keys() - a.keys()) if q != "<module>"]
        added += [(new, a[q], lang) for q in sorted(a.keys() - b.keys()) if q != "<module>"]
    matched = match(removed, added)
    renamed_classes = {(o, b.qualname): (n, a.qualname) for (o, b, _), (n, a, _) in matched if b.kind == "class"}
    for (old, b, lang), (new, a, _) in matched:
        parent = (old, b.qualname.rsplit(".", 1)[0])
        same_member = b.qualname.rsplit(".", 1)[-1] == a.qualname.rsplit(".", 1)[-1]
        if b.kind == "method" and same_member and renamed_classes.get(parent) == (new, a.qualname.rsplit(".", 1)[0]):
            change = compare(old, b, new, a, lang, moved_with_class=True)  # follows its class: not news itself
            if change is not None:
                changes.append(change)
            continue
        changes.append(relocated(old, b, new, a, lang))
    gone = {id(b) for (_, b, _), _ in matched}
    came = {id(a) for _, (_, a, _) in matched}
    for old, sym, lang in removed:
        if id(sym) not in gone:
            changes.append(Change("removed", node_id(old, sym.qualname), sym.kind, old, sym.line, sym.exported, note=signature(sym, lang)))
    for new, sym, lang in added:
        if id(sym) not in came:
            changes.append(Change("added", node_id(new, sym.qualname), sym.kind, new, sym.line, sym.exported, note=signature(sym, lang)))
    return sorted(changes, key=lambda c: (c.file, c.line, c.id))


def compare(old: str, b: Symbol, new: str, a: Symbol, lang: str, moved_with_class: bool = False) -> Change | None:
    """The change to one symbol that kept its name (and file, unless the file was renamed)."""
    shape_changed = shape(b, lang) != shape(a, lang)
    notes = []
    if shape_changed and signature(b, lang) == signature(a, lang):
        notes.append("parameter or return types changed")
    if b.exported != a.exported:
        notes.append("now exported" if a.exported else "no longer exported")
    if b.decorators != a.decorators:
        notes.append("decorators changed")
    notes += [what for what, _ in field_changes(b, a)]
    if b.text_hash == a.text_hash and not shape_changed and not notes:
        return None
    body = b.body_hash != a.body_hash
    kind = "signature" if shape_changed or notes else "body" if body else "formatting"
    calls_before, calls_after = call_names(b), call_names(a)
    return Change(
        kind,
        node_id(new, a.qualname),
        a.kind,
        new,
        a.line,
        a.exported,
        old_id=node_id(old, b.qualname) if (old != new or moved_with_class) else "",
        before=signature(b, lang) if shape_changed else "",
        after=signature(a, lang) if shape_changed else "",
        note=", ".join(notes),
        body_changed=body,
        calls_added=sorted(calls_after - calls_before),
        calls_removed=sorted(calls_before - calls_after),
    )


def field_changes(b: Symbol, a: Symbol) -> list[tuple[str, bool]]:
    """How a model's or type's fields changed: (what, whether clients sending or reading it can break)."""
    old, new = {p.name: p for p in b.fields}, {p.name: p for p in a.fields}
    gone, came = [n for n in old if n not in new], [n for n in new if n not in old]
    out = []
    if len(gone) == len(came) == 1 and old[gone[0]].annotation == new[came[0]].annotation:
        out.append((f"field `{gone[0]}` renamed to `{came[0]}`", True))
        gone = came = []
    out += [(f"field `{n}` removed", True) for n in gone]
    out += [(f"field `{n}` added" + ("" if new[n].default else ", required"), not new[n].default) for n in came]
    out += [(f"field `{n}` now required", True) for n in old if n in new and old[n].default and not new[n].default]
    return out


def relocated(old: str, b: Symbol, new: str, a: Symbol, lang: str) -> Change:
    shape_changed = shape(b, lang) != shape(a, lang)
    calls_before, calls_after = call_names(b), call_names(a)
    return Change(
        "renamed" if old == new else "moved",
        node_id(new, a.qualname),
        a.kind,
        new,
        a.line,
        a.exported,
        old_id=node_id(old, b.qualname),
        before=signature(b, lang) if shape_changed else "",
        after=signature(a, lang) if shape_changed else "",
        note="" if b.exported == a.exported else ("now exported" if a.exported else "no longer exported"),
        body_changed=b.body_hash != a.body_hash,
        calls_added=sorted(calls_after - calls_before),
        calls_removed=sorted(calls_before - calls_after),
    )


def match(removed: list, added: list) -> list:
    """Pair removed symbols with added ones holding the same code (renamed or moved), then with ones
    holding nearly the same code (renamed and edited)."""
    pairs, taken, left = [], set(), []
    by_body = defaultdict(list)
    for item in added:
        if len(item[1].tokens) >= MIN_TOKENS:
            by_body[(item[1].kind, item[1].body_hash)].append(item)
    for item in removed:
        old, sym, _ = item
        candidates = [c for c in by_body.get((sym.kind, sym.body_hash), []) if id(c[1]) not in taken]
        if len(sym.tokens) >= MIN_TOKENS and candidates:
            best = min(candidates, key=lambda c: (c[0] != old, short(c[1]) != short(sym)))
            taken.add(id(best[1]))
            pairs.append((item, best))
        else:
            left.append(item)
    for item in left:
        old, sym, _ = item
        if len(sym.tokens) < MIN_TOKENS:
            continue
        scored = [
            (similarity(sym.tokens, c[1].tokens), c[0] == old, c)
            for c in added
            if id(c[1]) not in taken and c[1].kind == sym.kind and len(c[1].tokens) >= MIN_TOKENS
        ]
        if scored:
            score, _, best = max(scored, key=lambda s: (s[0], s[1]))
            if score >= SIMILAR:
                taken.add(id(best[1]))
                pairs.append((item, best))
    return pairs


def similarity(a: list[str], b: list[str]) -> float:
    ca, cb = Counter(a), Counter(b)
    union = sum((ca | cb).values())
    return sum((ca & cb).values()) / union if union else 0.0


def short(sym: Symbol) -> str:
    return sym.qualname.rsplit(".", 1)[-1]


def call_names(sym: Symbol) -> set[str]:
    return {f"{c.receiver}.{c.name}" if c.receiver and c.receiver != "?" else c.name for c in sym.calls}
