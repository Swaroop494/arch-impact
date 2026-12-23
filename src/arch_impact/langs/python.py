"""Python: definitions, imports, uses, calls, FastAPI / Flask / Django routes and router prefixes."""

from __future__ import annotations

from ..model import Call, Mount, Param, Route, Symbol
from .base import Extractor, line, text

ROUTE_DECORATORS = {"get", "post", "put", "patch", "delete", "head", "options", "route", "api_route", "websocket"}
HTTP_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
ROUTERS = {"APIRouter", "Blueprint"}  # objects that take their own prefix
INCLUDES = {"include_router", "register_blueprint"}
PREFIX_KEYWORDS = ("prefix", "url_prefix")


def dotted(node) -> str:
    """`a.b.c` for a chain of names, `Foo()` for a new object of a class, "?" for anything more complex."""
    if node is None:
        return "?"
    if node.type == "identifier":
        return text(node)
    if node.type == "attribute":
        left = dotted(node.child_by_field_name("object"))
        return "?" if left == "?" or left.endswith("()") else f"{left}.{text(node.child_by_field_name('attribute'))}"
    if node.type == "call":  # Foo(...).method(): classes are CapWords
        name = dotted(node.child_by_field_name("function"))
        return f"{name}()" if name != "?" and not name.endswith("()") and name.rsplit(".", 1)[-1][:1].isupper() else "?"
    return "?"


def string_value(node) -> str | None:
    """The value of a plain string literal; None for f-strings with placeholders and non-strings."""
    if node is None or node.type != "string":
        return None
    if any(c.type == "interpolation" for c in node.named_children):
        return None
    return "".join(text(c) for c in node.named_children if c.type == "string_content")


def keyword(args, names) -> tuple[bool, str | None]:
    """(present, plain string value) of the first keyword argument in `names`."""
    for a in args.named_children if args is not None else ():
        if a.type == "keyword_argument" and text(a.child_by_field_name("name")) in names:
            return True, string_value(a.child_by_field_name("value"))
    return False, None


def django_path(value: str) -> str:
    return "/" + value.removeprefix("^").removesuffix("$")  # re_path patterns are anchored regexes


