"""Java: classes (nested as `Outer.Inner`), methods, constructors, imports, uses, calls and Spring routes.

Qualified names are per file like the other languages; the package is the file's folder.
"""

from __future__ import annotations

from ..model import Call, Param, Route, Symbol
from .base import Extractor, line, text

CLASSES = {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
SKIP = {"comment", "line_comment", "block_comment", "string_literal", "package_declaration", "modifiers"}
MAPPINGS = {"GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "DeleteMapping": "DELETE", "PatchMapping": "PATCH", "RequestMapping": ""}


def dotted(node) -> str:
    """`a.b` / `this.repo` for a chain of names, `Foo()` for `new Foo()`, "?" for anything more complex."""
    if node is None:
        return "?"
    if node.type in ("identifier", "this", "super", "type_identifier"):
        return text(node)
    if node.type in ("field_access", "scoped_identifier", "scoped_type_identifier"):
        left = dotted(node.child_by_field_name("object") or node.child_by_field_name("scope") or node.named_children[0])
        right = node.child_by_field_name("field") or node.child_by_field_name("name") or node.named_children[-1]
        return "?" if left == "?" or left.endswith("()") else f"{left}.{text(right)}"
    if node.type == "object_creation_expression":
        name = dotted(node.child_by_field_name("type"))
        return f"{name}()" if name != "?" else "?"
    return "?"


def type_name(node) -> str:
    """`Foo` from `Foo`, `a.Foo` or `Foo<T>`; "" for primitives, arrays and anything else."""
    if node is not None and node.type == "generic_type":
        node = node.named_children[0] if node.named_children else None
    name = dotted(node)
    return "" if name == "?" else name


def string_value(node) -> str | None:
    if node is None or node.type != "string_literal":
        return None
    return "".join(text(c) for c in node.named_children if c.type == "string_fragment")


def modifiers(node):
    return next((c for c in node.children if c.type == "modifiers"), None)


def annotations(node) -> list:
    mods = modifiers(node)
    return [c for c in mods.named_children if c.type in ("annotation", "marker_annotation")] if mods is not None else []


def mapping(annotation) -> tuple[str, list[str]] | None:
    """(method, paths) for @GetMapping("/x"), @RequestMapping(path = "/x", method = RequestMethod.POST)...; None otherwise."""
    name = text(annotation.child_by_field_name("name")).rsplit(".", 1)[-1]
    if name not in MAPPINGS:
        return None
    method, paths = MAPPINGS[name], []
    args = annotation.child_by_field_name("arguments")
    for arg in args.named_children if args is not None else ():
        key, value = "value", arg
        if arg.type == "element_value_pair":
            key, value = text(arg.child_by_field_name("key")), arg.child_by_field_name("value")
        values = value.named_children if value is not None and value.type == "element_value_array_initializer" else [value]
        if key in ("value", "path"):
            paths += [s for v in values if (s := string_value(v)) is not None]
        elif key == "method":
            method = text(values[0]).rsplit(".", 1)[-1] if values else method
    return method, paths or [""]


class JavaExtractor(Extractor):
    IMPORTS = ("import_declaration", "package_declaration")

    def visit(self, node, scope: Symbol) -> None:
        if node is None:
            return
        kind = node.type
        if kind in CLASSES:
            self.declare_class(node, scope)
        elif kind in ("method_declaration", "constructor_declaration"):
            self.method(node, scope)
        elif kind in ("field_declaration", "local_variable_declaration"):
            self.variables(node, scope)
        elif kind == "import_declaration":
            self.import_declaration(node, scope)
        elif kind == "method_invocation":
            self.call(node, scope)
        elif kind == "object_creation_expression":
            typ, args = node.child_by_field_name("type"), node.child_by_field_name("arguments")
            receiver, _, name = type_name(typ).rpartition(".")
            values = args.named_children if args is not None else []
            scope.calls.append(Call(name or "?", receiver, line(node), len(values), [], False))
            self.visit(typ, scope)
            self.visit(args, scope)
            self.visit(node.child_by_field_name("body"), scope)  # anonymous class body
        elif kind == "field_access":
            self.member(node, node.child_by_field_name("object"), text(node.child_by_field_name("field")), scope)
        elif kind in ("identifier", "type_identifier"):
            self.use(scope, text(node), node)
        elif kind not in SKIP:
            self.visit_children(node, scope)

    def exported(self, node, scope: Symbol) -> bool:
        mods = modifiers(node)
        words = {c.type for c in mods.children} if mods is not None else set()
        public = bool(words & {"public", "protected"}) or (node.parent is not None and node.parent.type == "interface_body")
        return public and (scope.kind == "module" or scope.exported)

    def declare_class(self, node, scope: Symbol) -> None:
        name, body = text(node.child_by_field_name("name")), node.child_by_field_name("body")
        bases = " ".join(text(node.child_by_field_name(f)) for f in ("superclass", "interfaces") if node.child_by_field_name(f))
        labels = [text(a)[1:] for a in annotations(node)]
        sym = self.add(scope, name, "class", node, body, exported=self.exported(node, scope), bases=bases, decorators=labels)
        for f in ("superclass", "interfaces", "type_parameters"):
            self.visit(node.child_by_field_name(f), sym)
        for a in annotations(node):
            self.visit(a.child_by_field_name("arguments"), sym)
        self.visit(body, sym)

    def method(self, node, scope: Symbol) -> None:
        constructor = node.type == "constructor_declaration"
        params = node.child_by_field_name("parameters")
        labels = [text(a)[1:] for a in annotations(node)]
        sym = self.add(
            scope, "constructor" if constructor else text(node.child_by_field_name("name")), "method" if scope.kind == "class" else "function",
            node, node.child_by_field_name("body"), exported=self.exported(node, scope), params=self.params(params),
            returns=text(node.child_by_field_name("type")), decorators=labels,
        )
        for p in params.named_children if params is not None else ():
            declarator = next((c for c in p.named_children if c.type == "variable_declarator"), None)  # String... rest
            name = p.child_by_field_name("name") or (declarator.child_by_field_name("name") if declarator else None)
            typ_node = p.child_by_field_name("type") or (p.named_children[0] if p.named_children else None)
            if name is not None and type_name(typ_node):
                sym.local_types[text(name)] = type_name(typ_node)
            self.visit(typ_node, sym)
        self.visit(node.child_by_field_name("type"), sym)
        for a in annotations(node):
            self.visit(a.child_by_field_name("arguments"), sym)
            self.route(a, sym, scope)
        self.visit(node.child_by_field_name("body"), sym)

    def params(self, node) -> list[Param]:
        out = []
        for p in node.named_children if node is not None else ():
            if p.type == "formal_parameter":
                out.append(Param(text(p.child_by_field_name("name")), "normal", False, text(p.child_by_field_name("type"))))
            elif p.type == "spread_parameter":
                declarator = next((c for c in p.named_children if c.type == "variable_declarator"), None)
                name = text(declarator.child_by_field_name("name")) if declarator is not None else "args"
                out.append(Param(name, "var_positional", True, text(p.named_children[0]) if p.named_children else ""))
        return out

    def variables(self, node, scope: Symbol) -> None:
        """Fields and locals aren't symbols; their types let `repo.find()` be followed."""
        typ = type_name(node.child_by_field_name("type"))
        field = node.type == "field_declaration" and scope.kind == "class"
        for declarator in node.children_by_field_name("declarator"):
            name, value = text(declarator.child_by_field_name("name")), declarator.child_by_field_name("value")
            created = type_name(value.child_by_field_name("type")) if value is not None and value.type == "object_creation_expression" else ""
            if typ or created:
                scope.local_types[f"this.{name}" if field else name] = created if typ == "var" else typ or created
            self.visit(value, scope)
        self.visit(node.child_by_field_name("type"), scope)

    def import_declaration(self, node, scope: Symbol) -> None:
        target = next((c for c in node.named_children if c.type in ("scoped_identifier", "identifier")), None)
        if target is None:
            return
        spec = text(target)
        if any(c.type == "asterisk" for c in node.named_children):  # import a.b.*;
            self.add_import(spec, "*", "", node, scope)
        else:  # import a.b.C; import a.b.C.Inner; import static a.b.C.method;
            last = spec.rsplit(".", 1)[-1]
            self.add_import(spec, last, last, node, scope)

    def call(self, node, scope: Symbol) -> None:
        obj, args = node.child_by_field_name("object"), node.child_by_field_name("arguments")
        name = text(node.child_by_field_name("name"))
        values = [a for a in args.named_children if "comment" not in a.type] if args is not None else []
        if obj is None and (any(i.alias == name for i in self.facts.imports) or self.enclosing_class(scope) is None):
            scope.calls.append(Call(name, "", line(node), len(values), [], False))  # import static a.B.name
            self.use(scope, name, node)
        elif obj is None:  # name(...) inside a class is this.name(...)
            scope.calls.append(Call(name, "this", line(node), len(values), [], False))
            self.use_attr(scope, "this", name, node)
        else:
            scope.calls.append(Call(name, dotted(obj), line(node), len(values), [], False))
            self.member(node, obj, name, scope)
        self.visit(args, scope)

    def member(self, node, obj, attr: str, scope: Symbol) -> None:
        receiver = dotted(obj)
        if receiver != "?":
            self.use_attr(scope, receiver, attr, node)
        if receiver == "?" or receiver.endswith("()"):
            self.visit(obj, scope)
        elif receiver.split(".")[0] not in ("this", "super"):
            self.use(scope, receiver.split(".")[0], node)

    def route(self, annotation, sym: Symbol, cls: Symbol) -> None:
        found = mapping(annotation)
        if found is None or cls.kind != "class":
            return
        node = self.spans[cls.qualname][0]
        prefixes = next((m[1] for a in annotations(node) if (m := mapping(a)) is not None), [""])
        method, paths = found
        for prefix in prefixes:
            for path in paths:
                url = "/" + "/".join(p.strip("/") for p in (prefix, path) if p.strip("/"))
                self.facts.routes.append(Route(method or "ANY", url, sym.qualname, line(annotation), "spring"))

    def finish(self) -> None:
        for qualname, sym in self.facts.symbols.items():  # a method can use a field without `this.`
            cls = self.enclosing_class(sym) if sym.kind == "method" else None
            for key, typ in cls.local_types.items() if cls is not None else ():
                if key.startswith("this."):
                    sym.local_types.setdefault(key[5:], typ)
