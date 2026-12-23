"""Turn the semantic diff and the impact walk into findings, and score the change's risk.

Severity:
  breaking  will fail for someone: a stale import, a call that no longer fits, a removed endpoint
  risky     worth a reviewer's look: an endpoint whose code changed, a wide blast radius, public API changes
  info      context: new dependencies between areas, untested changes, docs to update, config changes
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from . import git, semdiff
from .config import Config
from .graph import RANK, Graph
from .langs.base import is_test
from .model import Change, FileFacts, Finding, Param, Symbol, area, endpoint_id, label, node_id, split_id
from .resolve import Resolver

WIDE = 10  # dependents that make a change "wide"
DOC_GLOBS = ["*.md", "*.mdx", "*.rst", "*.txt", "*.adoc"]
CONFIG_PATH = re.compile(
    r"(^|/)(\.github/workflows/[^/]+|Dockerfile[^/]*|docker-compose[^/]*\.ya?ml|compose\.ya?ml|package\.json|pyproject\.toml"
    r"|requirements[^/]*\.txt|setup\.(py|cfg)|tsconfig[^/]*\.json|jsconfig\.json|[^/]+\.config\.[cm]?[jt]s|Makefile"
    r"|vercel\.json|netlify\.toml|\.env\.example|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?|uv\.lock|poetry\.lock)$"
)


def tick(value: str) -> str:
    """Code from the repo, made safe to show inside backticks."""
    value = " ".join(value.replace("`", "'").split())
    return "`" + (value if len(value) <= 120 else value[:119] + "…") + "`"


@dataclass
class Context:
    root: Path
    head_rev: str | None  # None = the working tree
    head: dict[str, FileFacts]  # every analysed file in head
    base: dict[str, FileFacts]  # changed files as they were at the merge base, by old path
    rh: Resolver  # resolves in head
    rb: Resolver  # resolves at the merge base
    graph: Graph
    changes: list[Change]
    changed: list[tuple[str, str, str]]  # (status, old path, new path)
    config: Config = field(default_factory=Config)
    reached: dict[str, tuple] = field(default_factory=dict)
    base_rev: str | None = None  # the merge base

    def __post_init__(self) -> None:
        self.changed_new = {new for status, _, new in self.changed if status != "D"}
        self.renamed_files = {old: new for status, old, new in self.changed if status == "R"}
        self.gone_files = {old for status, old, _ in self.changed if status in ("D", "R")}
        self._old = {new: old for _, old, new in self.changed}
        self.by_id = {c.id: c for c in self.changes}

    def old_path(self, new: str) -> str:
        return self._old.get(new, new)

    def root_of(self, nid: str) -> str:
        """The changed symbol an impact path starts from."""
        while self.reached.get(nid, ("", 0))[1] > 0:
            nid = self.reached[nid][2]
        return nid

    def path_to(self, nid: str) -> list[str]:
        path = [nid]
        while self.reached.get(path[-1], ("", 0))[1] > 0:
            path.append(self.reached[path[-1]][2])
        return path[::-1]


# breaking: code that still points at something this change removed


def stale_references(ctx: Context) -> tuple[list[Finding], list[str]]:
    """Imports and references to names this change removed or renamed. Also returns the symbols that
    hold them: they are broken now, so what depends on them is impacted too."""
    findings, broken = [], []
    for path, f in sorted(ctx.head.items()):
        bindings = {imp.alias: imp for imp in f.imports if imp.alias and not imp.reexport}
        for imp in f.imports:
            if not imp.module:
                continue
            target = ctx.rh.module(path, imp.module, f.lang)
            if target is None:
                before = ctx.rb.module(ctx.old_path(path), imp.module, f.lang)
                if before is not None and before in ctx.gone_files:
                    moved = ctx.renamed_files.get(before)
                    what = f"moved it to {tick(moved)}" if moved else "deleted it"
                    users = users_of(f, imp)
                    findings.append(Finding("breaking", "missing-module", f"imports {tick(imp.module)}, but this change {what}",
                                            path, imp.line, path=[node_id(before, "<module>"), users[0]]))
                    broken += users
                continue
            if imp.name in ("", "*") or target not in ctx.changed_new or ctx.rh.lookup(target, imp.name):
                continue
            old_id = ctx.rb.lookup(ctx.old_path(target), imp.name)
            if old_id is not None:  # it was there before this change
                users = users_of(f, imp)
                findings.append(
                    Finding("breaking", "stale-import", f"imports {tick(imp.name)} from {tick(imp.module)}, but this change {fate(ctx, old_id)}",
                            path, imp.line, change=old_id, path=[old_id, users[0]])
                )
                broken += users
        for qualname, sym in f.symbols.items():  # utils.old_name() after old_name was removed
            for (receiver, attr), line in sym.attrs.items():
                imp = binding_for(bindings, receiver)
                if imp is None or imp.name != "":
                    continue
                rest = receiver[len(imp.alias) :].lstrip(".")
                if rest and f.lang != "python":
                    continue
                target = ctx.rh.module(path, f"{imp.module}.{rest}" if rest else imp.module, f.lang)
                if target is None or target not in ctx.changed_new or ctx.rh.lookup(target, attr):
                    continue
                old_id = ctx.rb.lookup(ctx.old_path(target), attr)
                if old_id is not None:
                    findings.append(
                        Finding("breaking", "stale-reference", f"uses {tick(receiver + '.' + attr)}, but this change {fate(ctx, old_id)}",
                                path, line, change=old_id, path=[old_id, node_id(path, qualname)])
                    )
                    broken.append(node_id(path, qualname))
    for status, old, new in ctx.changed:  # a function this file removed but still calls itself
        before, after = ctx.base.get(old), ctx.head.get(new) if status != "D" else None
        if before is None or after is None:
            continue
        bound = {imp.alias for imp in after.imports if imp.alias}
        for qualname, sym in after.symbols.items():
            params = {p.name for p in sym.params}
            for call in sym.calls:
                name = call.name
                local = name in params or name in sym.local_types or f"{qualname}.{name}" in after.symbols
                if call.receiver or local or name in after.symbols or name in bound:
                    continue
                if name in before.symbols and "." not in name and name != "<module>":
                    findings.append(
                        Finding("breaking", "stale-reference", f"calls {tick(name)}, but this change {fate(ctx, node_id(old, name))}",
                                new, call.line, change=node_id(old, name), path=[node_id(old, name), node_id(new, qualname)])
                    )
                    broken.append(node_id(new, qualname))
    return dedupe(findings), broken


def fate(ctx: Context, old_id: str) -> str:
    for c in ctx.changes:
        if c.old_id == old_id and c.kind in ("renamed", "moved"):
            return f"renamed it to {tick(label(c.id))}" if c.kind == "renamed" else f"moved it to {tick(c.file)}"
    return "removed it"


def users_of(f: FileFacts, imp) -> list[str]:
    """Symbols in `f` that use an import's binding; the import's own scope when nothing uses it."""
    root = imp.alias.split(".")[0]
    users = [node_id(f.path, q) for q, s in f.symbols.items() if imp.alias and (imp.alias in s.names or root in s.names)]
    return users or [node_id(f.path, imp.scope)]


def binding_for(bindings: dict, receiver: str):
    name = receiver
    while name:
        if name in bindings:
            return bindings[name]
        name = name.rpartition(".")[0]
    return None


# breaking: calls that no longer fit a changed signature


def fits(params: list, call) -> str | None:
    """Why `call` no longer matches `params`; None when it fits, or when we can't tell."""
    if call.splat:
        return None
    positional = [p for p in params if p.kind in ("normal", "positional_only")]
    names = {p.name for p in params if p.kind in ("normal", "keyword_only")}
    if call.positional > len(positional) and not any(p.kind == "var_positional" for p in params):
        return f"passes {call.positional} positional argument{'s' if call.positional != 1 else ''}, but it now takes at most {len(positional)}"
    unknown = [k for k in call.keywords if k not in names]
    if unknown and not any(p.kind == "var_keyword" for p in params):
        return f"passes {tick(unknown[0] + '=')}, which it no longer accepts"
    given = {p.name for p in positional[: call.positional]} | set(call.keywords)
    missing = [p.name for p in params if not p.default and p.kind in ("normal", "positional_only", "keyword_only") and p.name not in given]
    if missing:
        return "doesn't pass the required " + ", ".join(tick(m) for m in missing)
    return None


