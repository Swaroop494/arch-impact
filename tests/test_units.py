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


def test_python_source_roots():
    index = python_modules({"src/pkg/__init__.py", "src/pkg/core.py", "scripts/run.py"})
    assert index["pkg.core"] == "src/pkg/core.py" and index["pkg"] == "src/pkg/__init__.py"
    resolver = Resolver({"scripts/run.py", "scripts/helpers.py"}, {}, {})
    assert resolver.module("scripts/run.py", "helpers", "python") == "scripts/helpers.py"  # sibling of a script


def test_mermaid_labels_cannot_inject():
    label = safe('GET /x"]; click n0 call evil() %%<script>')
    assert '"' not in label and "<" not in label and len(label) <= 42
