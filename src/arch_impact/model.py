"""The plain data the pipeline passes around.

Facts (FileFacts, Symbol, ...) describe one parsed file and stay in memory.
The report types (Change, Finding, Hit, Report) are what renderers and the JSON output see.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase

CONFIDENCE = ("exact", "likely", "possible")  # strongest first
SCHEMA_VERSION = 1
AREAS: list[tuple[str, str]] = []  # (area, glob) from the config; analyze() sets it for each run


@dataclass
class Param:
    name: str
    kind: str = "normal"  # normal | positional_only | keyword_only | var_positional | var_keyword
    default: bool = False  # has a default value or is optional
    annotation: str = ""


@dataclass
class Call:
    name: str  # `f` in f(...) and in obj.f(...)
    receiver: str  # "" for f(...); "self", "utils", "a.b" for obj.f(...); "?" when too complex to name
    line: int
    positional: int  # positional arguments passed
    keywords: list[str]  # keyword arguments passed (Python)
    splat: bool  # *args, **kwargs or ...spread: the argument count is unknown


@dataclass
class Symbol:
    qualname: str  # "f", "Cls", "Cls.method", "outer.inner", "<module>", "GET /users" (inline route handler)
    kind: str  # module | function | method | class | variable | type | handler
    line: int
    end_line: int
    params: list[Param] = field(default_factory=list)
    returns: str = ""
    bases: str = ""  # classes: what they extend
    supers: list[str] = field(default_factory=list)  # classes: names of what they extend or implement (`Base`, `mod.Base`)
    fields: list[Param] = field(default_factory=list)  # classes and types: declared fields; default = optional
    decorators: list[str] = field(default_factory=list)
    exported: bool = False
    names: dict[str, int] = field(default_factory=dict)  # bare name used -> first line
    attrs: dict[tuple[str, str], int] = field(default_factory=dict)  # (receiver, attribute) used -> first line
    calls: list[Call] = field(default_factory=list)
    local_types: dict[str, str] = field(default_factory=dict)  # variable -> class it holds (x = Foo())
    requests: list[tuple[str, str, int]] = field(default_factory=list)  # tests: (method, url, line) sent
    body_hash: str = ""  # own code without comments or layout; set for changed files only
    text_hash: str = ""  # own code exactly as written
    tokens: list[str] = field(default_factory=list)  # own code tokens, to match renamed code


@dataclass
class Import:
    module: str  # as written: "./utils", "pkg.mod", ".x", "react"
    name: str  # imported name; "" = the module itself; "*" = everything; "default"
    alias: str  # local name it is bound to ("" when nothing is bound)
    line: int
    reexport: bool = False  # `export ... from`: also exported from this file, as `alias`
    scope: str = "<module>"  # qualname of the symbol the import statement sits in


@dataclass
class Route:
    method: str  # GET, POST, ..., ANY, WS, PAGE
    path: str
    handler: str  # qualname of the handler symbol in the same file
    line: int
    framework: str
    router: str = ""  # module-level name the route is registered on (router, app, urlpatterns); "" = path is complete


@dataclass
class Mount:
    """`app.include_router(r, prefix="/api")`, `app.use('/api', r)`, `path('api/', include('x.urls'))`:
    routes on `child` are served under `prefix`, after the parent's own prefixes. parent "" = child's own prefix."""

    parent: str  # name in this file
    prefix: str
    child: str  # name or dotted name in this file; with `module`, a name inside that module
    line: int
    module: str = ""  # import spec of the module holding `child` (Django include)


@dataclass
class FileFacts:
    path: str
    lang: str  # python | typescript | tsx | javascript
    symbols: dict[str, Symbol]
    imports: list[Import] = field(default_factory=list)
    exports: dict[str, str] = field(default_factory=dict)  # TS/JS: exported name -> local name
    routes: list[Route] = field(default_factory=list)
    mounts: list[Mount] = field(default_factory=list)
    is_test: bool = False
    error: bool = False  # Tree-sitter hit syntax it could not parse; facts may be partial


@dataclass
class Change:
    kind: str  # added | removed | renamed | moved | signature | body | formatting
    id: str  # "path::qualname" in head (in base for removed symbols)
    symbol_kind: str
    file: str
    line: int
    exported: bool
    old_id: str = ""  # renamed / moved: where it was before
    before: str = ""  # signature before, when the signature changed
    after: str = ""  # signature after, when the signature changed
    note: str = ""  # e.g. "no longer exported", "decorators changed"
    body_changed: bool = False
    calls_added: list[str] = field(default_factory=list)
    calls_removed: list[str] = field(default_factory=list)


@dataclass
class Finding:
    severity: str  # breaking | risky | info
    rule: str
    message: str
    file: str
    line: int
    change: str = ""  # id of the change this finding comes from
    confidence: str = "exact"
    path: list[str] = field(default_factory=list)  # node ids from the change to here


@dataclass
class Hit:
    """A node the impact walk reached."""

    id: str
    kind: str  # symbol kind, or "endpoint"
    file: str
    line: int
    hop: int  # 0 = changed itself
    confidence: str  # strength of the weakest link on its strongest path
    via: str  # the node before it on that path ("" for changed symbols)
    reason: str  # how it depends on `via`: calls, uses, imports, handles, contains, requests, overrides
    area: str
    test: bool
    updated: bool  # its file is part of this change set
    at: int = 0  # the line in `file` where it uses `via` (0 for changed symbols)


@dataclass
class Report:
    schema_version: int
    base: str
    head: str
    merge_base: str
    risk: dict
    changes: list[Change]
    findings: list[Finding]
    impacted: list[Hit]
    endpoints: list[dict]
    areas: list[dict]
    tests: list[str]
    languages: dict[str, int]
    warnings: list[str]
    stats: dict
    owners: list[dict] = field(default_factory=list)  # CODEOWNERS of changed and impacted files


def report_from_dict(data: dict) -> Report:
    """A Report back from its JSON form, e.g. to render a saved report in another format."""
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported report schema {data.get('schema_version')!r}; expected {SCHEMA_VERSION}")
    return Report(**{
        **data,
        "changes": [Change(**c) for c in data["changes"]],
        "findings": [Finding(**f) for f in data["findings"]],
        "impacted": [Hit(**h) for h in data["impacted"]],
    })


def node_id(path: str, qualname: str) -> str:
    return f"{path}::{qualname}"


def split_id(nid: str) -> tuple[str, str]:
    path, _, qualname = nid.partition("::")
    return path, qualname


def endpoint_id(route: Route) -> str:
    return f"endpoint::{route.method} {route.path}"


def label(nid: str) -> str:
    """What a person calls a node: `Cls.method`, `GET /users`, `api.py (top level)`."""
    path, qualname = split_id(nid)
    return f"{path.rsplit('/', 1)[-1]} (top level)" if qualname == "<module>" else qualname


def area(path: str) -> str:
    """The part of the codebase a file belongs to: the first configured area whose glob matches, else its
    first two folders, ignoring a leading src/."""
    for name, glob in AREAS:
        if fnmatchcase(path, glob):
            return name
    parts = path.split("/")[:-1]
    if parts and parts[0] == "src":
        parts = parts[1:]
    return "/".join(parts[:2]) or "(root)"
