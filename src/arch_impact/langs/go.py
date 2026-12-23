"""Go: functions, methods (as `Type.Method`), types, imports, uses, calls and net/http routes.

Qualified names are per file like the other languages; the package is the file's folder.
"""

from __future__ import annotations

from ..model import Call, Param, Route, Symbol
from .base import Extractor, line, text

TYPE_USES = ("type_identifier", "identifier")
SKIP = {"comment", "package_clause", "interpreted_string_literal", "raw_string_literal", "int_literal", "float_literal", "field_identifier"}
ROUTE_FUNCS = {"HandleFunc", "Handle"}


def dotted(node) -> str:
    """`a.b.c` for a chain of names, "?" for anything more complex."""
    if node is None:
        return "?"
    if node.type in ("identifier", "package_identifier", "type_identifier"):
        return text(node)
    if node.type in ("selector_expression", "qualified_type"):
        left = dotted(node.child_by_field_name("operand") or node.child_by_field_name("package"))
        right = node.child_by_field_name("field") or node.child_by_field_name("name")
        return "?" if left == "?" else f"{left}.{text(right)}"
    return "?"


def type_name(node) -> str:
    """`Foo` / `pkg.Foo` from `Foo`, `*Foo`, `Foo[T]`, `Foo{}`; "" for anything else."""
    while node is not None and node.type in ("pointer_type", "generic_type", "composite_literal"):
        node = node.child_by_field_name("type") or (node.named_children or [None])[0]
    name = dotted(node)
    return "" if name == "?" else name


def string_value(node) -> str | None:
    if node is None or node.type not in ("interpreted_string_literal", "raw_string_literal"):
        return None
    return text(node)[1:-1]


