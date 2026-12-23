"""Optional settings: `[tool.arch-impact]` in pyproject.toml, or the top level of `.arch-impact.toml`.

Globs use fnmatch, so `*` also crosses folders: `src/legacy/*` covers everything below src/legacy.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

LEVELS = ("low", "medium", "high", "critical")
FAIL_ON = ("never", "risky", "breaking")


class ConfigError(ValueError):
    pass


@dataclass
class Config:
    include: list[str] = field(default_factory=list)  # analyse only these paths (empty = all)
    exclude: list[str] = field(default_factory=list)  # never analyse these
    areas: dict[str, list[str]] = field(default_factory=dict)  # area name -> globs; beats the folder rule
    entry_points: list[str] = field(default_factory=list)  # files whose exports count as public API
    ignore: list[str] = field(default_factory=list)  # "rule" or "rule:glob" findings to drop
    fail_on: str | None = None
    fail_on_risk: str | None = None
    depth: int | None = None
    huge_pr: int = 400  # changed symbols above which the walk is cut to 2 hops
    forbid: list[tuple[str, str]] = field(default_factory=list)  # (from area glob, to area glob) imports must not cross
    spec_tools: bool = True  # run oasdiff / buf / graphql-inspector on changed spec files when installed
    scip: str | None = None  # SCIP index, relative to the repo root (default: index.scip when present)

    def wanted(self, path: str) -> bool:
        if self.include and not any(fnmatchcase(path, g) for g in self.include):
            return False
        return not any(fnmatchcase(path, g) for g in self.exclude)

    def ignored(self, rule: str, path: str) -> bool:
        for entry in self.ignore:
            name, _, glob = entry.partition(":")
            if name in (rule, "*") and (not glob or fnmatchcase(path, glob)):
                return True
        return False

    def entry_point(self, path: str) -> bool:
        return any(fnmatchcase(path, g) for g in self.entry_points)


def load(root: Path) -> Config:
    """Settings from `.arch-impact.toml`, else from pyproject.toml, else the defaults."""
    own, pyproject = root / ".arch-impact.toml", root / "pyproject.toml"
    if own.is_file():
        return parse(_read(own), own.name)
    if pyproject.is_file():
        return parse(_read(pyproject).get("tool", {}).get("arch-impact", {}), "pyproject.toml [tool.arch-impact]")
    return Config()


def _read(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{path.name}: {error}") from error


def parse(table: dict, where: str) -> Config:
    """Checks every key, since the file may come from the pull request under review."""
    cfg = Config()
    for key, value in table.items():
        name = key.replace("-", "_")
        if name in ("include", "exclude", "entry_points", "ignore"):
            setattr(cfg, name, _strings(value, f"{where}: {key}"))
        elif name == "areas":
            if not isinstance(value, dict):
                raise ConfigError(f"{where}: areas must be a table of area = [globs]")
            cfg.areas = {str(area): _strings(globs, f"{where}: areas.{area}") for area, globs in value.items()}
        elif name == "fail_on":
            cfg.fail_on = _choice(value, FAIL_ON, f"{where}: {key}")
        elif name == "fail_on_risk":
            cfg.fail_on_risk = _choice(value, LEVELS, f"{where}: {key}")
        elif name == "forbid":
            cfg.forbid = [_rule(rule, f"{where}: {key}") for rule in _strings(value, f"{where}: {key}")]
        elif name == "spec_tools":
            if not isinstance(value, bool):
                raise ConfigError(f"{where}: {key} must be true or false")
            cfg.spec_tools = value
        elif name == "scip":
            if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts:
                raise ConfigError(f"{where}: {key} must be a path inside the repository")
            cfg.scip = value
        elif name in ("depth", "huge_pr"):
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ConfigError(f"{where}: {key} must be a whole number above 0")
            setattr(cfg, name, value)
        else:
            raise ConfigError(f"{where}: unknown setting {key!r}")
    return cfg


def _strings(value, where: str) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{where} must be a list of strings")
    return value


def _rule(rule: str, where: str) -> tuple[str, str]:
    source, arrow, dest = (part.strip() for part in rule.partition("->"))
    if not (arrow and source and dest):
        raise ConfigError(f"{where}: {rule!r} must look like \"from-area -> to-area\"")
    return source, dest


def _choice(value, choices: tuple[str, ...], where: str) -> str:
    if value not in choices:
        raise ConfigError(f"{where} must be one of {', '.join(choices)}")
    return value