def call_mismatches(ctx: Context) -> tuple[list[Finding], Counter]:
    """Every call to a symbol whose parameters changed is checked against the new parameters."""
    targets: dict[str, tuple[Change, Symbol, str, bool]] = {}
    for c in ctx.changes:
        if not (c.before and c.after):
            continue
        path, qualname = split_id(c.id)
        f = ctx.head.get(path)
        sym = f.symbols.get(qualname) if f else None
        if sym is None:
            continue
        member = qualname.rsplit(".", 1)
        if len(member) == 2 and member[1] in ("__init__", "constructor"):  # calling the class runs this
            targets[node_id(path, member[0])] = (c, sym, f.lang, f.lang == "python")
        else:
            targets[c.id] = (c, sym, f.lang, f.lang == "python" and sym.kind == "method" and "staticmethod" not in sym.decorators)
    findings, checked = [], Counter()
    for caller, call, target, confidence in ctx.graph.calls:
        if target not in targets or confidence == "possible":
            continue
        change, sym, lang, bound = targets[target]
        if bound and call.receiver[:1].isupper() and "classmethod" not in sym.decorators:
            bound = False  # Cls.method(obj, ...) passes self explicitly
        checked[change.id] += 1
        problem = fits(sym.params[1:] if bound else sym.params, call)
        if problem is None:
            continue
        callee = f"{call.receiver}.{call.name}" if call.receiver and call.receiver != "?" else call.name
        findings.append(
            Finding("risky" if lang == "javascript" else "breaking",  # plain JS lets callers leave arguments out
                    "call-mismatch", f"{tick(callee + '(…)')} {problem}; the signature is now {tick(change.after)}",
                    split_id(caller)[0], call.line, change=change.id, confidence=confidence, path=[change.id, caller])
        )
    return dedupe(findings), checked