class GoExtractor(Extractor):
    IMPORTS = ("import_declaration",)

    def visit(self, node, scope: Symbol) -> None:
        if node is None:
            return
        kind = node.type
        if kind == "function_declaration":
            self.function(node, scope, text(node.child_by_field_name("name")))
        elif kind == "method_declaration":
            self.method(node, scope)
        elif kind == "type_spec" and scope.kind == "module":
            name = text(node.child_by_field_name("name"))
            typ = node.child_by_field_name("type")
            sym_kind = "class" if typ is not None and typ.type in ("struct_type", "interface_type") else "type"
            sym = self.add(scope, name, sym_kind, node, typ, exported=name[:1].isupper())
            self.visit(typ, sym)
        elif kind in ("var_spec", "const_spec") and scope.kind == "module":
            for name in node.children_by_field_name("name"):
                sym = self.add(scope, text(name), "variable", node, node.child_by_field_name("value"), exported=text(name)[:1].isupper())
                self.visit(node.child_by_field_name("type"), sym)
                self.visit(node.child_by_field_name("value"), sym)
        elif kind == "import_spec":
            self.import_spec(node, scope)
        elif kind == "call_expression":
            self.call(node, scope)
        elif kind in ("selector_expression", "qualified_type"):
            self.selector(node, scope)
        elif kind == "short_var_declaration":  # x := Foo{} / &pkg.Foo{}: remember x's type
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if left is not None and right is not None and len(left.named_children) == len(right.named_children):
                for name, value in zip(left.named_children, right.named_children):
                    if value.type == "unary_expression":  # &Foo{}
                        value = value.child_by_field_name("operand")
                    typ = type_name(value) if value is not None and value.type == "composite_literal" else ""
                    if typ:
                        scope.local_types[text(name)] = typ
            self.visit(right, scope)
        elif kind in TYPE_USES:
            self.use(scope, text(node), node)
        elif kind not in SKIP:
            self.visit_children(node, scope)

    def function(self, node, scope: Symbol, name: str, qualname: str = "", kind: str = "function") -> Symbol:
        params = node.child_by_field_name("parameters")
        sym = self.add(
            scope, qualname or name, kind, node, node.child_by_field_name("body"), exported=name[:1].isupper(),
            params=self.params(params), returns=text(node.child_by_field_name("result")),
        )
        for p in params.named_children if params is not None else ():
            typ = type_name(p.child_by_field_name("type"))
            for n in p.children_by_field_name("name"):
                if typ:
                    sym.local_types[text(n)] = typ  # `svc *Service` lets svc.Method() be followed
            self.visit(p.child_by_field_name("type"), sym)
        self.visit(node.child_by_field_name("result"), sym)
        self.visit(node.child_by_field_name("body"), sym)
        return sym

    def method(self, node, scope: Symbol) -> None:
        receiver = node.child_by_field_name("receiver")
        decl = receiver.named_children[0] if receiver is not None and receiver.named_children else None
        typ = type_name(decl.child_by_field_name("type")) if decl is not None else ""
        name = text(node.child_by_field_name("name"))
        sym = self.function(node, scope, name, f"{typ}.{name}" if typ else name, "method")
        recv = decl.child_by_field_name("name") if decl is not None else None
        if recv is not None and typ:
            sym.local_types[text(recv)] = typ

    def params(self, node) -> list[Param]:
        out = []
        for p in node.named_children if node is not None else ():
            annotation = text(p.child_by_field_name("type"))
            names = [text(n) for n in p.children_by_field_name("name")] or ["_"]  # func(int, string): unnamed
            if p.type == "variadic_parameter_declaration":
                out.append(Param(names[0], "var_positional", True, annotation))
            elif p.type == "parameter_declaration":
                out += [Param(n, "normal", False, annotation) for n in names]
        return out

    def import_spec(self, node, scope: Symbol) -> None:
        path = string_value(node.child_by_field_name("path")) or ""
        alias = text(node.child_by_field_name("name"))
        if alias == ".":
            self.add_import(path, "*", "", node, scope)
        elif alias == "_":
            self.add_import(path, "", "", node, scope)
        else:  # shortcut: the package name is taken to be the last path element (true unless it's /vN or renamed)
            self.add_import(path, "", alias or path.rsplit("/", 1)[-1], node, scope)

    def call(self, node, scope: Symbol) -> None:
        fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        values = [a for a in args.named_children if a.type != "comment"] if args is not None else []
        splat = any(v.type == "variadic_argument" for v in values)
        if fn.type == "identifier":
            scope.calls.append(Call(text(fn), "", line(node), len(values), [], splat))
        elif fn.type == "selector_expression":
            name, receiver = text(fn.child_by_field_name("field")), dotted(fn.child_by_field_name("operand"))
            path = string_value(values[0]) if values else None
            if name in ROUTE_FUNCS and len(values) == 2 and path and "/" in path and not self.facts.is_test:
                self.route(node, scope, path, values[1])
                return
            scope.calls.append(Call(name, receiver, line(node), len(values), [], splat))
        self.visit(fn, scope)
        self.visit(args, scope)

    def route(self, node, scope: Symbol, pattern: str, handler) -> None:
        """http.HandleFunc("/users/{id}", h) or mux.HandleFunc("GET /users/{id}", h) (Go 1.22 patterns)."""
        method, _, path = pattern.rpartition(" ")
        method = method.strip() or "ANY"
        path = "/" + path.split("/", 1)[1] if not path.startswith("/") else path  # drop a host: "example.com/x"
        sym = self.add(scope, f"{method} {path}", "handler", node)
        self.visit(handler, sym)
        self.facts.routes.append(Route(method, path, sym.qualname, line(node), "net/http"))

    def selector(self, node, scope: Symbol) -> None:
        operand = node.child_by_field_name("operand") or node.child_by_field_name("package")
        receiver = dotted(operand)
        field = node.child_by_field_name("field") or node.child_by_field_name("name")
        if receiver == "?":
            self.visit(operand, scope)
            return
        self.use_attr(scope, receiver, text(field), node)
        self.use(scope, receiver.split(".")[0], node)
