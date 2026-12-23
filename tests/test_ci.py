"""Phase 2: config, CODEOWNERS, the parse cache, saved-report rendering and GitHub annotations."""

from __future__ import annotations

import json
import re

import pytest

from arch_impact import cache as cache_module
from arch_impact.analyze import analyze
from arch_impact.cli import main
from arch_impact.config import ConfigError, parse
from arch_impact.model import Finding, report_from_dict
from arch_impact.owners import owners_of, to_regex
from arch_impact.render import render
from arch_impact.render.github import render as annotations
from conftest import findings, git, write

TOTAL = "def total(items):\n    return sum(items)\n"
BEFORE = {
    "app/util.py": TOTAL,
    "app/main.py": "from app.util import total\n\ndef run():\n    return total([1])\n",
    "web/view.py": "from app.main import run\n\ndef page():\n    return run()\n",
}
RENAMED = {**BEFORE, "app/util.py": TOTAL.replace("def total", "def grand_total")}


def commit(root, files):
    write(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-qm", "change")


def test_config_is_checked():
    cfg = parse({"exclude": "legacy/*", "fail-on": "breaking", "areas": {"core": ["app/*"]}, "huge-pr": 50}, "t")
    assert cfg.exclude == ["legacy/*"] and cfg.fail_on == "breaking" and cfg.huge_pr == 50
    for bad in ({"typo": 1}, {"fail-on": "sometimes"}, {"depth": 0}, {"depth": True}, {"ignore": [1]}, {"areas": ["x"]}):
        with pytest.raises(ConfigError):
            parse(bad, "t")
    assert parse({"ignore": ["stale-import:app/*"]}, "t").ignored("stale-import", "app/main.py")
    assert not parse({"ignore": ["stale-import:web/*"]}, "t").ignored("stale-import", "app/main.py")


def test_config_drives_areas_ignore_and_exclude(repo):
    root = repo({**BEFORE, ".arch-impact.toml": 'areas = { core = ["app/*"], ui = ["web/*"] }\n'})
    commit(root, {**RENAMED, ".arch-impact.toml": 'areas = { core = ["app/*"], ui = ["web/*"] }\n'})
    report = analyze(str(root), base="HEAD~1", head="HEAD")
    assert {a["area"] for a in report.areas} >= {"core", "ui"}
    assert findings(report, "stale-import")

    toml = 'ignore = ["stale-import"]\nexclude = ["web/*"]\n'
    root = repo({**BEFORE, ".arch-impact.toml": toml})
    commit(root, {**RENAMED, ".arch-impact.toml": toml})
    report = analyze(str(root), base="HEAD~1", head="HEAD")
    assert not findings(report, "stale-import")
    assert not any(h.file.startswith("web/") for h in report.impacted)


def test_cli_takes_fail_on_from_pyproject(repo, capsys):
    toml = '[tool.arch-impact]\nfail-on = "breaking"\n'
    root = repo({**BEFORE, "pyproject.toml": toml})
    commit(root, {**RENAMED, "pyproject.toml": toml})
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD"]) == 1
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD", "--fail-on", "never"]) == 0
    commit(root, {**RENAMED, "pyproject.toml": '[tool.arch-impact]\nfail-on = "always"\n'})
    assert main(["diff", "--repo", str(root), "--base", "HEAD~1", "--head", "HEAD"]) == 2
    assert "fail-on must be one of" in capsys.readouterr().err


def test_codeowners_patterns():
    rules = [(re.compile(to_regex(p)), o) for p, o in (
        ("*", ["@all"]), ("*.js", ["@js"]), ("/docs/*", ["@docs"]), ("apps/", ["@apps"]), ("**/logs", ["@logs"]), ("/build/", []),
    )]
    assert owners_of(rules, "src/x.py") == ["@all"]
    assert owners_of(rules, "src/deep/x.js") == ["@js"]
    assert owners_of(rules, "docs/a.md") == ["@docs"] and owners_of(rules, "docs/sub/a.md") == ["@all"]  # docs/* is not recursive
    assert owners_of(rules, "x/apps/y.py") == ["@apps"]
    assert owners_of(rules, "a/b/logs/1.txt") == ["@logs"]
    assert owners_of(rules, "build/out.py") == []  # explicitly unowned


def test_report_lists_owners_of_impacted_code(repo):
    owners = "app/ @core-team\nweb/ @web-team\n"
    root = repo({**BEFORE, ".github/CODEOWNERS": owners})
    commit(root, {**BEFORE, ".github/CODEOWNERS": owners, "app/util.py": TOTAL.replace("sum(items)", "sum(items) + 0")})
    report = analyze(str(root), base="HEAD~1", head="HEAD")
    rows = {o["owner"]: o for o in report.owners}
    assert rows["@core-team"]["changed"] == 1 and rows["@web-team"]["impacted"] == 1
    assert "@web-team" in render(report, "md")


def test_cache_skips_parsing_and_parallel_parse_agrees(repo, tmp_path, monkeypatch):
    root = repo(BEFORE)
    commit(root, RENAMED)
    folder = tmp_path / "cache"
    first = analyze(str(root), base="HEAD~1", head="HEAD", cache_dir=str(folder))
    assert list(folder.glob("facts-*.pickle"))

    calls = []
    real = cache_module.extract
    monkeypatch.setattr(cache_module, "extract", lambda *a, **k: calls.append(a[0]) or real(*a, **k))
    again = analyze(str(root), base="HEAD~1", head="HEAD", cache_dir=str(folder))
    assert calls == [] and again.findings == first.findings

    monkeypatch.setattr(cache_module, "PARALLEL_FROM", 1)  # worker processes, no cache
    parallel = analyze(str(root), base="HEAD~1", head="HEAD")
    assert parallel.findings == first.findings and parallel.changes == first.changes


def test_saved_report_renders_the_same(run, tmp_path):
    report = run(BEFORE, RENAMED)
    saved = tmp_path / "r.json"
    saved.write_text(render(report, "json"), encoding="utf-8")
    loaded = report_from_dict(json.loads(saved.read_text(encoding="utf-8")))
    assert render(loaded, "md") == render(report, "md")
    assert main(["render", str(saved), "--format", "text", "--out", str(tmp_path / "r.txt")]) == 0
    assert "BREAKING (1)" in (tmp_path / "r.txt").read_text(encoding="utf-8")
    (tmp_path / "bad.json").write_text('{"schema_version": 99}', encoding="utf-8")
    assert main(["render", str(tmp_path / "bad.json")]) == 2


def test_annotations_cannot_inject_commands(run):
    report = run(BEFORE, RENAMED)
    report.findings.append(Finding("risky", "x", "evil\n::error::fake 100%", "a,b:c.py", 0))
    lines = annotations(report).splitlines()
    assert lines[0].startswith("::error file=app/main.py,line=")
    assert lines[-1] == "::warning file=a%2Cb%3Ac.py,line=1,title=arch-impact x::evil%0A::error::fake 100%25"