# breaking: overrides that no longer fit the method they override


def override_fits(base: list[Param], sub: list[Param], lang: str) -> str | None:
    """Why an override can't take every call its base method takes; None when it can, or we can't tell."""
    rest = ("var_positional", "var_keyword")
    if any(p.kind == "var_positional" or (lang == "python" and p.kind == "var_keyword") for p in sub):
        return None
    if lang == "python":
        names, known = {p.name for p in sub}, {p.name for p in base}
        missing = [p.name for p in base if p.kind not in rest and p.name not in names]
        if missing:
            return "doesn't take " + ", ".join(tick(m) for m in missing)
        extra = [p.name for p in sub if not p.default and p.name not in known]
    else:  # TS/JS pass arguments by position: only extra required ones matter
        extra = [] if any(p.kind == "var_positional" for p in base) else [p.name for p in sub[len(base) :] if not p.default]
    return "requires " + ", ".join(tick(m) for m in extra) + ", which callers of the base method don't pass" if extra else None


def override_mismatches(ctx: Context) -> list[Finding]:
    """Overrides whose parameters no longer fit the method they override, after either side changed."""
    changed = {c.id for c in ctx.changes if (c.before and c.after) or c.kind == "added"}
    out = []
    for edge in ctx.graph.edges.values():
        if edge.reason != "overrides" or not {edge.source, edge.target} & changed:
            continue
        (path, sub), (base_path, base) = split_id(edge.source), split_id(edge.target)
        f, sym, base_sym = ctx.head[path], ctx.head[path].symbols[sub], ctx.head[base_path].symbols[base]
        skip = 1 if f.lang == "python" and "staticmethod" not in sym.decorators else 0  # self / cls may be named differently
        problem = override_fits(base_sym.params[skip:], sym.params[skip:], f.lang)
        if problem:
            message = f"{tick(sub)} overrides {tick(base)}, which takes {tick(semdiff.signature(base_sym, f.lang))}, but it {problem}"
            which = edge.target if edge.target in changed else edge.source
            out.append(Finding("risky" if f.lang == "javascript" else "breaking", "override-mismatch", message, path, sym.line,
                               change=which, path=[edge.target, edge.source]))
    return out


