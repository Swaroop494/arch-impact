"""Phase 4: forbidden dependencies, new import cycles, and spec files checked by their own tools."""

from __future__ import annotations

import sys

import pytest

from arch_impact import specs
from arch_impact.cli import main
from arch_impact.config import ConfigError, parse
from conftest import findings, git, write

STORE = "def get():\n    return 1\n"


def test_forbid_is_checked():
    assert parse({"forbid": ["ui -> db", " billing->internal/* "]}, "t").forbid == [("ui", "db"), ("billing", "internal/*")]
    assert parse({"spec-tools": False}, "t").spec_tools is False
    for bad in ({"forbid": ["ui db"]}, {"forbid": ["-> db"]}, {"forbid": [1]}, {"spec-tools": "no"}):
        with pytest.raises(ConfigError):
            parse(bad, "t")


def test_forbidden_dependency_flags_only_new_imports(run, repo):
    toml = 'forbid = ["ui -> db"]\n'
    before = {
        ".arch-impact.toml": toml,
        "db/store.py": STORE,
        "ui/old.py": "from db.store import get\n\ndef show():\n    return get()\n",
        "ui/view.py": "def page():\n    return 0\n",
        "core/x.py": "def f():\n    return 0\n",
    }
    after = {
        **before,
        "ui/old.py": before["ui/old.py"].replace("get()", "get() + 1"),  # already imported db: not new
        "ui/view.py": "from db.store import get\n\ndef page():\n    return get()\n",
        "core/x.py": "from db.store import get\n\ndef f():\n    return get()\n",  # core -> db is allowed
    }
    report = run(before, after)
    assert [(f.file, f.line, f.severity) for f in findings(report, "forbidden-dependency")] == [("ui/view.py", 1, "breaking")]

    root = repo(before)
    write(root, after)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "after")
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--fail-on", "breaking"]) == 1
    write(root, {**after, ".arch-impact.toml": toml + 'ignore = ["forbidden-dependency"]\n'})
    git(root, "commit", "-qam", "ignore")
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--fail-on", "breaking"]) == 0


def test_new_import_cycle_is_reported_but_old_ones_are_not(run):
    before = {
        "app/a.py": "from app.b import two\n\ndef one():\n    return two()\n",
        "app/b.py": "def two():\n    return 2\n",
        "app/c.py": "from app.d import four\n\ndef three():\n    return four()\n",
        "app/d.py": "from app.g import seven\n\ndef four():\n    return 4\n",
        "app/g.py": "from app.c import three\n\ndef seven():\n    return 7\n",
        "app/e.py": "def five():\n    return 5\n",
        "app/f.py": "from app.e import five\n\ndef six():\n    return five()\n",
    }
    after = {
        **before,
        "app/b.py": "from app.a import one\n\ndef two():\n    return 2\n",
        "app/c.py": "from app.d import four\nfrom app.g import seven\n\ndef three():\n    return four()\n",  # c -> d -> g -> c was already a cycle
        "app/e.py": "def five():\n    from app.f import six\n    return 5\n",  # a lazy import doesn't count
    }
    [cycle] = findings(run(before, after), "new-cycle")
    assert cycle.file == "app/b.py" and cycle.severity == "risky"
    assert "app/b.py → app/a.py → app/b.py" in cycle.message


OPENAPI = "openapi: 3.0.0\ninfo:\n  title: x\npaths:\n  /users:\n    get: {}\n"
SPECS_BEFORE = {
    "api/openapi.yaml": OPENAPI,
    "proto/user.proto": 'syntax = "proto3";\nmessage User { string name = 1; }\n',
    "schema.graphql": "type Query { user: String }\n",
    "data.json": '{"name": "not a spec"}\n',
}
SPECS_AFTER = {
    "api/openapi.yaml": OPENAPI.replace("/users", "/people"),
    "proto/user.proto": 'syntax = "proto3";\nmessage User { }\n',
    "schema.graphql": "type Query { person: String }\n",
    "data.json": '{"name": "still not a spec"}\n',
}
FAKE = r'''
import json, os, sys
sys.stdout.reconfigure(encoding='utf-8')  # the real tools print UTF-8
args = sys.argv[1:]
files = [a for a in args if os.path.exists(a)]
assert len(files) == 2, args  # the old and new versions were written out
if args[0] == "diff":
    print("Detected the following changes (2) between schemas:\n")
    print("\x1b[31m✖\x1b[0m  Field 'user' was removed from object type 'Query'")
    print("✔  Field 'person' was added to object type 'Query'")
    print("✖ Detected 1 breaking change")
    sys.exit(1)
if "--against" in args:
    print(json.dumps({"path": "user.proto", "start_line": 2, "type": "FIELD_NO_DELETE", "message": 'Previously present field "1" with name "name" on message "User" was deleted.'}))
    sys.exit(100)
print(json.dumps([
    {"id": "api-path-removed-without-deprecation", "text": "api path removed without deprecation", "level": 3, "operation": "GET", "path": "/users"},
    {"id": "api-path-sunset-parse", "text": "a warning", "level": 2, "operation": "GET", "path": "/users", "revisionSource": {"line": 5}},
]))
'''


def test_spec_files_without_their_tools_get_a_note(run, monkeypatch):
    monkeypatch.setattr(specs, "find_tool", lambda name: None)
    notes = findings(run(SPECS_BEFORE, SPECS_AFTER), "spec-unchecked")
    assert {(f.file, f.message.split("`")[1]) for f in notes} == {
        ("api/openapi.yaml", "oasdiff"), ("proto/user.proto", "buf"), ("schema.graphql", "graphql-inspector"),
    }
    off = {**SPECS_BEFORE, ".arch-impact.toml": "spec-tools = false\n"}
    report = run(off, {**SPECS_AFTER, ".arch-impact.toml": "spec-tools = false\n"})
    assert not findings(report, "spec-unchecked") and not findings(report, "spec-change")


def test_spec_tool_output_becomes_findings(run, monkeypatch, tmp_path):
    fake = tmp_path / "fake_tool.py"
    fake.write_text(FAKE, encoding="utf-8")
    calls = []
    monkeypatch.setattr(specs, "find_tool", lambda name: calls.append(name) or [sys.executable, str(fake)])
    report = run(SPECS_BEFORE, SPECS_AFTER)
    assert sorted(calls) == ["buf", "graphql-inspector", "oasdiff"]
    got = sorted((f.file, f.severity, f.line) for f in findings(report, "spec-change"))
    assert got == [
        ("api/openapi.yaml", "breaking", 1), ("api/openapi.yaml", "info", 5),
        ("proto/user.proto", "breaking", 2),
        ("schema.graphql", "breaking", 1), ("schema.graphql", "info", 1),
    ]
    assert any("GET /users: api path removed" in f.message for f in findings(report, "spec-change"))
    assert not findings(report, "spec-unchecked")


def test_a_failing_spec_tool_is_a_note_not_a_crash(run, monkeypatch, tmp_path):
    fake = tmp_path / "broken.py"
    fake.write_text("import sys\nsys.stderr.write('boom\\n')\nsys.exit(2)\n", encoding="utf-8")
    monkeypatch.setattr(specs, "find_tool", lambda name: [sys.executable, str(fake)])
    report = run({"schema.graphql": SPECS_BEFORE["schema.graphql"]}, {"schema.graphql": SPECS_AFTER["schema.graphql"]})
    [note] = findings(report, "spec-unchecked")
    assert "boom" in note.message
