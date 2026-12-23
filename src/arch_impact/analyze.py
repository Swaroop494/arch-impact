"""Run the whole pipeline for one change set: git -> facts -> graph -> semantic diff -> impact -> findings."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

from . import git, model, owners, rules, scip, semdiff, specs
from .cache import FactCache
from .config import Config, load
from .graph import RANK, Graph, build
from .langs import FAMILY, language_of
from .langs.base import is_test
from .model import SCHEMA_VERSION, FileFacts, Hit, Report, area, label, split_id
from .resolve import Resolver, is_config, prefixed

UNSUPPORTED_CODE = {
    ".kt", ".kts", ".rb", ".php", ".cs", ".rs", ".swift", ".scala", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".dart", ".ex", ".exs", ".lua", ".sh", ".sql",
}
SEVERITY_ORDER = {"breaking": 0, "risky": 1, "info": 2}


def parse(root: Path, rev: str | None, paths: list[str], hashed: set[str], cache: FactCache) -> dict[str, FileFacts]:
    return cache.parse(git.read_files(root, rev, [p for p in paths if language_of(p)]), hashed)


def setup(root: Path, config: Config | None) -> Config:
    config = config or load(root)
    model.AREAS[:] = [(name, glob) for name, globs in config.areas.items() for glob in globs]
    return config


def analyze(
    repo: str = ".", base: str | None = None, head: str | None = None, depth: int | None = None, include_possible: bool = False,
    config: Config | None = None, cache_dir: str | None = None, scip_path: str | None = None,
) -> Report:
    root = git.toplevel(repo)
    config = setup(root, config)
    depth = depth or config.depth or 4
    base_ref = base or git.default_base(root)
    merge_base = git.merge_base(root, base_ref, head)
    changed = [c for c in git.changed_files(root, merge_base, head) if config.wanted(c[2]) or config.wanted(c[1])]
    head_files = [p for p in git.list_files(root, head) if config.wanted(p)]
    base_files = [p for p in git.list_files(root, merge_base) if config.wanted(p)]
    changed_new = {new for status, _, new in changed if status != "D"}

    cache = FactCache(cache_dir)
    head_facts = parse(root, head, head_files, changed_new, cache)
    old_code = [old for status, old, _ in changed if status != "A"]
    base_facts = parse(root, merge_base, old_code, set(old_code), cache)
    cache.save()

    rh = Resolver(set(head_files), head_facts, git.read_files(root, head, [p for p in head_files if is_config(p)]))
    unchanged = {p: f for p, f in head_facts.items() if p not in changed_new}
    rb = Resolver(set(base_files), unchanged | base_facts, git.read_files(root, merge_base, [p for p in base_files if is_config(p)]))
    head_facts = prefixed(head_facts, rh)
    base_facts = {p: f for p, f in prefixed(unchanged | base_facts, rb).items() if p in base_facts}
    scip_docs, scip_note = load_scip(root, scip_path or config.scip)
    graph = build(head_facts, rh, scip_docs)

    pairs = [
        (status, old, new, base_facts.get(old) if status != "A" else None, head_facts.get(new) if status != "D" else None)
        for status, old, new in changed
    ]
    changes = semdiff.diff([p for p in pairs if p[3] is not None or p[4] is not None])
    ctx = rules.Context(root, head, head_facts, base_facts, rh, rb, graph, changes, changed, config, base_rev=merge_base)

    findings, broken = rules.stale_references(ctx)
    # edits to tests can't break production code: they stay in the diff but don't start the walk
    seeds = [c.id for c in changes if c.kind not in ("removed", "formatting") and not is_test(c.file)] + broken
    huge = len(seeds) > config.huge_pr and depth > 2
    if huge:  # shortcut: a huge PR gets a shallower walk, not a module-level map; enough to keep it fast and readable
        depth = 2
    ctx.reached = graph.walk(seeds, depth, include_possible)
    mismatches, checked = rules.call_mismatches(ctx)
    endpoint_breaks = rules.endpoint_changes(ctx)
    untested, untested_ids, code_changes = rules.untested(ctx, depth)
    stale = {f.change for f in findings}
    findings += mismatches + endpoint_breaks + rules.affected_endpoints(ctx) + rules.override_mismatches(ctx) + rules.model_changes(ctx)
    findings += rules.api_changes(ctx, checked, {f.change for f in mismatches}, stale)
    findings += rules.wide_changes(ctx) + rules.new_dependencies(ctx) + untested + rules.stale_docs(ctx) + rules.config_changes(ctx)
    findings += rules.forbidden_dependencies(ctx) + rules.new_cycles(ctx) + specs.spec_changes(ctx)
    findings = [f for f in findings if not config.ignored(f.rule, f.file)]
    findings.sort(key=lambda f: (SEVERITY_ORDER[f.severity], f.rule, f.file, f.line))

    lines = git.lines_changed(root, merge_base, head)
    hits = make_hits(ctx.reached, graph, changed_new)
    return Report(
        schema_version=SCHEMA_VERSION,
        base=base_ref,
        head=head or "working tree",
        merge_base=merge_base,
        risk=rules.risk(ctx, findings, len(untested_ids), code_changes, lines),
        changes=changes,
        findings=findings,
        impacted=hits,
        endpoints=endpoint_list(ctx, endpoint_breaks, hits),
        areas=area_list(hits, changes),
        tests=sorted({h.file for h in hits if h.test and h.hop > 0}),
        languages=dict(Counter(FAMILY.get(f.lang, f.lang) for f in head_facts.values())),
        warnings=warnings(changed, head_facts, graph) + ([f"{len(seeds)} changed symbols: impact followed for 2 links only"] if huge else [])
        + [n for n in (scip_note, scip_summary(graph)) if n],
        stats={
            "files_changed": len(changed),
            "code_files_changed": sum(1 for p in pairs if p[3] is not None or p[4] is not None),
            "lines_changed": lines,
            "symbols_changed": sum(c.kind != "formatting" for c in changes),
            "files_analysed": len(head_facts),
            "graph_nodes": len(graph.nodes),
            "graph_edges": len(graph.edges),
            "unresolved_imports": len(graph.unresolved),
            "files_with_syntax_errors": sum(f.error for f in head_facts.values()),
            "untested": untested_ids,
        },
        owners=owners.summary(
            owners.load(root, head),
            changed_new | {old for status, old, _ in changed if status == "D"},
            {h.file for h in hits if h.hop > 0 and h.kind != "endpoint"},
            area,
        ),
    )


def load_scip(root: Path, path: str | None) -> tuple[dict | None, str]:
    """The SCIP index's documents: `path` (relative to the root), else index.scip at the root when present."""
    target = root / (path or "index.scip")
    if not path and not target.is_file():
        return None, ""
    try:
        return scip.read(target), ""
    except (OSError, ValueError) as error:
        return None, f"SCIP index {path or 'index.scip'} not used: {error}"