# breaking: models and types that endpoints take or return lost a field or gained a required one


def model_changes(ctx: Context) -> list[Finding]:
    """Field changes on classes and types that route handlers use, directly or nested in another model."""
    endpoints: dict[str, list[str]] = defaultdict(list)  # handler id -> endpoint ids
    for path, f in ctx.head.items():
        for r in f.routes:
            endpoints[node_id(path, r.handler)].append(endpoint_id(r))
    for (source, target), edge in list(ctx.graph.edges.items()):  # app.get('/x', getUser): getUser handles it too
        if source in endpoints and ctx.graph.nodes[source].kind == "handler" and ctx.graph.nodes[target].kind == "function" and edge.confidence == "exact":
            endpoints[target] += endpoints[source]
    out = []
    for c in ctx.changes:
        if c.kind != "signature" or c.symbol_kind not in ("class", "type"):
            continue
        old_path, old_name = split_id(c.old_id or c.id)
        path, name = split_id(c.id)
        before, after = ctx.base.get(old_path), ctx.head.get(path)
        b, a = before and before.symbols.get(old_name), after and after.symbols.get(name)
        fields = semdiff.field_changes(b, a) if b and a else []
        handlers = models_users(ctx, c.id, endpoints)
        if not fields or not handlers:
            continue
        hit = sorted({e for h in handlers for e in endpoints[h]})
        names = ", ".join(tick(label(e)) for e in hit[:6]) + (f" and {len(hit) - 6} more" if len(hit) > 6 else "")
        breaks = [what for what, breaking in fields if breaking]
        what = ", ".join(breaks or [what for what, _ in fields])
        message = f"{tick(name)}: {what}; {names} take{'s' if len(hit) == 1 else ''} or return it"
        out.append(Finding("breaking" if breaks else "info", "model-changed", message, c.file, c.line, change=c.id,
                           path=[c.id, handlers[0], endpoints[handlers[0]][0]]))
    return out


def models_users(ctx: Context, model: str, endpoints: dict[str, list[str]]) -> list[str]:
    """Route handlers that use `model`, or a model or type that holds it (a few levels deep)."""
    seen, frontier, found = {model}, [model], set()
    for _ in range(3):
        nxt = []
        for node in frontier:
            for edge in ctx.graph.dependents.get(node, ()):
                if edge.source in seen or edge.confidence == "possible":
                    continue
                seen.add(edge.source)
                if edge.source in endpoints:
                    found.add(edge.source)
                elif ctx.graph.nodes[edge.source].kind in ("class", "type"):
                    nxt.append(edge.source)
        frontier = nxt
    return sorted(found)


# endpoints


