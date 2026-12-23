"""TypeScript and JavaScript: definitions, ESM and CommonJS imports/exports, uses, calls,
Express-style routes and mounts, NestJS controllers, Next.js file routes and TanStack Router file routes."""

from __future__ import annotations

import re

from ..model import Call, Mount, Param, Route, Symbol
from .base import Extractor, line, text

FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}
CLASSES = {"class_declaration", "abstract_class_declaration", "class"}
TYPES = {"interface_declaration", "type_alias_declaration", "enum_declaration"}
SKIP = {
    "comment", "string", "number", "regex", "property_identifier", "private_property_identifier", "statement_identifier",
    "predefined_type", "hash_bang_line", "this", "super", "true", "false", "null", "undefined", "function_signature",
}
VERBS = {"get", "post", "put", "patch", "delete", "all", "options", "head"}
NEST_VERBS = {"Get", "Post", "Put", "Patch", "Delete", "All", "Options", "Head"}
HANDLERS = {"identifier", "member_expression", "arrow_function", "function_expression", "call_expression"}
SERVER_PACKAGES = {"express", "fastify", "hono", "koa", "@koa/router", "koa-router", "restify", "polka", "elysia", "itty-router"}
ROUTER_NAME = re.compile(r"^(app|router|server|routes?|[a-z]\w*Router)$")
NEXT_VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
APP_ROUTE = re.compile(r"^(?:src/)?app/(?P<dir>(?:.*/)?)(?P<file>route|page)\.(?:ts|tsx|js|jsx)$")
PAGES_ROUTE = re.compile(r"^(?:src/)?pages/(?P<route>.+)\.(?:ts|tsx|js|jsx)$")


def dotted(node) -> str:
    """`a.b.c` / `this.svc` for a chain of names, `Foo()` for `new Foo()`, "?" for anything more complex."""
    if node is None:
        return "?"
    if node.type in ("identifier", "this", "super"):
        return text(node)
    if node.type == "member_expression":
        left = dotted(node.child_by_field_name("object"))
        return "?" if left == "?" or left.endswith("()") else f"{left}.{text(node.child_by_field_name('property'))}"
    if node.type == "new_expression":  # new Foo().method()
        name = dotted(node.child_by_field_name("constructor"))
        return f"{name}()" if name != "?" and not name.endswith("()") else "?"
    if node.type == "parenthesized_expression" and node.named_children:
        return dotted(node.named_children[0])
    return "?"


def string_value(node) -> str | None:
    if node is None or node.type != "string":
        return None
    return "".join(text(c) for c in node.named_children if c.type == "string_fragment")


def nest_call(decorator) -> tuple[str, str | None]:
    """("Get", ":id") for @Get(':id'), ("Get", "") for @Get(), (name, None) when the path isn't a plain string."""
    call = decorator.named_children[0] if decorator.named_children else None
    if call is None or call.type != "call_expression":
        return text(call), None
    args = call.child_by_field_name("arguments")
    values = [a for a in args.named_children if a.type != "comment"] if args is not None else []
    return text(call.child_by_field_name("function")), string_value(values[0]) if values else ""


def annotation_text(node) -> str:
    return text(node).lstrip(":").strip()


def simple_type(annotation) -> str:
    """`Foo` from `: Foo`, `: ns.Foo` or `: Foo<T>`; "" for anything else."""
    if annotation is None or not annotation.named_children:
        return ""
    node = annotation.named_children[0]
    if node.type == "generic_type":
        node = node.child_by_field_name("name") or node.named_children[0]
    return text(node) if node.type in ("type_identifier", "nested_type_identifier", "identifier") else ""


def supers(heritage) -> list[str]:
    """`Base`, `mod.Base`, `I` from `extends mod.Base<T> implements I, J<K>`."""
    out = []
    for clause in heritage.named_children if heritage is not None else ():
        for c in clause.named_children:
            if c.type == "generic_type":
                c = c.child_by_field_name("name") or c.named_children[0]
            name = text(c) if c.type in ("type_identifier", "nested_type_identifier") else dotted(c)
            if c.type != "type_arguments" and name != "?" and not name.endswith("()"):
                out.append(name)
    return out