def scip_summary(graph: Graph) -> str:
    if graph.scip is None:
        return ""
    files, made, dropped = graph.scip
    if not files:
        return "SCIP index not used: none of its files are in the tree (stale index?)"
    return f"SCIP index used for {files} file(s): {made} link(s) made exact, {dropped} name-only guess(es) dropped"


def make_hits(reached: dict, graph: Graph, changed_new: set[str]) -> list[Hit]:
    hits = []
    for nid, (confidence, hop, via, reason, line) in reached.items():
        node = graph.nodes[nid]
        hits.append(Hit(nid, node.kind, node.file, node.line, hop, confidence, via, reason, area(node.file), node.test, node.file in changed_new, line))
    return sorted(hits, key=lambda h: (h.hop, RANK[h.confidence], h.id))


def endpoint_list(ctx: rules.Context, breaks: list, hits: list[Hit]) -> list[dict]:
    out = [{"endpoint": label(f.path[0]), "status": f.rule.removeprefix("endpoint-"), "file": f.file, "line": f.line} for f in breaks]
    for h in hits:
        if h.kind == "endpoint" and h.hop > 0:
            out.append({"endpoint": label(h.id), "status": "affected", "file": h.file, "line": h.line, "via": label(ctx.root_of(h.id)), "confidence": h.confidence})
    return out


def area_list(hits: list[Hit], changes: list) -> list[dict]:
    """Impact by area: how many symbols in each part of the codebase changed, or depend on a change."""
    rows: dict[str, Counter] = defaultdict(Counter)
    for c in changes:
        if c.kind != "formatting":
            rows[area(c.file)]["changed"] += 1
    for h in hits:
        if h.hop > 0 and h.kind != "endpoint":
            rows[h.area]["direct" if h.hop == 1 else "indirect"] += 1
    table = [{"area": name, "changed": r["changed"], "direct": r["direct"], "indirect": r["indirect"]} for name, r in rows.items()]
    return sorted(table, key=lambda r: (-(r["direct"] + r["indirect"]), -r["changed"], r["area"]))


def warnings(changed: list, facts: dict[str, FileFacts], graph: Graph) -> list[str]:
    out = []
    partial = sorted(new for status, _, new in changed if status != "D" and new in facts and facts[new].error)
    if partial:
        out.append(f"Tree-sitter could not fully parse {len(partial)} changed file(s); findings there may be incomplete: {', '.join(partial[:5])}")
    if graph.unresolved:
        examples = ", ".join(f"{spec} ({path}:{line})" for path, line, spec in graph.unresolved[:3])
        out.append(f"{len(graph.unresolved)} import(s) inside the repo could not be followed, e.g. {examples}")
    skipped = Counter(PurePosixPath(new).suffix for status, _, new in changed if status != "D" and PurePosixPath(new).suffix in UNSUPPORTED_CODE and not language_of(new))
    if skipped:
        out.append("Not analysed (language not supported yet): " + ", ".join(f"{n} {ext}" for ext, n in sorted(skipped.items())))
    big = [new for status, _, new in changed if status != "D" and language_of(new) and new not in facts]
    if big:
        out.append(f"Skipped {len(big)} changed file(s) that are too large or too deeply nested to parse: {', '.join(big[:3])}")
    return out


def working_tree_graph(repo: str, cache_dir: str | None = None, scip_path: str | None = None) -> Graph:
    root = git.toplevel(repo)
    config = setup(root, None)
    files = [p for p in git.list_files(root, None) if config.wanted(p)]
    cache = FactCache(cache_dir)
    facts = parse(root, None, files, set(), cache)
    cache.save()
    resolver = Resolver(set(files), facts, git.read_files(root, None, [p for p in files if is_config(p)]))
    return build(prefixed(facts, resolver), resolver, load_scip(root, scip_path or config.scip)[0])


def impact_of(
    repo: str, target: str, depth: int = 4, include_possible: bool = False, cache_dir: str | None = None, scip_path: str | None = None,
) -> tuple[list[Hit], list[str]]:
    """What depends on a file, or on one symbol (`path::Name`), in the working tree. No diff involved."""
    graph = working_tree_graph(repo, cache_dir, scip_path)
    path, _, name = target.replace("\\", "/").partition("::")
    seeds = [f"{path}::{name}"] if name else [n for n in graph.nodes if split_id(n)[0] == path and n != f"{path}::<module>"]
    reached = graph.walk(seeds, depth, include_possible)
    return make_hits(reached, graph, set()), [s for s in seeds if s in graph.nodes]