def endpoint_changes(ctx: Context) -> list[Finding]:
    """Routes that existed before this change and no longer exist (removed, or now under another path)."""
    head_routes = {(r.method, r.path) for f in ctx.head.values() for r in f.routes}
    out = []
    for status, old, new in ctx.changed:
        before = ctx.base.get(old)
        if before is None:
            continue
        after = ctx.head.get(new) if status != "D" else None
        known = {(r.method, r.path) for r in before.routes}
        fresh = [r for r in (after.routes if after else []) if (r.method, r.path) not in known]
        for r in before.routes:
            if (r.method, r.path) in head_routes:
                continue
            now = next((x for x in fresh if x.handler == r.handler), None) or next((x for x in fresh if x.method == r.method), None)
            who = "links to it" if r.method == "PAGE" else "clients calling it"
            severity = "risky" if r.method == "PAGE" else "breaking"
            gone = [f"endpoint::{r.method} {r.path}"]
            if now is not None:
                fresh.remove(now)
                message = f"{tick(r.method + ' ' + r.path)} is now {tick(now.method + ' ' + now.path)}; {who} will break"
                out.append(Finding(severity, "endpoint-changed", message, new, now.line, change=node_id(new, now.handler), path=gone))
            else:
                message = f"{tick(r.method + ' ' + r.path)} was removed; {who} will break"
                out.append(Finding(severity, "endpoint-removed", message, new if after else old, r.line, change=node_id(old, r.handler), path=gone))
    return out


def affected_endpoints(ctx: Context) -> list[Finding]:
    """Endpoints whose behaviour may have changed: one finding for those whose own handler changed, and
    one per changed symbol that endpoints reach through other code. API routes are risky; pages are notes."""
    own, through = [], defaultdict(list)
    for nid, (_, hop, _, _, _) in ctx.reached.items():
        if nid.startswith("endpoint::") and hop > 0:
            (own if hop == 1 else through[ctx.root_of(nid)]).append(nid)
    out = []
    for pages in (False, True):
        group = sorted(e for e in own if label(e).startswith("PAGE ") == pages)
        if group:
            noun = "page" if pages else "endpoint"
            out.append(endpoint_finding(ctx, group, f"{len(group)} {noun}{'s' if len(group) > 1 else ''} with a changed handler"))
    for root, endpoints in sorted(through.items()):
        verb = "s run" if len(endpoints) > 1 else " runs"
        out.append(endpoint_finding(ctx, endpoints, f"{len(endpoints)} endpoint{verb} code this change touched in {tick(label(root))}", root))
    return out


def endpoint_finding(ctx: Context, endpoints: list[str], lead: str, root: str = "") -> Finding:
    endpoints = sorted(endpoints, key=lambda e: (label(e).startswith("PAGE "), RANK[ctx.reached[e][0]], e))  # APIs first
    names = ", ".join(tick(label(e)) for e in endpoints[:6]) + (f" and {len(endpoints) - 6} more" if len(endpoints) > 6 else "")
    api = any(not label(e).startswith("PAGE ") for e in endpoints)
    node = ctx.graph.nodes[root or endpoints[0]]
    return Finding("risky" if api else "info", "endpoint-affected", f"{lead}: {names}", node.file, node.line,
                   change=root or ctx.root_of(endpoints[0]), confidence=ctx.reached[endpoints[0]][0], path=ctx.path_to(endpoints[0]))


# risky / info: API surface, blast radius, architecture


def public_api(ctx: Context, path: str, facts: FileFacts | None) -> bool:
    """Could code outside this repo import from this file? Python: package __init__ or modules with __all__.
    JS/TS: files of a package.json that isn't `"private": true`, except framework route files and tests."""
    if is_test(path):
        return False
    if ctx.config.entry_point(path):
        return True
    if path.endswith(".py"):
        return path.endswith("__init__.py") or (facts is not None and "__all__" in facts.symbols)
    if re.search(r"(^|/)(app|pages)/", path):
        return False
    folder = path
    while folder:
        folder = folder.rpartition("/")[0]
        cfg = ctx.rh.json.get(f"{folder}/package.json" if folder else "package.json")
        if cfg is not None:
            return cfg.get("private") is not True
    return False


