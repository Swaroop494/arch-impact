"""Go, Java, Vue / Svelte script blocks, and the optional long tail."""

from __future__ import annotations

import pytest

from arch_impact import langs
from arch_impact.langs import extract
from conftest import findings

GO_PRICE = "package util\n\nfunc Total(items []int) int {\n\treturn len(items)\n}\n"
GO_ROUTES = (
    'package api\n\nimport "net/http"\n\nfunc Register() {\n\thttp.HandleFunc("GET /checkout", handle)\n}\n\n'
    "func handle(w http.ResponseWriter, r *http.Request) {\n\tCheckout()\n}\n"
)
GO_CHECKOUT = 'package api\n\nimport "example.com/shop/util"\n\nfunc Checkout() int {\n\treturn util.Total([]int{1})\n}\n'


def test_go_signature_change_breaks_a_caller_in_another_package(run):
    before = {"go.mod": "module example.com/shop\n\ngo 1.22\n", "util/price.go": GO_PRICE, "api/checkout.go": GO_CHECKOUT, "api/routes.go": GO_ROUTES}
    report = run(before, {**before, "util/price.go": GO_PRICE.replace("items []int)", "items []int, tax int)")})
    [hit] = findings(report, "call-mismatch")
    assert (hit.file, hit.line, hit.severity) == ("api/checkout.go", 6, "breaking") and "tax" in hit.message
    hops = {h.id: h.hop for h in report.impacted}
    assert hops["api/checkout.go::Checkout"] == 1 and hops["api/routes.go::handle"] == 2  # same package, other file
    assert any(e["endpoint"] == "GET /checkout" for e in report.endpoints)


def test_go_facts():
    facts = extract(
        "srv/server.go",
        b"package srv\n\ntype Server struct{ repo *Repo }\n\nfunc (s *Server) Handle(ids ...int) error {\n\treturn s.Save(ids...)\n}\n"
        b"func (s *Server) Save(a, b int) error { return nil }\n",
    )
    handle = facts.symbols["Server.Handle"]
    assert handle.kind == "method" and handle.exported and handle.local_types["s"] == "Server"
    assert [p.kind for p in handle.params] == ["var_positional"] and handle.calls[0].splat
    assert [p.name for p in facts.symbols["Server.Save"].params] == ["a", "b"]
    assert extract("srv/server_test.go", b"package srv\n").is_test


JAVA_HELPER = "package com.shop.util;\n\npublic class Pricing {\n    public static int total(int a) {\n        return a;\n    }\n}\n"
JAVA_CONTROLLER = (
    "package com.shop.api;\n\nimport com.shop.util.Pricing;\nimport org.springframework.web.bind.annotation.*;\n\n"
    '@RestController\n@RequestMapping("/api")\npublic class OrderController {\n'
    '    @GetMapping("/orders/{id}")\n    public int get(@PathVariable int id) {\n        return Pricing.total(id);\n    }\n}\n'
)


def test_java_signature_change_breaks_a_caller_and_reaches_a_spring_route(run):
    root = "src/main/java/com/shop/"
    before = {root + "util/Pricing.java": JAVA_HELPER, root + "api/OrderController.java": JAVA_CONTROLLER}
    report = run(before, {**before, root + "util/Pricing.java": JAVA_HELPER.replace("int a)", "int a, int tax)")})
    [hit] = findings(report, "call-mismatch")
    assert (hit.file, hit.line, hit.severity) == (root + "api/OrderController.java", 11, "breaking")
    assert any(e["endpoint"] == "GET /api/orders/{id}" for e in report.endpoints)


def test_java_facts():
    facts = extract(
        "src/main/java/a/Outer.java",
        b"package a;\nimport static a.B.go;\npublic class Outer {\n  private Repo repo;\n  public Outer(Repo repo) { this.repo = repo; }\n"
        b"  void run(String... xs) { repo.find(); helper(); go(); }\n  private void helper() {}\n"
        b'  public static class Inner { @PostMapping(path = "/x") public void m() {} }\n}\n',
    )
    run_ = facts.symbols["Outer.run"]
    assert facts.symbols["Outer.constructor"].params[0].name == "repo" and facts.symbols["Outer.Inner.m"].exported
    assert run_.local_types["repo"] == "Repo" and run_.params[0].kind == "var_positional" and not run_.exported
    assert [(c.receiver, c.name) for c in run_.calls] == [("repo", "find"), ("this", "helper"), ("", "go")]
    assert [(r.method, r.path) for r in facts.routes] == [("POST", "/x")]
    assert extract("src/test/java/a/OuterTest.java", b"class OuterTest {}").is_test


FMT = "export function fmt(n: number): string {\n  return String(n);\n}\n"


@pytest.mark.parametrize("ext", ["vue", "svelte"])
def test_component_calls_a_changed_ts_function(run, ext):
    component = '<template>\n  <p>{{ label }}</p>\n</template>\n\n<script setup lang="ts">\nimport { fmt } from "./fmt";\nconst label = fmt(1);\n</script>\n'
    before = {"src/fmt.ts": FMT, f"src/Price.{ext}": component, "src/App.ts": f"import Price from './Price.{ext}';\nexport const app = [Price];\n"}
    report = run(before, {**before, "src/fmt.ts": FMT.replace("n: number)", "n: number, unit: string)")})
    [hit] = findings(report, "call-mismatch")
    assert (hit.file, hit.line) == (f"src/Price.{ext}", 7)  # the line in the component, not in the script block
    assert "src/App.ts::app" in {h.id for h in report.impacted}  # imported into another file through the component


def test_long_tail_is_skipped_without_the_language_pack(monkeypatch):
    monkeypatch.setattr(langs, "language_pack", lambda: None)
    assert langs.language_of("src/lib.rs") is None and extract("src/lib.rs", b"fn main() {}") is None


def test_long_tail_gets_symbols_with_the_language_pack():
    pytest.importorskip("tree_sitter_language_pack")
    facts = extract("src/lib.rs", b"struct Cart {}\nfn total() -> i32 { helper() }\nfn helper() -> i32 { 1 }\n")
    assert {"Cart", "total", "helper"} <= facts.symbols.keys() and "helper" in facts.symbols["total"].names
