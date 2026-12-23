"""End-to-end scenarios: a before/after repo in, findings out."""

from __future__ import annotations

import json
from dataclasses import asdict

from arch_impact.analyze import analyze
from arch_impact.cli import main
from arch_impact.render import render
from conftest import change, findings, git, write

TOTAL = "def total(items):\n    result = 0\n    for item in items:\n        result += item\n    return result\n"


def test_formatting_only_change_is_not_a_risk(run):
    before = {"app/util.py": "def add(a, b):\n    return a + b\n", "app/main.py": "from app.util import add\n\ndef run():\n    return add(1, 2)\n"}
    after = {**before, "app/util.py": "def add(a, b):\n    # adds\n    return  a+b\n"}
    report = run(before, after)
    assert [c.kind for c in report.changes] == ["formatting"]
    assert not [f for f in report.findings if f.severity != "info"]


def test_body_change_reaches_callers_of_callers(run):
    before = {
        "app/util.py": "def add(a, b):\n    return a + b\n",
        "app/main.py": "from app.util import add\n\ndef run():\n    return add(1, 2)\n",
        "app/cli.py": "from app.main import run\n\ndef cli():\n    print(run())\n",
    }
    report = run(before, {**before, "app/util.py": "def add(a, b):\n    return a + b + 0\n"})
    assert change(report, "add").kind == "body"
    hops = {h.id: h.hop for h in report.impacted}
    assert hops["app/main.py::run"] == 1 and hops["app/cli.py::cli"] == 2


def test_new_required_parameter_flags_only_callers_not_updated(run):
    before = {
        "app/net.py": "def fetch(url):\n    return url\n",
        "app/a.py": "from app.net import fetch\n\ndef one():\n    return fetch('x')\n",
        "app/b.py": "from app.net import fetch\n\ndef two():\n    return fetch('y')\n",
    }
    after = {**before, "app/net.py": "def fetch(url, timeout):\n    return url\n", "app/a.py": before["app/a.py"].replace("'x')", "'x', 5)")}
    report = run(before, after)
    hits = findings(report, "call-mismatch")
    assert [(f.file, f.line, f.severity) for f in hits] == [("app/b.py", 4, "breaking")]
    assert "timeout" in hits[0].message


def test_rename_leaves_a_stale_import_behind(run):
    before = {"app/util.py": TOTAL, "app/main.py": "from app.util import total\n\ndef run():\n    return total([1])\n"}
    report = run(before, {**before, "app/util.py": TOTAL.replace("def total", "def grand_total")})
    assert change(report, "grand_total").kind == "renamed"
    stale = findings(report, "stale-import")
    assert len(stale) == 1 and stale[0].file == "app/main.py" and "grand_total" in stale[0].message
    assert report.risk["level"] in ("high", "critical")


def test_move_with_imports_updated_is_not_breaking(run):
    before = {"app/util.py": TOTAL, "app/main.py": "from app.util import total\n\ndef run():\n    return total([1])\n"}
    after = {"app/util.py": "", "app/math.py": TOTAL, "app/main.py": "from app.math import total\n\ndef run():\n    return total([1])\n"}
    report = run(before, after)
    assert change(report, "total").kind == "moved"
    assert not findings(report, severity="breaking")


def test_typescript_barrel_re_export_is_followed(run):
    user = "export function getUser(id: number) {\n  return { id };\n}\n"
    before = {
        "src/lib/user.ts": user,
        "src/lib/index.ts": "export * from './user';\n",
        "src/app.ts": "import { getUser } from './lib';\n\nexport function main() {\n  return getUser(1);\n}\n",
    }
    report = run(before, {**before, "src/lib/user.ts": user.replace("{ id }", "{ id, active: true }")})
    hit = next(h for h in report.impacted if h.id == "src/app.ts::main")
    assert hit.hop == 1 and hit.confidence == "exact"


def test_python_package_re_export_is_followed(run):
    before = {
        "pkg/__init__.py": "from .core import compute\n",
        "pkg/core.py": "def compute(x):\n    return x * 2\n",
        "app.py": "from pkg import compute\n\ndef run():\n    return compute(2)\n",
    }
    report = run(before, {**before, "pkg/core.py": "def compute(x):\n    return x * 3\n"})
    assert "app.py::run" in {h.id for h in report.impacted}


def test_renamed_keyword_argument_breaks_keyword_callers(run):
    before = {
        "mail.py": "def send(to, body):\n    return to, body\n",
        "app.py": "from mail import send\n\ndef notify():\n    send(to='a', body='hi')\n",
    }
    report = run(before, {**before, "mail.py": "def send(to, message):\n    return to, message\n"})
    [hit] = findings(report, "call-mismatch")
    assert hit.severity == "breaking" and "body=" in hit.message