def api_changes(ctx: Context, checked: Counter, mismatched: set[str], stale: set[str]) -> list[Finding]:
    handlers = {node_id(path, r.handler) for path, f in ctx.head.items() for r in f.routes}  # the framework calls these
    out = []
    for c in ctx.changes:
        if c.id in handlers or is_test(c.file):
            continue
        old_path, _ = split_id(c.old_id or c.id)
        if c.kind in ("removed", "renamed", "moved") and c.exported:
            before = ctx.base.get(old_path)
            old_id = c.old_id or c.id
            if old_id in stale or not public_api(ctx, old_path, before):
                continue
            what = "was removed" if c.kind == "removed" else f"is now {tick(label(c.id))} in {tick(c.file)}"
            message = f"public {tick(label(old_id))} {what}; nothing in this repo still uses the old name, but code outside it may"
            out.append(Finding("risky", "public-api", message, c.file, c.line, change=c.id))
        elif c.before and c.after and c.id not in mismatched:
            public = c.exported and public_api(ctx, c.file, ctx.head.get(c.file))
            calls = checked.get(c.id, 0)
            fit = f"all {calls} call{'s' if calls != 1 else ''} in this repo still fit" if calls else "no calls to it found in this repo"
            tail = "; code outside this repo may call it the old way" if public else ""
            what = f"{tick(c.before)} → {tick(c.after)}" if c.before != c.after else f"the types of {tick(c.after)} changed"
            message = f"{what}: {fit}{tail}"
            out.append(Finding("risky" if public else "info", "signature-changed", message, c.file, c.line, change=c.id))
    return out


def wide_changes(ctx: Context) -> list[Finding]:
    dependents: dict[str, set[str]] = defaultdict(set)
    for nid, (confidence, hop, _, _, _) in ctx.reached.items():
        if hop > 0 and confidence != "possible" and not nid.startswith("endpoint::"):
            dependents[ctx.root_of(nid)].add(nid)
    out = []
    for root, nodes in sorted(dependents.items()):
        change = ctx.by_id.get(root)
        if change is None or change.kind == "added" or len(nodes) < WIDE:
            continue
        areas = {area(ctx.graph.nodes[n].file) for n in nodes}
        message = f"{tick(label(root))} changed and {len(nodes)} symbols in {len(areas)} area{'s' if len(areas) != 1 else ''} depend on it"
        out.append(Finding("risky", "wide-impact", message, change.file, change.line, change=root))
    return out


def new_dependencies(ctx: Context) -> list[Finding]:
    """The first import from one area of the codebase into another: worth an architecture glance."""
    existing: dict[str, set[str]] = defaultdict(set)
    for path, f in ctx.head.items():
        if path not in ctx.changed_new:
            existing[area(path)] |= {area(t) for imp in f.imports if (t := ctx.rh.module(path, imp.module, f.lang))}
    out, seen = [], set()
    for new, imp, source, dest in added_area_imports(ctx):
        if dest in existing[source] or (source, dest) in seen:
            continue
        seen.add((source, dest))
        out.append(Finding("info", "new-dependency", f"{tick(source)} now depends on {tick(dest)}; nothing in {tick(source)} imported it before", new, imp.line))
    return out


def added_area_imports(ctx: Context):
    """(file, import, its area, imported area) for imports into another area that the changed file didn't have before."""
    for status, old, new in ctx.changed:
        after = ctx.head.get(new) if status != "D" else None
        if after is None or after.is_test:  # tests may import anything
            continue
        before = ctx.base.get(old)
        had = {area(t) for imp in (before.imports if before else []) if (t := ctx.rb.module(old, imp.module, before.lang))}
        source = area(new)
        for imp in after.imports:
            target = ctx.rh.module(new, imp.module, after.lang)
            dest = area(target) if target else None
            if dest is not None and dest != source and dest not in had:
                yield new, imp, source, dest


