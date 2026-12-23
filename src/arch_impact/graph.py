"""The head revision's dependency graph, and the walk that finds everything a change reaches.

An edge points from a dependent to what it depends on, with a confidence:
  exact     the name was followed through imports, or is defined in the same file
  likely    a method on an object whose class we inferred (x = Foo(), svc: Service, this.repo: Repo)
  possible  only the method name matched (obj.save() with obj of unknown type)
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from . import scip
from .model import Call, FileFacts, Symbol, endpoint_id, node_id, split_id
from .resolve import Resolver

RANK = {"exact": 0, "likely": 1, "possible": 2}
BY_NAME_LIMIT = 3  # a method name defined in more classes than this is too ambiguous to guess


@dataclass
class Edge:
    source: str  # the node that depends ...
    target: str  # ... on this one
    confidence: str
    reason: str  # calls | uses | imports | handles | contains | requests | overrides
    line: int


@dataclass
class Node:
    id: str
    kind: str
    file: str
    line: int
    test: bool


class Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: dict[tuple[str, str], Edge] = {}
        self.calls: list[tuple[str, Call, str, str]] = []  # (caller id, call, callee id, confidence)
        self.unresolved: list[tuple[str, int, str]] = []  # (file, line, import we could not follow)
        self.dependents: dict[str, list[Edge]] = defaultdict(list)
        self.scip: tuple[int, int, int] | None = None  # SCIP index: (files used, links made exact, guesses dropped)
        self.supers: dict[str, list[str]] = {}  # class id -> ids of the classes and interfaces it extends or implements

    def link(self, source: str, target: str | None, confidence: str, reason: str, line: int) -> None:
        if target is None or source == target or target not in self.nodes:
            return
        old = self.edges.get((source, target))
        if old is None or RANK[confidence] < RANK[old.confidence]:
            self.edges[(source, target)] = Edge(source, target, confidence, reason, line)

    def walk(self, seeds: list[str], depth: int, include_possible: bool = False) -> dict[str, tuple[str, int, str, str, int]]:
        """Everything that depends on `seeds`, up to `depth` hops: id -> (confidence, hop, via, reason, line).
        Strong links are walked first, so each node keeps its strongest path; a path is as strong as its
        weakest link."""
        start = [s for s in dict.fromkeys(seeds) if s in self.nodes]
        best = {s: ("exact", 0, "", "changed", 0) for s in start}
        for tier in ("exact", "likely", "possible")[: 3 if include_possible else 2]:
            seen, frontier = set(start), list(start)
            for hop in range(1, depth + 1):
                reached = []
                for node in frontier:
                    for edge in self.dependents.get(node, ()):
                        if RANK[edge.confidence] > RANK[tier] or edge.source in seen:
                            continue
                        seen.add(edge.source)
                        reached.append(edge.source)
                        best.setdefault(edge.source, (tier, hop, node, edge.reason, edge.line))
                frontier = reached
        return best


def build(facts: dict[str, FileFacts], resolver: Resolver, scip_docs: dict | None = None) -> Graph:
    graph = Graph()
    methods: dict[str, list[str]] = defaultdict(list)  # method name -> ids, for calls on unknown objects
    for path, f in facts.items():
        for qualname, sym in f.symbols.items():
            nid = node_id(path, qualname)
            graph.nodes[nid] = Node(nid, sym.kind, path, sym.line, f.is_test)
            if sym.kind == "method" and not f.is_test:
                methods[qualname.rsplit(".", 1)[-1]].append(nid)
        for route in f.routes:
            graph.nodes.setdefault(endpoint_id(route), Node(endpoint_id(route), "endpoint", path, route.line, False))
    linkers = [Linker(graph, f, resolver, methods) for f in facts.values()]
    for linker in linkers:  # every class's bases first: calls and overrides follow them across files
        linker.resolve_supers()
    for linker in linkers:
        linker.run()
    patterns = [(re.compile(url_pattern(r.path)), r) for f in facts.values() for r in f.routes]
    for path, f in facts.items():
        for route in f.routes:
            graph.link(endpoint_id(route), node_id(path, route.handler), "exact", "handles", route.line)
        for qualname, sym in f.symbols.items():  # tests that call an endpoint over HTTP depend on it
            for method, url, line in sym.requests:
                for pattern, route in patterns:
                    if route.method in (method, "ANY") and pattern.match(url.split("?")[0]):
                        graph.link(node_id(path, qualname), endpoint_id(route), "likely", "requests", line)
    if scip_docs is not None:
        graph.scip = scip.apply(graph, facts, scip_docs)
    for edge in graph.edges.values():
        graph.dependents[edge.target].append(edge)
    return graph


def url_pattern(path: str) -> str:
    """A regex for a route path: {id}, :id, [id], <int:id> and $id match one segment."""
    parts = re.split(r"(\{[^}]+\}|:[A-Za-z_]\w*|\[[^\]]+\]|<[^>]+>|\$[A-Za-z_]\w*)", path)
    return "^" + "".join("[^/]+" if i % 2 else re.escape(p) for i, p in enumerate(parts)).rstrip("/") + "/?$"


class Linker:
    """Turns one file's uses and calls into graph edges."""

    def __init__(self, graph: Graph, f: FileFacts, resolver: Resolver, methods: dict[str, list[str]]):
        self.graph, self.f, self.resolver, self.methods = graph, f, resolver, methods
        self.bindings = {imp.alias: imp for imp in f.imports if imp.alias and not imp.reexport}
        self.module_types = f.symbols["<module>"].local_types

    def run(self) -> None:
        f, graph = self.f, self.graph
        for qualname, sym in f.symbols.items():
            source = node_id(f.path, qualname)
            plain_calls = {c.name for c in sym.calls if not c.receiver}
            method_calls = {(c.receiver, c.name) for c in sym.calls if c.receiver}
            for name, line in sym.names.items():
                for target, confidence in self.name(sym, name):
                    graph.link(source, target, confidence, "calls" if name in plain_calls else "uses", line)
            for (receiver, attr), line in sym.attrs.items():
                for target, confidence in self.attr(sym, receiver, attr) or ():
                    graph.link(source, target, confidence, "calls" if (receiver, attr) in method_calls else "uses", line)
            for call in sym.calls:
                targets = self.name(sym, call.name) if not call.receiver else self.attr(sym, call.receiver, call.name)
                if targets is None:  # an object we know nothing about: match the method name
                    targets = self.by_name(call.name)
                    for target, _ in targets:
                        graph.link(source, target, "possible", "calls", call.line)
                for target, confidence in targets:
                    graph.calls.append((source, call, target, confidence))
            # structure: a class is made of its members, a module of its top-level symbols;
            # creating an object runs its constructor, so a class depends on that one for sure
            parent, _, member = qualname.rpartition(".")
            parent = parent or "<module>"
            if qualname != "<module>" and (parent == "<module>" or f.symbols.get(parent, sym).kind == "class"):
                sure = member in ("__init__", "constructor") and parent != "<module>"
                graph.link(node_id(f.path, parent), source, "exact" if sure else "possible", "contains", sym.line)
                if sym.kind == "method" and not sure:  # an override depends on the method it overrides
                    for base in graph.supers.get(node_id(f.path, parent), ()):
                        for target, _ in self._member(base, member, "exact"):
                            graph.link(source, target, "exact", "overrides", sym.line)
        for imp in f.imports:
            target = self.resolver.module(f.path, imp.module, f.lang) if imp.module else None
            if target is None:
                if imp.module and self.resolver.looks_internal(f.path, imp.module, f.lang):
                    graph.unresolved.append((f.path, imp.line, imp.module))
                continue
            if not imp.alias and not imp.reexport:  # import './x', import('./x'), vi.mock('./x')
                found = self.resolver.lookup(target, "default") if imp.name == "default" else None
                graph.link(node_id(f.path, imp.scope), found or node_id(target, "<module>"), "exact", "imports", imp.line)

    def resolve_supers(self) -> None:
        for qualname, sym in self.f.symbols.items():
            found = []
            for name in sym.supers:
                receiver, _, last = name.rpartition(".")
                targets = self.attr(sym, receiver, last) if receiver else self.name(sym, name)
                found += [t for t, _ in targets or () if t in self.graph.nodes and self.graph.nodes[t].kind in ("class", "type")]
            if found:
                self.graph.supers[node_id(self.f.path, qualname)] = found

    def name(self, sym: Symbol, name: str) -> list[tuple[str, str]]:
        """What a bare name used in `sym` refers to."""
        f = self.f
        parts = sym.qualname.split(".")
        for i in range(len(parts), 0, -1):  # a function defined inside this one or an enclosing one
            scope = ".".join(parts[:i])
            if f.symbols.get(scope) is not None and f.symbols[scope].kind in ("function", "method", "handler"):
                if f"{scope}.{name}" in f.symbols:
                    return [(node_id(f.path, f"{scope}.{name}"), "exact")]
        if name in f.symbols and name != "<module>" and name != sym.qualname:
            return [(node_id(f.path, name), "exact")]
        imp = self.bindings.get(name)
        if imp is not None:
            found = self.resolver.follow(f, imp)
            if found and found.endswith("::<module>") and f.lang != "python":  # const x = require('./x'); x()
                found = self.resolver.lookup(split_id(found)[0], "default") or found
            return [(found, "exact")] if found else []
        if f.lang in ("go", "java"):  # another file of the same package needs no import
            found = self.resolver.lookup(f.path, name)
            if found:
                return [(found, "exact")]
        if f.lang in ("python", "java"):
            for imp in f.imports:
                if imp.name == "*":
                    target = self.resolver.module(f.path, imp.module, f.lang)
                    found = self.resolver.lookup(target, name) if target else None
                    if found:
                        return [(found, "exact")]
        return []

    def attr(self, sym: Symbol, receiver: str, attr: str, depth: int = 0) -> list[tuple[str, str]] | None:
        """What `receiver.attr` refers to. None means the receiver is unknown; [] means known but not found."""
        f = self.f
        if receiver.endswith("()"):  # Foo(...).method(): a new object of class Foo
            return self._member_of_type(sym, receiver[:-2], attr, depth) if depth < 3 else None
        root = receiver.split(".")[0]
        if root in ("self", "this", "cls"):
            cls = self._class_of(sym)
            if cls is None:
                return None
            if receiver == root:
                return self._member(node_id(f.path, cls.qualname), attr, "exact") or None
            typ = cls.local_types.get(receiver)  # self.repo / this.repo, typed in the class
            return self._member_of_type(sym, typ, attr, depth) if typ else None
        imp = self._binding_for(receiver)
        if imp is not None:
            rest = receiver[len(imp.alias) :].lstrip(".")
            if imp.name == "":  # a module: utils.parse(), import a.b -> a.b.c.f()
                if rest and f.lang != "python":
                    return []
                target = self.resolver.module(f.path, f"{imp.module}.{rest}" if rest else imp.module, f.lang)
                found = self.resolver.lookup(target, attr) if target else None
                return [(found, "exact")] if found else []
            if rest:
                return []
            target = self.resolver.follow(f, imp)
            if target and target.endswith("::<module>"):  # from pkg import views: views.detail()
                found = self.resolver.lookup(split_id(target)[0], attr)
                return [(found, "exact")] if found else []
            return self._member(target, attr, "exact")  # an imported class: Model.create()
        if receiver in f.symbols and f.symbols[receiver].kind == "class":  # a class from this file
            return self._member(node_id(f.path, receiver), attr, "exact")
        if f.lang == "java" and receiver[:1].isupper() and "." not in receiver:  # Helper.run(): a class of this package
            classes = self.name(sym, receiver)
            if classes:
                return self._member(classes[0][0], attr, "exact")
        typ = sym.local_types.get(receiver) or self.module_types.get(receiver)
        if typ and depth < 3:
            return self._member_of_type(sym, typ, attr, depth)
        return None

    def by_name(self, attr: str) -> list[tuple[str, str]]:
        candidates = self.methods.get(attr, [])
        return [(c, "possible") for c in candidates] if 0 < len(candidates) <= BY_NAME_LIMIT else []

    def _member_of_type(self, sym: Symbol, typ: str, attr: str, depth: int) -> list[tuple[str, str]] | None:
        receiver, _, name = typ.rpartition(".")
        classes = self.attr(sym, receiver, name, depth + 1) if receiver else self.name(sym, name)
        for cls_id, _ in classes or ():
            found = self._member(cls_id, attr, "likely")
            if found:
                return found
        return None

    def _member(self, cls_id: str | None, attr: str, confidence: str, seen: tuple = ()) -> list[tuple[str, str]]:
        """`attr` on a class, or inherited from what it extends: Sub().save() runs Base.save."""
        candidate = f"{cls_id}.{attr}" if cls_id else ""
        if candidate in self.graph.nodes:
            return [(candidate, confidence)]
        for base in self.graph.supers.get(cls_id, ()):
            if base not in seen and (found := self._member(base, attr, confidence, (*seen, cls_id))):
                return found
        return []

    def _binding_for(self, receiver: str):
        name = receiver
        while name:
            imp = self.bindings.get(name)
            if imp is not None:
                return imp
            name = name.rpartition(".")[0]
        return None

    def _class_of(self, sym: Symbol) -> Symbol | None:
        parts = sym.qualname.split(".")
        for i in range(len(parts), 0, -1):
            candidate = self.f.symbols.get(".".join(parts[:i]))
            if candidate is not None and candidate.kind == "class":
                return candidate
        return None