def property_param(node) -> Param:
    """A field of an interface, object type or class: `email?: string` is optional, so is one with a value."""
    optional = any(c.type == "?" for c in node.children) or node.child_by_field_name("value") is not None
    name = node.child_by_field_name("name") or node.child_by_field_name("property")
    return Param(text(name), "normal", optional, annotation_text(node.child_by_field_name("type")))


def url_from_folders(folder: str) -> str:
    """Next.js app router: drop (groups) and @slots from the folder path."""
    kept = [s for s in folder.strip("/").split("/") if s and not (s.startswith("(") and s.endswith(")")) and not s.startswith("@")]
    return "/" + "/".join(kept)


class TypeScriptExtractor(Extractor):
    IMPORTS = ("import_statement",)
    anonymous = 0  # how many anonymous functions we are inside: their variables are locals, not module symbols

    def visit(self, node, scope: Symbol) -> None:
        if node is None:
            return
        kind = node.type
        if kind == "export_statement":
            self.export(node, scope)
        elif kind == "import_statement":
            self.import_statement(node, scope)
        elif kind in ("lexical_declaration", "variable_declaration"):
            self.declarations(node, scope, False, node)
        elif kind in ("function_declaration", "generator_function_declaration") or kind in CLASSES or kind in TYPES:
            self.declare(node, scope, False, node)
        elif kind == "method_definition":
            self.method(node, scope)
        elif kind in ("public_field_definition", "field_definition"):
            self.field(node, scope)
        elif kind in FUNCTION_VALUES:  # an anonymous function: its parameter names are not uses
            self.anonymous += 1
            self.function_parts(node, scope)
            self.anonymous -= 1
        elif kind == "call_expression":
            self.call(node, scope)
        elif kind == "new_expression":
            self.new(node, scope)
        elif kind == "member_expression":
            self.member(node, scope)
        elif kind == "assignment_expression":
            self.assignment(node, scope)
        elif kind in ("identifier", "type_identifier", "shorthand_property_identifier"):
            self.use(scope, text(node), node)
        elif kind not in SKIP:
            self.visit_children(node, scope)

    # declarations

    def declare(self, node, scope: Symbol, exported: bool, outer, name: str = "") -> Symbol | None:
        name = name or text(node.child_by_field_name("name"))
        if not name:
            self.visit_children(node, scope)
            return None
        if node.type in CLASSES:
            heritage = next((c for c in node.named_children if c.type == "class_heritage"), None)
            body = node.child_by_field_name("body")
            sym = self.add(scope, name, "class", node, body, outer, exported=exported, bases=text(heritage), supers=supers(heritage))
            self.visit(heritage, sym)
            if body is not None:
                self.visit_children(body, sym)
                self.nest_routes(node, body, sym, outer)
            return sym
        if node.type in TYPES:
            body = node.child_by_field_name("body") or node.child_by_field_name("value")
            sym = self.add(scope, name, "type", node, body, outer, exported=exported)
            if body is not None and body.type in ("interface_body", "object_type"):
                sym.fields = [property_param(c) for c in body.named_children if c.type == "property_signature"]
            self.visit(node.child_by_field_name("type_parameters"), sym)
            self.visit(body, sym)
            return sym
        return self.function(node, scope, name, exported, outer)

    def function(self, value, scope: Symbol, name: str, exported: bool, outer, node=None) -> Symbol:
        """A function, method or arrow function. `value` holds the parameters and body; `node` is the
        declaration it sits in (the variable declarator for `const f = () => ...`)."""
        params = value.child_by_field_name("parameters") or value.child_by_field_name("parameter")
        returns = annotation_text(value.child_by_field_name("return_type"))
        kind = "method" if scope.kind == "class" else "function"
        sym = self.add(
            scope, name, kind, node or value, value.child_by_field_name("body"), outer, exported=exported, params=self.params(params), returns=returns
        )
        self.function_parts(value, sym)
        return sym

    def function_parts(self, value, scope: Symbol) -> None:
        """Visit what a function uses: annotations, default values and its body, but not parameter names."""
        params = value.child_by_field_name("parameters")
        for p in params.named_children if params is not None else ():
            pattern = p.child_by_field_name("pattern")
            typ = simple_type(p.child_by_field_name("type"))
            if typ and pattern is not None and pattern.type == "identifier":
                scope.local_types[text(pattern)] = typ  # `svc: UserService` lets svc.method() be followed
            for part in (p.child_by_field_name("type"), p.child_by_field_name("value"), p.child_by_field_name("right")):
                self.visit(part, scope)
        self.visit(value.child_by_field_name("return_type"), scope)
        self.visit(value.child_by_field_name("body"), scope)

    def params(self, node) -> list[Param]:
        if node is None:
            return []
        if node.type == "identifier":  # x => ...
            return [Param(text(node))]
        out = []
        for p in node.named_children:
            t = p.type
            if t in ("required_parameter", "optional_parameter"):
                pattern = p.child_by_field_name("pattern")
                if pattern is None or pattern.type == "this":
                    continue
                annotation = annotation_text(p.child_by_field_name("type"))
                if pattern.type == "rest_pattern":
                    out.append(Param(text(pattern).lstrip("."), "var_positional", True, annotation))
                else:
                    optional = t == "optional_parameter" or p.child_by_field_name("value") is not None
                    out.append(Param(text(pattern), "normal", optional, annotation))
            elif t == "identifier":
                out.append(Param(text(p)))
            elif t == "assignment_pattern":
                out.append(Param(text(p.child_by_field_name("left")), "normal", True))
            elif t == "rest_pattern":
                out.append(Param(text(p).lstrip("."), "var_positional", True))
            elif t in ("object_pattern", "array_pattern"):
                out.append(Param(text(p)))
        return out

    def method(self, node, scope: Symbol) -> None:
        name = text(node.child_by_field_name("name"))
        self.function(node, scope, name, scope.exported and not name.startswith("#"), node)
        if name == "constructor" and scope.kind == "class":  # constructor(private repo: Repo) creates this.repo
            params = node.child_by_field_name("parameters")
            for p in params.named_children if params is not None else ():
                pattern, typ = p.child_by_field_name("pattern"), simple_type(p.child_by_field_name("type"))
                if typ and pattern is not None and any(c.type in ("accessibility_modifier", "readonly") for c in p.children):
                    scope.local_types[f"this.{text(pattern)}"] = typ

    def field(self, node, scope: Symbol) -> None:
        name = text(node.child_by_field_name("name") or node.child_by_field_name("property"))
        value, annotation = node.child_by_field_name("value"), node.child_by_field_name("type")
        if value is not None and value.type in FUNCTION_VALUES:  # handle = () => {...}
            self.function(value, scope, name, scope.exported and not name.startswith("#"), node, node=node)
            return
        if scope.kind == "class":
            self.remember_type(scope, f"this.{name}", value, annotation)
            if not name.startswith("#") and not any(text(c) in ("static", "private", "protected") for c in node.children):
                scope.fields.append(property_param(node))
        self.visit(annotation, scope)
        self.visit(value, scope)

    def declarations(self, node, scope: Symbol, exported: bool, outer) -> list[Symbol]:
        out = []
        for declarator in node.named_children:
            if declarator.type == "variable_declarator":
                sym = self.declarator(declarator, scope, exported, outer)
                if sym is not None:
                    out.append(sym)
        return out

    def declarator(self, node, scope: Symbol, exported: bool, outer) -> Symbol | None:
        name_node, value, annotation = (node.child_by_field_name(f) for f in ("name", "value", "type"))
        module = self.required(value)
        if module is not None:  # const x = require('m') / const { a, b: c } = require('m')
            self.bind_require(module, name_node, node, scope)
            return None
        if name_node is None or name_node.type != "identifier":  # destructuring: not a symbol
            self.visit(annotation, scope)
            self.visit(value, scope)
            return None
        name = text(name_node)
        if value is not None and value.type in FUNCTION_VALUES:
            return self.function(value, scope, name, exported, outer, node=node)
        if scope.kind == "module" and not self.anonymous:
            sym = self.add(scope, name, "variable", node, value, outer, exported=exported)
            self.visit(annotation, sym)
            self.visit(value, sym)
            self.remember_type(self.module, name, value, annotation)
            return sym
        self.remember_type(scope, name, value, annotation)
        self.visit(annotation, scope)
        self.visit(value, scope)
        return None

    def remember_type(self, scope: Symbol, name: str, value, annotation) -> None:
        """`x = new Foo()` or `x: Foo`: remember that x holds a Foo, so x.method() can be followed later."""
        typ = simple_type(annotation)
        if value is not None and value.type == "new_expression":
            ctor = dotted(value.child_by_field_name("constructor"))
            typ = ctor if ctor != "?" else typ
        if typ:
            scope.local_types[name] = typ

    # imports and exports

    def import_statement(self, node, scope: Symbol) -> None:
        for child in node.named_children:
            if child.type == "import_require_clause":  # import x = require('m')
                module = string_value(child.child_by_field_name("source")) or ""
                self.add_import(module, "", text(child.named_children[0]), node, scope)
                return
        module = string_value(node.child_by_field_name("source"))
        if module is None:
            return
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        if clause is None:  # import './styles.css'
            self.add_import(module, "", "", node, scope)
            return
        for part in clause.named_children:
            if part.type == "identifier":  # import x from 'm'
                self.add_import(module, "default", text(part), node, scope)
            elif part.type == "namespace_import":  # import * as ns from 'm'
                self.add_import(module, "", text(part.named_children[-1]), node, scope)
            elif part.type == "named_imports":  # import { a, b as c } from 'm'
                for spec in part.named_children:
                    if spec.type == "import_specifier":
                        name = text(spec.child_by_field_name("name"))
                        self.add_import(module, name, text(spec.child_by_field_name("alias")) or name, node, scope)

    def export(self, node, scope: Symbol) -> None:
        source = node.child_by_field_name("source")
        clause = next((c for c in node.named_children if c.type == "export_clause"), None)
        if source is not None:  # export ... from './x'
            module = string_value(source) or ""
            namespace = next((c for c in node.named_children if c.type == "namespace_export"), None)
            if clause is not None:
                for spec in clause.named_children:
                    name = text(spec.child_by_field_name("name"))
                    self.add_import(module, name, text(spec.child_by_field_name("alias")) or name, node, scope, reexport=True)
            elif namespace is not None:
                self.add_import(module, "", text(namespace.named_children[-1]), node, scope, reexport=True)
            else:
                self.add_import(module, "*", "", node, scope, reexport=True)
            return
        if clause is not None:  # export { a, b as c }
            for spec in clause.named_children:
                name = text(spec.child_by_field_name("name"))
                self.facts.exports[text(spec.child_by_field_name("alias")) or name] = name
                self.use(scope, name, spec)
            return
        default = any(c.type == "default" for c in node.children)
        declaration = node.child_by_field_name("declaration")
        if declaration is not None:
            if declaration.type in ("lexical_declaration", "variable_declaration"):
                symbols = self.declarations(declaration, scope, True, node)
            else:
                symbols = [s for s in [self.declare(declaration, scope, True, node)] if s is not None]
            for sym in symbols:
                self.facts.exports["default" if default else sym.qualname] = sym.qualname
            return
        value = node.child_by_field_name("value")
        if value is None:
            self.visit_children(node, scope)
        elif value.type == "identifier":  # export default foo
            self.facts.exports["default"] = text(value)
            self.use(scope, text(value), value)
        elif value.type in FUNCTION_VALUES:  # export default () => ...
            self.facts.exports["default"] = self.function(value, scope, "default", True, node).qualname
        elif value.type in CLASSES:
            sym = self.declare(value, scope, True, node, name=text(value.child_by_field_name("name")) or "default")
            if sym is not None:
                self.facts.exports["default"] = sym.qualname
        else:  # export default <any expression>
            sym = self.add(scope, "default", "variable", value, value, node, exported=True)
            self.visit(value, sym)
            self.facts.exports["default"] = sym.qualname

    def assignment(self, node, scope: Symbol) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        target = dotted(left)
        outer = node.parent if node.parent is not None and node.parent.type == "expression_statement" else node
        if scope.kind == "module" and target in ("module.exports", "exports") and right is not None:
            if right.type == "object":  # module.exports = { a, b: c }
                for p in right.named_children:
                    if p.type == "shorthand_property_identifier":
                        self.facts.exports[text(p)] = text(p)
                    elif p.type == "pair" and p.child_by_field_name("value").type == "identifier":
                        self.facts.exports[text(p.child_by_field_name("key"))] = text(p.child_by_field_name("value"))
            elif right.type == "identifier":  # module.exports = foo
                self.facts.exports["default"] = text(right)
            self.visit(right, scope)
            return
        if scope.kind == "module" and target.startswith(("module.exports.", "exports.")) and right is not None:
            name = target.rsplit(".", 1)[1]  # exports.handler = function () {...}
            if right.type in FUNCTION_VALUES:
                sym = self.function(right, scope, name, True, outer, node=node)
            else:
                sym = self.add(scope, name, "variable", node, right, outer, exported=True)
                self.visit(right, sym)
            self.facts.exports[name] = sym.qualname
            return
        if target.startswith("this.") and target.count(".") == 1:
            cls = self.enclosing_class(scope)  # this.repo = new Repo()
            if cls is not None:
                self.remember_type(cls, target, right, None)
                if right is not None and right.type == "identifier" and text(right) in scope.local_types:
                    cls.local_types[target] = scope.local_types[text(right)]  # this.repo = repo, with `repo: Repo`
        if left is not None and left.type != "identifier":
            self.visit(left, scope)
        self.visit(right, scope)

    @staticmethod
    def required(value) -> str | None:
        """'m' for require('m'), else None."""
        if value is None or value.type != "call_expression":
            return None
        fn, args = value.child_by_field_name("function"), value.child_by_field_name("arguments")
        if fn is None or text(fn) != "require" or args is None or not args.named_children:
            return None
        return string_value(args.named_children[0])

    def bind_require(self, module: str, pattern, node, scope: Symbol) -> None:
        if pattern is not None and pattern.type == "identifier":
            self.add_import(module, "", text(pattern), node, scope)
        elif pattern is not None and pattern.type == "object_pattern":
            for p in pattern.named_children:
                if p.type == "shorthand_property_identifier_pattern":
                    self.add_import(module, text(p), text(p), node, scope)
                elif p.type == "pair_pattern":
                    key, value = p.child_by_field_name("key"), p.child_by_field_name("value")
                    self.add_import(module, text(key), text(value), node, scope)
        else:
            self.add_import(module, "", "", node, scope)

    # uses and calls

    def call(self, node, scope: Symbol) -> None:
        fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        values = [a for a in args.named_children if a.type != "comment"] if args is not None else []
        first = string_value(values[0]) if values else None
        splat = any(v.type == "spread_element" for v in values)
        if fn.type == "import":  # import('./page'): a lazily loaded module
            if first is not None:
                self.add_import(first, "default", "", node, scope)
        elif fn.type == "identifier" and text(fn) == "require":
            if first is not None:
                self.add_import(first, "", "", node, scope)
        elif fn.type == "call_expression" and text(fn.child_by_field_name("function")) in ("createFileRoute", "createLazyFileRoute"):
            inner = fn.child_by_field_name("arguments")
            path = string_value(inner.named_children[0]) if inner is not None and inner.named_children else None
            if path is not None and scope.kind != "module":  # export const Route = createFileRoute('/x')({...})
                self.facts.routes.append(Route("PAGE", path, scope.qualname, line(node), "tanstack-router"))
        elif fn.type == "member_expression":
            receiver, name = dotted(fn.child_by_field_name("object")), text(fn.child_by_field_name("property"))
            if receiver in ("vi", "jest") and name in ("mock", "doMock") and first is not None:
                self.add_import(first, "", "", node, scope)  # a test that mocks a module depends on it
            elif name == "use" and values and (first is None or first.startswith("/")) and self.is_router(receiver):
                child = dotted(values[-1])  # app.use('/api', auth, router): the router comes last
                if child != "?" and (first is not None or len(values) == 1):
                    self.facts.mounts.append(Mount(receiver, first or "", child, line(node)))
            elif name in VERBS and first is not None and first.startswith("/"):
                if self.facts.is_test:
                    scope.requests.append((name.upper(), first, line(node)))  # supertest: request(app).get('/x')
                elif len(values) >= 2 and values[-1].type in HANDLERS and self.is_router(receiver):
                    self.route(node, scope, name, first, values[1:])
                    return
            scope.calls.append(Call(name, receiver, line(node), len(values), [], splat))
        elif fn.type == "identifier":
            scope.calls.append(Call(text(fn), "", line(node), len(values), [], splat))
        self.visit(fn, scope)
        self.visit(args, scope)

    def is_router(self, receiver: str) -> bool:
        uses_server = any(i.module in SERVER_PACKAGES for i in self.facts.imports)
        return uses_server or bool(ROUTER_NAME.match(receiver.rsplit(".", 1)[-1]))

    def route(self, node, scope: Symbol, verb: str, path: str, handlers: list) -> None:
        """app.get('/users/:id', auth, handler): one handler symbol per route, holding everything it runs."""
        # shortcut: router.route('/x').get() chains aren't followed yet.
        method = "ANY" if verb == "all" else verb.upper()
        outer = node.parent if node.parent is not None and node.parent.type == "expression_statement" else node
        sym = self.add(scope, f"{method} {path}", "handler", node, None, outer)
        for handler in handlers:
            self.visit(handler, sym)
        receiver = dotted(node.child_by_field_name("function").child_by_field_name("object"))
        self.facts.routes.append(Route(method, path, sym.qualname, line(node), "express-style", receiver if "." not in receiver else ""))

    def nest_routes(self, node, body, cls: Symbol, outer) -> None:
        """NestJS: @Controller('users') on the class, @Get(':id') on a method -> GET /users/:id."""
        decorators = [c for c in node.children if c.type == "decorator"] + [c for c in outer.children if c.type == "decorator"]
        prefix = dict(nest_call(d) for d in decorators).get("Controller")
        if prefix is None:  # not a controller, or a computed path we can't read
            return
        pending = []
        for child in body.named_children:
            if child.type == "decorator":
                pending.append(child)
                continue
            method = self.facts.symbols.get(f"{cls.qualname}.{text(child.child_by_field_name('name'))}")
            for verb, path in (nest_call(d) for d in pending):
                if verb in NEST_VERBS and path is not None and method is not None and child.type == "method_definition":
                    url = "/" + "/".join(p.strip("/") for p in (prefix, path) if p.strip("/"))
                    self.facts.routes.append(Route(verb.upper().replace("ALL", "ANY"), url, method.qualname, line(child), "nestjs"))
            pending = []

    def new(self, node, scope: Symbol) -> None:
        ctor, args = node.child_by_field_name("constructor"), node.child_by_field_name("arguments")
        values = [a for a in args.named_children if a.type != "comment"] if args is not None else []
        target = dotted(ctor)
        if target != "?":
            receiver, _, name = target.rpartition(".")
            scope.calls.append(Call(name, receiver, line(node), len(values), [], any(v.type == "spread_element" for v in values)))
        self.visit(ctor, scope)
        self.visit(args, scope)

    def member(self, node, scope: Symbol) -> None:
        obj = node.child_by_field_name("object")
        receiver = dotted(obj)
        if receiver != "?":
            self.use_attr(scope, receiver, text(node.child_by_field_name("property")), node)
        if receiver == "?" or receiver.endswith("()"):
            self.visit(obj, scope)  # the expression itself: new Foo() in new Foo().method()
        elif receiver.split(".")[0] not in ("this", "super"):
            self.use(scope, receiver.split(".")[0], node)

    # routes that come from the file's path

    def finish(self) -> None:
        exports = self.facts.exports
        m = APP_ROUTE.match(self.path)  # Next.js app router: app/**/route.ts, app/**/page.tsx
        if m and m.group("file") == "route":
            for verb in NEXT_VERBS:
                if verb in exports:
                    self.file_route(verb, url_from_folders(m.group("dir")), exports[verb])
        elif m and "default" in exports:
            self.file_route("PAGE", url_from_folders(m.group("dir")), exports["default"])
        m = PAGES_ROUTE.match(self.path)  # Next.js pages router: pages/api/x.ts, pages/x.tsx
        if m and not m.group("route").rsplit("/", 1)[-1].startswith("_") and "default" in exports:
            route = re.sub(r"(^|/)index$", "", m.group("route"))
            self.file_route("ANY" if route.split("/")[0] == "api" else "PAGE", "/" + route, exports["default"])

    def file_route(self, method: str, url: str, handler: str) -> None:
        sym = self.facts.symbols.get(handler)
        if sym is not None:
            self.facts.routes.append(Route(method, url, handler, sym.line, "nextjs"))