def forbidden_dependencies(ctx: Context) -> list[Finding]:
    """New imports that cross a `forbid = ["from -> to"]` rule from the config. Older ones are left alone."""
    out = []
    for new, imp, source, dest in added_area_imports(ctx):
        rule = next((f"{s} -> {d}" for s, d in ctx.config.forbid if fnmatchcase(source, s) and fnmatchcase(dest, d)), None)
        if rule:
            message = f"imports {tick(imp.module)}, so {tick(source)} now depends on {tick(dest)}; the config forbids {tick(rule)}"
            out.append(Finding("breaking", "forbidden-dependency", message, new, imp.line))
    return out


def import_graph(resolver: Resolver, facts: dict[str, FileFacts], rename: dict[str, str]) -> dict[str, set[str]]:
    """File -> files it imports at load time. Imports inside functions are left out: they are how cycles get broken."""
    graph = {}
    for path, f in facts.items():
        if not f.is_test:
            targets = {t for imp in f.imports if imp.scope == "<module>" and (t := resolver.module(path, imp.module, f.lang))}
            graph[rename.get(path, path)] = {rename.get(t, t) for t in targets} - {rename.get(path, path)}
    return graph


def route(graph: dict[str, set[str]], start: str, goal: str) -> list[str] | None:
    """The shortest import path from start to goal (breadth first), or None."""
    came = {start: ""}
    frontier = [start]
    while frontier:
        nxt = []
        for node in frontier:
            if node == goal:
                path = [node]
                while came[path[-1]]:
                    path.append(came[path[-1]])
                return path[::-1]
            for t in sorted(graph.get(node, ())):
                if t not in came:
                    came[t] = node
                    nxt.append(t)
        frontier = nxt
    return None


def new_cycles(ctx: Context) -> list[Finding]:
    """Import cycles between files that this change closes; cycles that were already there are not reported."""
    after = import_graph(ctx.rh, ctx.head, {})
    unchanged = {p: f for p, f in ctx.head.items() if p not in ctx.changed_new}
    before = import_graph(ctx.rb, unchanged | ctx.base, ctx.renamed_files)
    out, seen = [], set()
    for status, _, new in ctx.changed:
        f = ctx.head.get(new) if status != "D" else None
        if f is None or new not in after:
            continue
        for imp in f.imports:
            target = ctx.rh.module(new, imp.module, f.lang) if imp.scope == "<module>" else None
            if target is None or target == new or target in before.get(new, ()):
                continue
            back = route(after, target, new)
            if back is None or frozenset(back) in seen:
                continue
            if route(before, target, new) and route(before, new, target):  # the two were already in one cycle
                continue
            seen.add(frozenset(back))
            cycle = " → ".join([new, *back])
            out.append(Finding("risky", "new-cycle", f"this import closes a cycle: {tick(cycle)}", new, imp.line))
    return out


def untested(ctx: Context, depth: int) -> tuple[list[Finding], list[str], int]:
    """Changed code that no test reaches, following what tests use (exact and likely links only)."""
    uses: dict[str, list[str]] = defaultdict(list)
    for edge in ctx.graph.edges.values():
        if edge.confidence != "possible":
            uses[edge.source].append(edge.target)
    frontier = [n for n, node in ctx.graph.nodes.items() if node.test]
    tested = set(frontier)
    for _ in range(depth + 1):
        frontier = [t for n in frontier for t in uses.get(n, ()) if t not in tested]
        tested.update(frontier)
    code = [
        c for c in ctx.changes
        if c.kind in ("added", "body", "signature", "renamed", "moved") and c.symbol_kind in ("function", "method", "handler", "class")
        and not is_test(c.file)
    ]
    missing = [c for c in code if c.id not in tested]
    if not missing:
        return [], [], len(code)
    names = ", ".join(tick(label(c.id)) for c in missing[:8]) + (f" and {len(missing) - 8} more" if len(missing) > 8 else "")
    message = f"no test reaches {len(missing)} of {len(code)} changed symbols: {names}"
    finding = Finding("info", "untested", message, missing[0].file, missing[0].line, change=missing[0].id)
    return [finding], [c.id for c in missing], len(code)