class PythonExtractor(Extractor):
    IMPORTS = ("import_statement", "import_from_statement", "future_import_statement")

    def __init__(self, *args):
        self.public: list[str] | None = None  # names listed in __all__
        super().__init__(*args)

    def visit(self, node, scope: Symbol) -> None:
        if node is None:  # missing parts of code Tree-sitter could not parse
            return
        kind = node.type
        if kind == "decorated_definition":
            decorators = [c for c in node.named_children if c.type == "decorator"]
            self.define(node.child_by_field_name("definition"), scope, decorators, node)
        elif kind in ("function_definition", "class_definition"):
            self.define(node, scope, [], node)
        elif kind == "import_statement":
            self.import_statement(node, scope)
        elif kind == "import_from_statement":
            self.from_import(node, scope)
        elif kind == "call":
            self.call(node, scope)
        elif kind == "attribute":
            self.attribute(node, scope)
        elif kind == "identifier":
            self.use(scope, text(node), node)
        elif kind == "assignment":
            self.assignment(node, scope)
        elif kind == "keyword_argument":  # in f(name=value) only the value is a use
            self.visit(node.child_by_field_name("value"), scope)
        elif kind == "lambda":  # its parameters are not uses
            self.visit(node.child_by_field_name("body"), scope)
        elif kind not in ("comment", "future_import_statement"):
            self.visit_children(node, scope)

    def define(self, node, scope: Symbol, decorators: list, outer) -> None:
        name = text(node.child_by_field_name("name")) if node is not None else ""
        if not name:
            self.visit_children(outer, scope)
            return
        body = node.child_by_field_name("body")
        labels = [text(d)[1:].strip() for d in decorators]
        public = not name.startswith("_") and (scope.kind == "module" or (scope.kind == "class" and scope.exported))
        if node.type == "class_definition":
            bases = node.child_by_field_name("superclasses")
            sym = self.add(scope, name, "class", node, body, outer, decorators=labels, exported=public, bases=text(bases))
            if bases is not None:
                sym.supers = [d for c in bases.named_children if (d := dotted(c)) != "?" and not d.endswith("()")]
                self.visit(bases, sym)
        else:
            params = node.child_by_field_name("parameters")
            kind = "method" if scope.kind == "class" else "function"
            returns = text(node.child_by_field_name("return_type"))
            sym = self.add(
                scope, name, kind, node, body, outer, decorators=labels, exported=public, params=self.params(params), returns=returns
            )
            for p in sym.params:  # `svc: UserService` lets svc.method() be resolved
                if p.annotation.replace(".", "").replace("_", "").isalnum():
                    sym.local_types[p.name] = p.annotation
            for p in params.named_children if params is not None else ():  # defaults and annotations are uses
                for part in (p.child_by_field_name("type"), p.child_by_field_name("value")):
                    if part is not None:
                        self.visit(part, sym)
            self.visit(node.child_by_field_name("return_type"), sym)  # `-> UserOut`: the handler returns that model
        for decorator in decorators:  # a decorator's references belong to what it decorates
            self.visit_children(decorator, sym)
            self.route(decorator, sym)
        if body is not None:
            self.visit(body, sym)

    def params(self, node) -> list[Param]:
        out: list[Param] = []
        kind = "normal"
        for p in node.named_children if node is not None else ():
            t = p.type
            inner = p.named_children[0] if t == "typed_parameter" and p.named_children else p
            annotation = text(p.child_by_field_name("type"))
            if t == "positional_separator":  # everything before `/` is positional-only
                for q in out:
                    if q.kind == "normal":
                        q.kind = "positional_only"
            elif t == "keyword_separator":  # everything after a bare `*` is keyword-only
                kind = "keyword_only"
            elif inner.type in ("list_splat_pattern", "dictionary_splat_pattern"):
                star = inner.type == "list_splat_pattern"
                out.append(Param(text(inner).lstrip("*"), "var_positional" if star else "var_keyword", True, annotation))
                if star:
                    kind = "keyword_only"
            elif t == "identifier":
                out.append(Param(text(p), kind))
            elif t == "typed_parameter":
                out.append(Param(text(inner), kind, False, annotation))
            elif t in ("default_parameter", "typed_default_parameter"):
                out.append(Param(text(p.child_by_field_name("name")), kind, True, annotation))
        return out

    def call(self, node, scope: Symbol) -> None:
        fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        positional, keywords, splat, values = 0, [], False, []
        if args is not None and args.type == "generator_expression":
            positional = 1
        elif args is not None:
            for a in args.named_children:
                if a.type == "keyword_argument":
                    keywords.append(text(a.child_by_field_name("name")))
                elif a.type in ("list_splat", "dictionary_splat"):
                    splat = True
                elif a.type != "comment":
                    positional += 1
                    values.append(a)
        if fn.type == "identifier":
            if text(fn) in ("path", "re_path") and scope.kind in ("module", "variable") and self.django_route(node, values):
                return
            scope.calls.append(Call(text(fn), "", line(node), positional, keywords, splat))
        elif fn.type == "attribute":
            name, receiver = text(fn.child_by_field_name("attribute")), dotted(fn.child_by_field_name("object"))
            scope.calls.append(Call(name, receiver, line(node), positional, keywords, splat))
            url = string_value(values[0]) if values else None
            if self.facts.is_test and name in HTTP_VERBS and url and url.startswith("/"):
                scope.requests.append((name.upper(), url, line(node)))  # test client: client.get("/users/1")
            if name in INCLUDES and values and "?" not in (receiver, dotted(values[0])):
                present, prefix = keyword(args, PREFIX_KEYWORDS)
                if not present or prefix is not None:  # a computed prefix is unknown: the routes keep their bare paths
                    self.facts.mounts.append(Mount(receiver, prefix or "", dotted(values[0]), line(node)))
        self.visit(fn, scope)
        if args is not None:
            self.visit(args, scope)

    def attribute(self, node, scope: Symbol) -> None:
        obj = node.child_by_field_name("object")
        receiver = dotted(obj)
        if receiver != "?":
            self.use_attr(scope, receiver, text(node.child_by_field_name("attribute")), node)
        if receiver == "?" or receiver.endswith("()"):
            self.visit(obj, scope)  # the call itself: Foo(...) in Foo(...).method()
        else:
            self.use(scope, receiver.split(".")[0], node)

    def assignment(self, node, scope: Symbol) -> None:
        left, right, annotation = (node.child_by_field_name(f) for f in ("left", "right", "type"))
        if left is None:
            self.visit_children(node, scope)
            return
        if scope.kind == "module" and left.type == "identifier":
            name = text(left)
            if name == "__all__" and right is not None:
                self.public = [v for c in right.named_children if (v := string_value(c)) is not None]
            parent = node.parent
            outer = parent if parent is not None and parent.type == "expression_statement" else node
            sym = self.add(scope, name, "variable", node, right, outer, exported=not name.startswith("_"))
            for part in (annotation, right):
                if part is not None:
                    self.visit(part, sym)
            self.remember_type(self.module, name, right)
            if right is not None and right.type == "call" and dotted(right.child_by_field_name("function")).rsplit(".", 1)[-1] in ROUTERS:
                prefix = keyword(right.child_by_field_name("arguments"), PREFIX_KEYWORDS)[1]
                if prefix:
                    self.facts.mounts.append(Mount("", prefix, name, line(node)))
            return
        if left.type == "identifier" and scope.kind == "class":
            name = text(left)  # a class attribute is also self.<name>
            self.remember_type(scope, f"self.{name}", right, annotation)
            if annotation is not None and not text(annotation).startswith(("ClassVar", "typing.ClassVar")):
                required = right is None or text(right).startswith("Field(...")  # `email: str` / `Field(...)`: no default
                scope.fields.append(Param(name, default=not required, annotation=text(annotation)))
        elif left.type == "identifier":
            self.remember_type(scope, text(left), right)
        else:
            if left.type == "attribute" and text(left.child_by_field_name("object")) == "self":
                cls = self.enclosing_class(scope)  # self.repo = Repo() / = repo (a typed parameter), in any method
                if cls is not None:
                    self.remember_type(cls, text(left), right, annotation, scope.local_types)
            self.visit(left, scope)
        for part in (annotation, right):
            if part is not None:
                self.visit(part, scope)

    def remember_type(self, scope: Symbol, name: str, value, annotation=None, known: dict | None = None) -> None:
        """`x = Foo(...)`, `x: Foo` or `x = y` with y's type in `known`: remember that x holds a Foo, so
        x.method() can be followed later."""
        typ = text(annotation)
        if typ.replace(".", "").replace("_", "").isalnum():
            scope.local_types[name] = typ
        elif value is not None and value.type == "identifier" and known and text(value) in known:
            scope.local_types[name] = known[text(value)]
        if value is not None and value.type == "call":
            target = dotted(value.child_by_field_name("function"))
            if target != "?" and target.rsplit(".", 1)[-1][:1].isupper():  # classes are CapWords
                scope.local_types[name] = target

    def import_statement(self, node, scope: Symbol) -> None:
        for child in node.named_children:
            if child.type == "dotted_name":  # import a.b
                self.add_import(text(child), "", text(child), node, scope)
            elif child.type == "aliased_import":  # import a.b as c
                self.add_import(text(child.child_by_field_name("name")), "", text(child.child_by_field_name("alias")), node, scope)

    def from_import(self, node, scope: Symbol) -> None:
        module = text(node.child_by_field_name("module_name"))
        if any(c.type == "wildcard_import" for c in node.named_children):
            self.add_import(module, "*", "", node, scope)
        for child in node.children_by_field_name("name"):
            if child.type == "aliased_import":
                name, alias = text(child.child_by_field_name("name")), text(child.child_by_field_name("alias"))
            else:
                name = alias = text(child)
            self.add_import(module, name, alias, node, scope)

    def route(self, decorator, sym: Symbol) -> None:
        """@app.get("/users/{id}"), @router.post(...), @app.route("/x", methods=[...])."""
        call = decorator.named_children[0] if decorator.named_children else None
        if call is None or call.type != "call":
            return
        fn, args = call.child_by_field_name("function"), call.child_by_field_name("arguments")
        verb = text(fn.child_by_field_name("attribute")) if fn.type == "attribute" else ""
        if verb not in ROUTE_DECORATORS or args is None or args.type != "argument_list":
            return
        values = [a for a in args.named_children if a.type not in ("comment", "keyword_argument")]
        path = string_value(values[0]) if values else None
        if path is None or (path and not path.startswith("/")):
            return
        methods = ["WS"] if verb == "websocket" else [verb.upper()]
        if verb in ("route", "api_route"):
            methods = ["GET"]
            for kw in args.named_children:
                if kw.type == "keyword_argument" and text(kw.child_by_field_name("name")) == "methods":
                    listed = [string_value(c) for c in kw.child_by_field_name("value").named_children]
                    methods = [m.upper() for m in listed if m] or methods
        router = dotted(fn.child_by_field_name("object"))
        for method in methods:
            self.facts.routes.append(Route(method, path or "/", sym.qualname, line(decorator), "python", router if "." not in router else ""))

    def django_route(self, node, values: list) -> bool:
        """path('users/<int:pk>/', views.detail) in urls.py: a handler symbol that uses the view;
        path('api/', include('app.urls')): app.urls' patterns are served under /api/."""
        url = string_value(values[0]) if len(values) >= 2 else None
        if url is None or not any(i.module.split(".")[0] == "django" for i in self.facts.imports):
            return False
        target = values[1]
        if target.type == "call" and text(target.child_by_field_name("function")) == "include":
            inner = [a for a in target.child_by_field_name("arguments").named_children if a.type != "comment"]
            module = string_value(inner[0]) if inner else None
            if module is None:
                return False
            self.facts.mounts.append(Mount("urlpatterns", django_path(url), "urlpatterns", line(node), module))
            return True
        outer = node.parent if node.parent is not None and node.parent.type == "expression_statement" else node
        sym = self.add(self.module, f"ANY {django_path(url)}", "handler", node, None, outer)
        for value in values[1:]:
            self.visit(value, sym)
        self.facts.routes.append(Route("ANY", django_path(url), sym.qualname, line(node), "django", "urlpatterns"))
        return True

    def finish(self) -> None:
        if self.public is not None:  # __all__ decides what a module exports
            for qualname, sym in self.facts.symbols.items():
                if "." not in qualname and qualname != "<module>":
                    sym.exported = qualname in self.public
        roots = {imp.module.split(".")[0] for imp in self.facts.imports}
        framework = "fastapi" if "fastapi" in roots else "flask" if "flask" in roots else "python"
        for route in self.facts.routes:
            if route.framework == "python":
                route.framework = framework