def test_method_call_through_self_and_typed_variable(run):
    before = {
        "shop/cart.py": "class Cart:\n    def add(self, item):\n        return item\n\n    def fill(self):\n        self.add(1)\n",
        "shop/use.py": "from shop.cart import Cart\n\ndef go():\n    c = Cart()\n    c.add(2)\n",
    }
    after = {**before, "shop/cart.py": before["shop/cart.py"].replace("def add(self, item)", "def add(self, item, qty)")}
    report = run(before, after)
    assert {(f.file, f.confidence) for f in findings(report, "call-mismatch")} == {("shop/cart.py", "exact"), ("shop/use.py", "likely")}


def test_method_on_a_new_object_and_constructor_changes(run):
    before = {
        "llm.py": "class Provider:\n    def __init__(self, live=False):\n        self.live = live\n\n    def complete(self, prompt):\n        return prompt\n",
        "tests/test_llm.py": "from llm import Provider\n\ndef test_complete():\n    assert Provider(live=True).complete('x') == 'x'\n",
        "app.py": "from llm import Provider\n\ndef make():\n    return Provider(True)\n",
    }
    after = {**before, "llm.py": before["llm.py"].replace("return prompt", "return prompt.strip()").replace("live=False", "live, region")}
    report = run(before, after)
    assert not findings(report, "untested")  # the test reaches complete() through Provider(...).complete()
    mismatched = {f.file for f in findings(report, "call-mismatch")}
    assert mismatched == {"app.py", "tests/test_llm.py"}  # both construct Provider without `region`


def test_changed_handlers_are_grouped_and_generated_files_skipped(run):
    page = "export default function {name}() {{\n  return null;\n}}\n"
    before = {
        "app/a/page.tsx": page.format(name="A"),
        "app/b/page.tsx": page.format(name="B"),
        "src/routeTree.gen.ts": "import A from '../app/a/page';\nexport const tree = [A];\n",
    }
    after = {**before, "app/a/page.tsx": page.format(name="A").replace("null", "1"), "app/b/page.tsx": page.format(name="B").replace("null", "2")}
    report = run(before, after)
    [hit] = findings(report, "endpoint-affected")
    assert hit.severity == "info" and "2 pages" in hit.message
    assert all(not h.file.endswith(".gen.ts") for h in report.impacted)


def test_fastapi_path_change_breaks_the_endpoint(run):
    api = "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/users/{id}')\ndef get_user(id: int):\n    return {'id': id}\n"
    report = run({"api.py": api}, {"api.py": api.replace("/users/{id}", "/members/{id}")})
    [hit] = findings(report, "endpoint-changed")
    assert hit.severity == "breaking" and "GET /members/{id}" in hit.message
    assert report.endpoints[0]["endpoint"] == "GET /users/{id}"


def test_express_route_removed(run):
    routes = (
        "const express = require('express');\nconst { createOrder } = require('./orders');\nconst router = express.Router();\n"
        "router.get('/health', (req, res) => res.send('ok'));\nrouter.post('/orders', createOrder);\nmodule.exports = router;\n"
    )
    before = {"routes.js": routes, "orders.js": "function createOrder(req, res) {\n  res.json({});\n}\nmodule.exports = { createOrder };\n"}
    report = run(before, {**before, "routes.js": routes.replace("router.post('/orders', createOrder);\n", "")})
    [hit] = findings(report, "endpoint-removed")
    assert "POST /orders" in hit.message and hit.severity == "breaking"


def test_fastapi_router_prefixes_compose_across_files(run):
    before = {
        "app/__init__.py": "",
        "app/users.py": "from fastapi import APIRouter\nrouter = APIRouter(prefix='/users')\n\n@router.get('/{id}')\ndef get_user(id: int):\n    return id\n\n@router.delete('/{id}')\ndef drop(id: int):\n    return id\n",
        "app/main.py": "from fastapi import FastAPI\nfrom app import users\napp = FastAPI()\napp.include_router(users.router, prefix='/api')\n",
        "tests/test_users.py": "def test_user(client):\n    assert client.get('/api/users/3').status_code == 200\n",
    }
    after = {**before, "app/users.py": before["app/users.py"].replace("@router.delete('/{id}')\ndef drop(id: int):\n    return id\n", "").replace("return id\n", "return {'id': id}\n")}
    report = run(before, after)
    [hit] = findings(report, "endpoint-removed")
    assert "DELETE /api/users/{id}" in hit.message
    assert report.tests == ["tests/test_users.py"]  # the test's URL matches the full path