def stale_docs(ctx: Context) -> list[Finding]:
    """Docs that mention a public name this change removed, renamed or re-shaped."""
    names: dict[str, tuple[Change, str]] = {}
    for c in ctx.changes:
        verb = {"removed": "removed", "renamed": "renamed", "moved": "moved"}.get(c.kind) or ("changed" if c.before and c.after else "")
        word = label(c.old_id or c.id).rsplit(".", 1)[-1]
        if verb and c.exported and len(word) >= 4 and word.isidentifier():
            names.setdefault(word, (c, verb))
    out = []
    for path, line, text in git.grep_words(ctx.root, ctx.head_rev, sorted(names), DOC_GLOBS):
        if path in ctx.changed_new:
            continue
        word = next((w for w in names if re.search(rf"\b{re.escape(w)}\b", text)), None)
        if word is not None:
            change, verb = names[word]
            out.append(Finding("info", "stale-doc", f"mentions {tick(word)}, which this change {verb}", path, line, change=change.id))
        if len(out) >= 20:
            break
    return out


def config_changes(ctx: Context) -> list[Finding]:
    files = [new for _, _, new in ctx.changed if CONFIG_PATH.search(new)]
    if not files:
        return []
    listed = ", ".join(tick(f) for f in files[:8]) + (f" and {len(files) - 8} more" if len(files) > 8 else "")
    return [Finding("info", "config-changed", f"build or CI configuration changed: {listed}", files[0], 1)]


def dedupe(findings: list[Finding]) -> list[Finding]:
    seen, out = set(), []
    for f in findings:
        key = (f.rule, f.file, f.line, f.message)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


# risk


def risk(ctx: Context, findings: list[Finding], untested_count: int, code_count: int, lines: int) -> dict:
    """A 0-100 score from weighted factors. Any breaking finding makes it at least "high"."""
    breaking = [f for f in findings if f.severity == "breaking"]
    endpoint_breaks = sum(f.rule.startswith("endpoint") for f in breaking)
    endpoints_hit = sum(1 for n, v in ctx.reached.items() if n.startswith("endpoint::") and v[1] > 0 and not label(n).startswith("PAGE "))
    files_hit = len({ctx.graph.nodes[n].file for n, v in ctx.reached.items() if v[1] > 0 and not n.startswith("endpoint::")} - ctx.changed_new)
    docs = sum(f.rule == "stale-doc" for f in findings)
    config = any(f.rule == "config-changed" for f in findings)
    factors = [
        ("breaking", 0.30, min(1.0, len(breaking) / 2), f"{len(breaking)} breaking finding{'s' if len(breaking) != 1 else ''}"),
        ("untested", 0.20, untested_count / code_count if code_count else 0.0, f"{untested_count} of {code_count} changed symbols reached by no test"),
        ("endpoints", 0.15, min(1.0, (2 * endpoint_breaks + endpoints_hit) / 4), f"{endpoint_breaks} endpoints broken, {endpoints_hit} affected"),
        ("breadth", 0.10, min(1.0, files_hit / 25), f"{files_hit} unchanged files depend on the change"),
        ("size", 0.10, min(1.0, lines / 800), f"{lines} lines changed"),
        ("config", 0.10, 1.0 if config else 0.0, "build or CI config changed" if config else "no config changes"),
        ("docs", 0.05, min(1.0, docs / 3), f"{docs} doc mention{'s' if docs != 1 else ''} of changed names"),
    ]
    score = round(100 * sum(weight * value for _, weight, value, _ in factors))
    if breaking:
        score = max(score, 51)  # a definite break is at least high risk, however small the diff
    level = "low" if score <= 25 else "medium" if score <= 50 else "high" if score <= 75 else "critical"
    return {
        "score": score,
        "level": level,
        "factors": [
            {"name": name, "weight": weight, "value": round(value, 2), "points": round(100 * weight * value, 1), "detail": detail}
            for name, weight, value, detail in factors
        ],
    }
