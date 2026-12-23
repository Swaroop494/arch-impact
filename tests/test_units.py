"""Small pieces with many edge cases."""

from __future__ import annotations

import re

from arch_impact.graph import url_pattern
from arch_impact.langs import extract
from arch_impact.model import Call
from arch_impact.render.mermaid import safe
from arch_impact.resolve import Resolver, match_pattern, parse_jsonc, python_modules
from arch_impact.rules import fits


def params(code: str, name: str, path: str = "m.py"):
    return extract(path, code.encode()).symbols[name].params


def call(positional=0, keywords=(), splat=False):
    return Call("f", "", 1, positional, list(keywords), splat)


def test_fits_python_rules():
    p = params("def f(a, /, b, c=1, *, d, e=2, **kw): pass", "f")
    assert fits(p, call(2, ["d"])) is None
    assert "`d`" in fits(p, call(2))
    assert "at most 3" in fits(p, call(4, ["d"]))
    assert fits(p, call(2, ["d", "anything"])) is None  # **kw takes it
    assert fits(p, call(0, splat=True)) is None  # *args at the call site: can't tell


def test_fits_typescript_optional_and_rest():
    p = params("function f(a: number, b?: string, c = 2, ...rest: number[]) {}", "f", "m.ts")
    assert fits(p, call(1)) is None and fits(p, call(9)) is None
    assert "`a`" in fits(p, call(0))


def test_url_pattern_matches_route_parameters():
    for route, url in (("/users/{id}", "/users/7"), ("/users/:id", "/users/7/"), ("/f/[slug]", "/f/a-b"), ("/i/<int:n>", "/i/3")):
        assert re.match(url_pattern(route), url), route
    assert not re.match(url_pattern("/users/{id}"), "/users/7/posts")


def test_jsonc_and_tsconfig_paths():
    assert parse_jsonc(b'{\n // c\n "a": "http://x", /* b */ "b": [1,],\n}') == {"a": "http://x", "b": [1]}
    assert match_pattern("@/*", "@/lib/x") == "lib/x" and match_pattern("@/*", "lodash") is None
    files = {"src/lib/x.ts", "src/app.ts"}
    resolver = Resolver(files, {}, {"tsconfig.json": b'{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}'})
    assert resolver.module("src/app.ts", "@/lib/x", "typescript") == "src/lib/x.ts"
    assert resolver.module("src/app.ts", "./lib/x.js", "typescript") == "src/lib/x.ts"  # ESM style
    assert resolver.module("src/app.ts", "./styles.css", "typescript") is None


def test_tsconfig_extends_from_packages_and_arrays():
    files = {"src/lib/x.ts", "src/app.ts", "web/app.ts", "web/ui/y.ts"}
    configs = {
        "node_modules/@acme/base/tsconfig.json": b'{"compilerOptions": {"baseUrl": "."}}',
        "node_modules/shared/package.json": b'{"name": "shared", "tsconfig": "./cfg/tsconfig.app.json"}',
        "node_modules/shared/cfg/tsconfig.app.json": b'{"compilerOptions": {"paths": {"~/*": ["ui/*"]}}}',
        "tsconfig.json": b'{"extends": ["@acme/base/tsconfig.json", "@missing/pkg"]}',  # a missing one is skipped
        "web/tsconfig.json": b'{"extends": "shared"}',
    }
    resolver = Resolver(files, {}, configs)
    assert resolver.module("src/app.ts", "src/lib/x", "typescript") == "src/lib/x.ts"  # baseUrl from node_modules
    assert resolver.module("web/app.ts", "~/y", "typescript") == "web/ui/y.ts"  # package.json `tsconfig` field


def test_tsconfig_project_references_and_out_dir():
    files = {"app/main.ts", "core/src/lib/x.ts"}
    configs = {
        "app/tsconfig.json": b'{"references": [{"path": "../core/tsconfig.json"}]}',
        "core/tsconfig.json": b'{"compilerOptions": {"baseUrl": "src", "outDir": "dist", "rootDir": "src"}}',
    }
    resolver = Resolver(files, {}, configs)
    assert resolver.module("app/main.ts", "lib/x", "typescript") == "core/src/lib/x.ts"  # via the referenced baseUrl
    assert resolver.module("app/main.ts", "../core/dist/lib/x.js", "typescript") == "core/src/lib/x.ts"  # outDir -> rootDir


def test_package_json_exports_and_imports():
    files = {"pkgs/ui/src/index.ts", "pkgs/ui/src/main.ts", "pkgs/ui/src/button.tsx", "pkgs/ui/src/internal/a.ts", "pkgs/ui/lib/util.ts", "app/main.ts"}
    configs = {
        "pkgs/ui/package.json": b"""{"name": "@acme/ui",
            "exports": {".": {"import": "./src/index.ts", "types": "./dist/main.d.ts"},
                        "./components/*": "./src/*.tsx", "./components/secret": null},
            "imports": {"#internal/*": "./src/internal/*.ts", "#util": {"node": "./lib/util.ts"}, "#dep": "@acme/ui"}}""",
        "pkgs/ui/tsconfig.json": b'{"compilerOptions": {"outDir": "dist", "rootDir": "src"}}',
    }
    resolver = Resolver(files, {}, configs)
    # `types` wins, and its built `.d.ts` maps back to the source through outDir/rootDir
    assert resolver.module("app/main.ts", "@acme/ui", "typescript") == "pkgs/ui/src/main.ts"
    assert resolver.module("app/main.ts", "@acme/ui/components/button", "typescript") == "pkgs/ui/src/button.tsx"
    assert resolver.module("pkgs/ui/src/button.tsx", "#internal/a", "typescript") == "pkgs/ui/src/internal/a.ts"
    assert resolver.module("pkgs/ui/src/button.tsx", "#util", "typescript") == "pkgs/ui/lib/util.ts"
    assert resolver.module("pkgs/ui/src/button.tsx", "#dep", "typescript") == "pkgs/ui/src/main.ts"
    assert resolver.module("app/main.ts", "@acme/ui/components/secret", "typescript") is None  # blocked by null
    assert resolver.looks_internal("pkgs/ui/src/button.tsx", "#nope", "typescript")


def test_python_source_roots():
    index = python_modules({"src/pkg/__init__.py", "src/pkg/core.py", "scripts/run.py"})
    assert index["pkg.core"] == "src/pkg/core.py" and index["pkg"] == "src/pkg/__init__.py"
    resolver = Resolver({"scripts/run.py", "scripts/helpers.py"}, {}, {})
    assert resolver.module("scripts/run.py", "helpers", "python") == "scripts/helpers.py"  # sibling of a script


def test_mermaid_labels_cannot_inject():
    label = safe('GET /x"]; click n0 call evil() %%<script>')
    assert '"' not in label and "<" not in label and len(label) <= 42