def test_fastapi_computed_prefix_keeps_the_bare_path(run):
    before = {
        "users.py": "from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.get('/u')\ndef u():\n    return 1\n",
        "main.py": "from fastapi import FastAPI\nfrom users import router\nPREFIX = '/v1'\napp = FastAPI()\napp.include_router(router, prefix=PREFIX)\n",
    }
    report = run(before, {**before, "users.py": before["users.py"].replace("'/u'", "'/v'")})
    [hit] = findings(report, "endpoint-changed")
    assert "`GET /u` is now `GET /v`" in hit.message


def test_express_mounted_router_uses_the_full_path(run):
    users = "const express = require('express');\nconst router = express.Router();\nrouter.get('/:id', (req, res) => res.json({}));\nrouter.delete('/:id', (req, res) => res.end());\nmodule.exports = router;\n"
    before = {
        "users.js": users,
        "api.js": "const express = require('express');\nconst users = require('./users');\nconst api = express.Router();\napi.use('/users', users);\nmodule.exports = api;\n",
        "server.js": "const express = require('express');\nconst api = require('./api');\nconst app = express();\napp.use('/api', api);\n",
    }
    report = run(before, {**before, "users.js": users.replace("router.delete('/:id', (req, res) => res.end());\n", "")})
    [hit] = findings(report, "endpoint-removed")
    assert "DELETE /api/users/:id" in hit.message


def test_nestjs_controller_routes(run):
    ctrl = (
        "import { Controller, Get, Post, Param } from '@nestjs/common';\n\n@Controller('users')\nexport class UsersController {\n"
        "  @Get(':id')\n  find(@Param('id') id: string) {\n    return id;\n  }\n\n  @Post()\n  create() {\n    return 1;\n  }\n}\n"
    )
    report = run({"users.controller.ts": ctrl}, {"users.controller.ts": ctrl.replace("@Get(':id')", "@Get('by-id/:id')")})
    [hit] = findings(report, "endpoint-changed")
    assert "`GET /users/:id` is now `GET /users/by-id/:id`" in hit.message
    assert not findings(report, "endpoint-removed")  # POST /users is unchanged


def test_django_urls_with_include(run):
    before = {
        "mysite/__init__.py": "",
        "mysite/urls.py": "from django.urls import include, path\n\nurlpatterns = [\n    path('api/', include('shop.urls')),\n]\n",
        "shop/__init__.py": "",
        "shop/views.py": "def item_list(request):\n    return 1\n\n\ndef item_detail(request, pk):\n    return pk\n",
        "shop/urls.py": "from django.urls import path, re_path\nfrom . import views\n\nurlpatterns = [\n    path('items/', views.item_list),\n    re_path(r'^items/(?P<pk>[0-9]+)/$', views.item_detail),\n]\n",
    }
    after = {**before, "shop/urls.py": before["shop/urls.py"].replace("path('items/', views.item_list),\n", "")}
    report = run(before, after)
    [hit] = findings(report, "endpoint-removed")
    assert "`ANY /api/items/` was removed" in hit.message
    report = run(before, {**before, "shop/views.py": before["shop/views.py"].replace("return 1", "return 2")})
    assert any(e["endpoint"] == "ANY /api/items/" and e["status"] == "affected" for e in report.endpoints)


def test_nextjs_route_handler_reached_through_a_helper(run):
    before = {
        "tsconfig.json": '{\n  // Next.js default\n  "compilerOptions": { "paths": { "@/*": ["./*"] }, },\n}\n',
        "lib/users.ts": "export async function listUsers() {\n  return [];\n}\n",
        "app/api/users/route.ts": "import { listUsers } from '@/lib/users';\n\nexport async function GET() {\n  return Response.json(await listUsers());\n}\n",
    }
    report = run(before, {**before, "lib/users.ts": "export async function listUsers() {\n  return [{ id: 1 }];\n}\n"})
    [hit] = findings(report, "endpoint-affected")
    assert "GET /api/users" in hit.message
    assert {"endpoint": "GET /api/users", "status": "affected"}.items() <= report.endpoints[0].items()


def test_name_only_matches_are_hidden_unless_asked(run):
    before = {
        "models.py": "class User:\n    def save(self):\n        return 1\n\n\nclass Order:\n    def save(self):\n        return 2\n",
        "service.py": "def store(thing):\n    thing.save()\n",
    }
    after = {**before, "models.py": before["models.py"].replace("return 1", "return 10")}
    assert "service.py::store" not in {h.id for h in run(before, after).impacted}
    reached = {h.id: h for h in run(before, after, include_possible=True).impacted}
    assert reached["service.py::store"].confidence == "possible"


def test_syntax_errors_degrade_instead_of_crashing(run):
    before = {"a.py": "def f():\n    return 1\n"}
    report = run(before, {"a.py": "def f(:\n    return 1\n"})
    assert any("could not fully parse" in w for w in report.warnings)


def test_tests_that_reach_a_change_are_listed_and_untested_code_is_noted(run):
    before = {
        "calc.py": "def double(x):\n    return x * 2\n\ndef triple(x):\n    return x * 3\n",
        "tests/test_calc.py": "from calc import double\n\ndef test_double():\n    assert double(2) == 4\n",
    }
    after = {**before, "calc.py": "def double(x):\n    return x + x\n\ndef triple(x):\n    return x + x + x\n"}
    report = run(before, after)
    assert report.tests == ["tests/test_calc.py"]
    [note] = findings(report, "untested")
    assert "triple" in note.message and "double" not in note.message


def test_api_test_reaches_its_endpoint_over_http(run):
    before = {
        "api.py": "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/items/{id}')\ndef item(id: int):\n    return {'id': id}\n",
        "tests/test_api.py": "from api import app\n\ndef test_item(client):\n    assert client.get('/items/3').status_code == 200\n",
    }
    report = run(before, {**before, "api.py": before["api.py"].replace("{'id': id}", "{'id': id, 'v': 2}")})
    assert report.tests == ["tests/test_api.py"]


def test_docs_and_config_changes_are_noted(run):
    before = {"lib.py": TOTAL, "README.md": "Call `total(items)` to add things up.\n", "pyproject.toml": "[project]\nname = 'x'\n"}
    after = {**before, "lib.py": TOTAL.replace("def total(items)", "def total(items, start)"), "pyproject.toml": "[project]\nname = 'y'\n"}
    report = run(before, after)
    assert findings(report, "stale-doc", file="README.md")
    assert findings(report, "config-changed")


def test_removing_a_public_export_of_a_library(run):
    before = {"package.json": '{"name": "lib"}', "src/index.ts": "export function parse(s: string) {\n  return s.trim();\n}\n\nexport const v = 1;\n"}
    report = run(before, {**before, "src/index.ts": "export const v = 1;\n"})
    [hit] = findings(report, "public-api")
    assert hit.severity == "risky" and "parse" in hit.message


def test_first_dependency_between_areas_is_noted(run):
    before = {
        "app/auth/session.py": "def current_user():\n    return None\n",
        "app/billing/invoice.py": "def make():\n    return 1\n",
    }
    after = {**before, "app/billing/invoice.py": "from app.auth.session import current_user\n\ndef make():\n    return current_user()\n"}
    [note] = findings(run(before, after), "new-dependency")
    assert "app/billing" in note.message and "app/auth" in note.message


def test_working_tree_mode_includes_uncommitted_and_untracked_files(repo):
    root = repo({"app/util.py": TOTAL, "app/main.py": "from app.util import total\n\ndef run():\n    return total([1])\n"})
    write(root, {"app/util.py": TOTAL.replace("def total", "def grand_total"), "app/main.py": "from app.util import total\n\ndef run():\n    return total([1])\n", "app/new.py": "from app.util import total\n"})
    report = analyze(str(root), base="HEAD")
    assert {f.file for f in findings(report, "stale-import")} == {"app/main.py", "app/new.py"}


def test_same_commit_finds_nothing(repo):
    root = repo({"a.py": TOTAL})
    report = analyze(str(root), base="HEAD", head="HEAD")
    assert report.changes == [] and report.findings == []


def test_renderers_and_cli(run, repo, tmp_path):
    before = {"app/util.py": TOTAL, "app/main.py": "from app.util import total\n\ndef run():\n    return total([1])\n"}
    report = run(before, {**before, "app/util.py": TOTAL.replace("def total", "def grand_total")})
    md = render(report, "md")
    assert md.startswith("<!-- arch-impact -->") and "```mermaid" in md and len(md) < 65_536
    assert json.loads(render(report, "json"))["schema_version"] == 1
    assert "BREAKING" in render(report, "text")
    assert asdict(report)["risk"]["score"] >= 51
    removed = run(before, {**before, "app/util.py": "def other():\n    return 0\n"})  # a removed symbol is drawn as a ghost
    assert "total (gone)" in render(removed, "md") and "breaks" in render(removed, "mermaid")

    root = repo(before)
    write(root, {**before, "app/util.py": TOTAL.replace("def total", "def grand_total")})
    git(root, "add", "-A")
    git(root, "commit", "-qm", "rename")
    out = tmp_path / "report.json"
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--format", "json", "--out", str(out)]) == 0
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--fail-on", "breaking", "--out", str(out)]) == 1
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--fail-on-risk", "high", "--out", str(out)]) == 1
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--fail-on-risk", "critical", "--out", str(out)]) == 0
    assert main(["impact", "app/util.py::grand_total", "--repo", str(root), "--out", str(out)]) == 0
    assert main(["diff", "--repo", str(tmp_path / "nowhere")]) == 2
