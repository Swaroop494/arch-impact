"""Find the file an import points to, and what a name means inside a file (following re-exports).

Python: relative imports, source roots (repo root, src/, the parent of each top-level package),
package __init__ re-exports, and sibling modules of scripts.
TypeScript / JavaScript: relative paths, index files, `.js` written for `.ts`, tsconfig `paths` and
`baseUrl` (nearest tsconfig, following `extends` to files or packages in the repo, and its project
`references`), `outDir` mapped back to `rootDir`, and packages of the same monorepo with their
package.json `exports` and `imports` maps.
.vue and .svelte files are imported like scripts.
Go: import paths under the module path of a go.mod; a package is a folder, so names are looked up in
all of its files. Java: dotted names under source roots (repo root, src/, src/*/java/); classes of the
same package (folder) need no import.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import defaultdict
from dataclasses import replace

from .model import FileFacts, Import, node_id, split_id

SCRIPT_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
ASSET = re.compile(
    r"\.(css|scss|sass|less|styl|svg|png|jpe?g|gif|webp|avif|ico|bmp|json|md|mdx|html?|txt|ya?ml|woff2?|ttf|otf|eot"
    r"|mp[34]|wav|webm|wasm|glsl|vert|frag)(\?.*)?$"
)
CONDITIONS = ("types", "import", "module", "default", "require")  # package.json export conditions, most wanted first
CONFIG = re.compile(r"(^|/)(tsconfig[^/]*\.json|jsconfig[^/]*\.json|package\.json|go\.mod)$")
COMPONENTS = (".vue", ".svelte")
JAVA_ROOT = re.compile(r"^(.*/)?src/[^/]+/java/")


def is_config(path: str) -> bool:
    return bool(CONFIG.search(path))


def parse_jsonc(data: bytes) -> dict:
    """tsconfig-style JSON: comments and trailing commas are allowed."""
    raw = data.decode("utf-8-sig", errors="replace")
    raw = re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', lambda m: m.group(0) if m.group(0)[0] == '"' else "", raw, flags=re.S)
    # shortcut: this also edits a string that contains ",}" or ",]"; real tsconfig files don't.
    raw = re.sub(r",(\s*[}\]])", r"\1", raw)
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def match_pattern(pattern: str, spec: str) -> str | None:
    """Match a tsconfig `paths` key: returns what `*` stands for ("" for exact keys), or None."""
    if "*" not in pattern:
        return "" if pattern == spec else None
    prefix, suffix = pattern.split("*", 1)
    if spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix) + len(suffix):
        return spec[len(prefix) : len(spec) - len(suffix)]
    return None


def ancestors(folder: str):
    """The folder, then each folder above it, ending with the repo root ""."""
    while True:
        yield folder
        if not folder:
            return
        folder = posixpath.dirname(folder)


def export_targets(value) -> list[str]:
    """The paths a package.json `exports`/`imports` entry can point to, best condition first."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [t for v in value for t in export_targets(v)]
    if isinstance(value, dict):
        keys = sorted(value, key=lambda k: CONDITIONS.index(k) if k in CONDITIONS else len(CONDITIONS))
        return [t for k in keys for t in export_targets(value[k])]
    return []


def python_modules(files: set[str]) -> dict[str, str]:
    """Dotted module name -> file, for every source root we can find."""
    roots = {""}
    for f in files:
        if not f.endswith(".py"):
            continue
        parts = f.split("/")
        if parts[0] == "src":
            roots.add("src")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) + "/__init__.py" in files:  # the folder above the top-most package
                roots.add("/".join(parts[: i - 1]))
                break
    index: dict[str, str] = {}
    for f in sorted(files):
        if not f.endswith(".py"):
            continue
        for root in sorted(roots, key=len, reverse=True):
            if root and not f.startswith(root + "/"):
                continue
            module = f[len(root) + 1 if root else 0 : -3].replace("/", ".")
            module = module.removesuffix(".__init__")
            if module and module != "__init__":
                index.setdefault(module, f)
    return index


class Resolver:
    def __init__(self, files: set[str], facts: dict[str, FileFacts], configs: dict[str, bytes]):
        self.files, self.facts = files, facts
        self.py_index = python_modules(files)
        self.json = {path: parse_jsonc(data) for path, data in configs.items() if not path.endswith("go.mod")}
        self.go_modules = {
            posixpath.dirname(path): m.group(1).decode()
            for path, data in configs.items()
            if path.endswith("go.mod") and (m := re.search(rb"^module\s+\"?([^\s\"]+)", data, re.M))
        }
        self.java_roots = {"", "src"} | {m.group(0).rstrip("/") for f in files if f.endswith(".java") and (m := JAVA_ROOT.match(f))}
        self.folders: dict[str, list[str]] = {}  # Go / Java folder -> its code files
        self.packages_index: dict[tuple[str, str], str] = {}  # (folder, top-level name) -> node id, for Go / Java
        for path in sorted(files):
            if path.endswith((".go", ".java")):
                self.folders.setdefault(posixpath.dirname(path), []).append(path)
        for path, f in sorted(facts.items()):
            if f.lang in ("go", "java"):
                for q in f.symbols:
                    if "." not in q and q != "<module>":
                        self.packages_index.setdefault((posixpath.dirname(path), q), node_id(path, q))
        self.packages = {
            cfg["name"]: posixpath.dirname(path)
            for path, cfg in self.json.items()
            if path.endswith("package.json") and isinstance(cfg.get("name"), str)
        }
        self.out_dirs: dict[str, str] = {}
        self.tsconfigs = self._tsconfigs()
        self._modules: dict[tuple, str | None] = {}
        self._lookups: dict[tuple[str, str], str | None] = {}

    # import specifier -> file

    def module(self, importer: str, spec: str, lang: str) -> str | None:
        kind = lang if lang in ("python", "go", "java") else "script"
        key = (posixpath.dirname(importer), spec, kind)
        if key not in self._modules:
            find = {"python": self._python, "go": self._go, "java": self._java}.get(kind, self._script)
            self._modules[key] = find(importer, spec)
        return self._modules[key]

    def looks_internal(self, importer: str, spec: str, lang: str) -> bool:
        """Would we expect this import to be a file in the repo? Used to count imports we failed to follow."""
        if spec.startswith("."):
            return lang == "python" or not ASSET.search(spec)
        if lang == "go":
            return any(spec == mod or spec.startswith(mod + "/") for mod in self.go_modules.values())
        if lang in ("python", "java") or ASSET.search(spec):
            return False
        if spec.startswith("#"):  # package.json `imports`
            return True
        config = self._tsconfig_for(importer)
        return config is not None and any(match_pattern(p, spec) is not None for p in config[1])

    def _python(self, importer: str, spec: str) -> str | None:
        if spec.startswith("."):
            dots = len(spec) - len(spec.lstrip("."))
            base = posixpath.dirname(importer)
            for _ in range(dots - 1):
                base = posixpath.dirname(base)
            rest = spec[dots:].replace(".", "/")
            return self._python_file(posixpath.join(base, rest) if rest else base)
        found = self.py_index.get(spec)
        if found:
            return found
        # a script importing a module next to it (Python puts the script's folder on sys.path)
        return self._python_file(posixpath.join(posixpath.dirname(importer), spec.replace(".", "/")))

    def _python_file(self, base: str) -> str | None:
        for candidate in (f"{base}.py", f"{base}/__init__.py"):
            candidate = candidate.lstrip("/")
            if candidate in self.files:
                return candidate
        return None

    def _go(self, importer: str, spec: str) -> str | None:
        """Any file of the package: lookups search the whole folder."""
        for folder, mod in self.go_modules.items():
            if spec == mod or spec.startswith(mod + "/"):
                found = self._package(posixpath.join(folder, spec[len(mod) + 1 :]))
                if found:
                    return found
        return None

    def _java(self, importer: str, spec: str) -> str | None:
        """a.b.C -> a/b/C.java; a.b.C.Inner and a.b.C.method -> C.java too; a.b (for a.b.*) -> a file of folder a/b."""
        for root in sorted(self.java_roots, key=len, reverse=True):
            parts = spec.split(".")
            while parts:
                base = posixpath.join(root, *parts)
                if base + ".java" in self.files:
                    return base + ".java"
                parts.pop()
            found = self._package(posixpath.join(root, *spec.split(".")))
            if found:
                return found
        return None

    def _package(self, folder: str) -> str | None:
        folder = posixpath.normpath(folder)
        code = [f for f in self.folders.get("" if folder == "." else folder, []) if not f.endswith("_test.go")]
        return code[0] if code else None

    def _script(self, importer: str, spec: str) -> str | None:
        if ASSET.search(spec):
            return None
        if spec.startswith("."):
            return self._script_file(posixpath.join(posixpath.dirname(importer), spec))
        if spec.startswith("#"):  # package.json `imports` of the importer's own package
            folder = next(f for f in ancestors(posixpath.dirname(importer)) if posixpath.join(f, "package.json") in self.json or not f)
            return self._package_map(folder, self.json.get(posixpath.join(folder, "package.json"), {}).get("imports"), spec)
        config = self._tsconfig_for(importer)
        # the importer's own tsconfig first, then the projects it references
        for base_dir, paths, has_base_url, _ in [config] + [self.tsconfigs[r] for r in config[3] if r in self.tsconfigs] if config else ():
            for pattern, targets in paths.items():
                star = match_pattern(pattern, spec)
                for target in targets if star is not None and isinstance(targets, list) else ():
                    found = self._script_file(posixpath.join(base_dir, target.replace("*", star)))
                    if found:
                        return found
            if has_base_url:
                found = self._script_file(posixpath.join(base_dir, spec))
                if found:
                    return found
        for name, folder in self.packages.items():  # another package of this monorepo
            if spec == name or spec.startswith(name + "/"):
                rest = spec[len(name) + 1 :]
                exports = self.json.get(posixpath.join(folder, "package.json"), {}).get("exports")
                found = self._package_map(folder, exports, "./" + rest if rest else ".")
                found = found or (self._script_file(posixpath.join(folder, rest)) if rest else self._package_entry(folder))
                if found:
                    return found
        return None

    def _package_map(self, folder: str, mapping, key: str) -> str | None:
        """Follow a package.json `exports` (key "." or "./sub") or `imports` (key "#sub") map."""
        if isinstance(mapping, (str, list)) or (isinstance(mapping, dict) and not any(k.startswith((".", "#")) for k in mapping)):
            mapping = {".": mapping}  # sugar for the main entry alone
        if not isinstance(mapping, dict):
            return None
        hits = [(k, star) for k in mapping if (star := match_pattern(k, key)) is not None]
        if not hits:
            return None
        pattern, star = max(hits, key=lambda h: ("*" not in h[0], len(h[0].split("*")[0])))  # exact, then longest prefix
        for target in export_targets(mapping[pattern]):
            target = target.replace("*", star)
            if not target.startswith("."):  # only `imports` may point to another package; exports doing so could loop
                found = self._script(posixpath.join(folder, "package.json"), target) if key.startswith("#") and not target.startswith("#") else None
            else:  # a `.d.ts` stands for the `.ts` next to it, or the source under rootDir
                found = self._script_file(posixpath.join(folder, target.removesuffix(".d.ts")))
            if found:
                return found
        return None

    def _script_file(self, base: str) -> str | None:
        base = posixpath.normpath(base)
        if base.endswith(SCRIPT_EXTENSIONS + COMPONENTS) and base in self.files:
            return base
        stem, ext = posixpath.splitext(base)
        if ext in (".js", ".jsx", ".mjs", ".cjs"):  # ESM TypeScript writes './x.js' for './x.ts'
            for swap in (".ts", ".tsx", ".mts", ".cts"):
                if stem + swap in self.files:
                    return stem + swap
        for candidate in [base + e for e in SCRIPT_EXTENSIONS] + [posixpath.join(base, "index" + e) for e in SCRIPT_EXTENSIONS]:
            candidate = posixpath.normpath(candidate)
            if candidate in self.files:
                return candidate
        for out_dir, root_dir in self.out_dirs.items():  # built output of a TS project: read its source instead
            if base.startswith(out_dir + "/"):
                return self._script_file(posixpath.join(root_dir, base[len(out_dir) + 1 :]))
        return None

    def _package_entry(self, folder: str) -> str | None:
        cfg = self.json.get(posixpath.join(folder, "package.json"), {})
        for field in ("source", "module", "main", "types"):
            value = cfg.get(field)
            if isinstance(value, str):
                found = self._script_file(posixpath.join(folder, value)) or self._script_file(
                    posixpath.join(folder, posixpath.splitext(value)[0])
                )
                if found:
                    return found
        return self._script_file(posixpath.join(folder, "src/index")) or self._script_file(posixpath.join(folder, "index"))

    def _tsconfigs(self) -> dict[str, tuple[str, dict, bool, list[str]]]:
        """folder -> (folder `paths` are relative to, paths, whether baseUrl is set, referenced project folders)."""
        out = {}
        for path in sorted(self.json):
            if posixpath.basename(path) not in ("tsconfig.json", "jsconfig.json"):
                continue
            options = self._compiler_options(path, 0)
            folder = posixpath.dirname(path)
            base_url = options.get("baseUrl")
            base_dir = posixpath.normpath(posixpath.join(folder, base_url)) if isinstance(base_url, str) else folder
            paths = options.get("paths") if isinstance(options.get("paths"), dict) else {}
            refs = self.json[path].get("references")
            refs = [r["path"] for r in refs if isinstance(r, dict) and isinstance(r.get("path"), str)] if isinstance(refs, list) else []
            refs = [posixpath.normpath(posixpath.join(folder, r)) for r in refs]  # a folder, or a config file in it
            refs = [posixpath.dirname(r) if r.endswith(".json") else "" if r == "." else r for r in refs]
            # shortcut: `paths` and dirs inherited through `extends` are taken relative to the child config.
            out.setdefault(folder, ("" if base_dir == "." else base_dir, paths, isinstance(base_url, str), refs))
            out_dir, root_dir = options.get("outDir"), options.get("rootDir", ".")
            if isinstance(out_dir, str) and isinstance(root_dir, str):
                out_dir, root_dir = (posixpath.normpath(posixpath.join(folder, d)) for d in (out_dir, root_dir))
                root_dir = "" if root_dir == "." else root_dir
                if out_dir != "." and not (root_dir + "/").startswith(out_dir + "/"):  # a rootDir inside outDir would loop
                    self.out_dirs.setdefault(out_dir, root_dir)
        return out

    def _compiler_options(self, path: str, depth: int) -> dict:
        cfg = self.json.get(path, {})
        options: dict = {}
        parents = cfg.get("extends")
        for parent in (parents if isinstance(parents, list) else [parents]) if depth < 5 else []:
            parent_path = self._extends_path(posixpath.dirname(path), parent) if isinstance(parent, str) else None
            if parent_path:  # later entries of an `extends` array win
                options.update(self._compiler_options(parent_path, depth + 1))
        own = cfg.get("compilerOptions")
        if isinstance(own, dict):
            options.update(own)
        return options

    def _extends_path(self, folder: str, spec: str) -> str | None:
        """The config file an `extends` entry names, if the repo holds it (node_modules is rarely committed)."""
        if spec.startswith("."):
            path = posixpath.normpath(posixpath.join(folder, spec))
            candidates = [path, path + ".json"]
        else:
            parts = spec.split("/")
            n = 2 if spec.startswith("@") else 1
            name, sub = "/".join(parts[:n]), "/".join(parts[n:])
            dirs = [posixpath.join(f, "node_modules", name) for f in ancestors(folder)]
            dirs += [self.packages[name]] if name in self.packages else []  # a workspace package of this repo
            candidates = []
            for d in dirs:
                if sub:
                    candidates += [posixpath.join(d, sub), posixpath.join(d, sub) + ".json", posixpath.join(d, sub, "tsconfig.json")]
                else:
                    field = self.json.get(posixpath.join(d, "package.json"), {}).get("tsconfig")
                    candidates += [posixpath.normpath(posixpath.join(d, field))] if isinstance(field, str) else []
                    candidates.append(posixpath.join(d, "tsconfig.json"))
        return next((c for c in candidates if c in self.json), None)

    def _tsconfig_for(self, importer: str):
        return next((self.tsconfigs[f] for f in ancestors(posixpath.dirname(importer)) if f in self.tsconfigs), None)

    # name inside a module -> node id

    def lookup(self, path: str, name: str) -> str | None:
        """The node id that `name` refers to in module `path`, following re-exports; None if it isn't there."""
        key = (path, name)
        if key not in self._lookups:
            self._lookups[key] = None  # breaks import cycles
            facts = self.facts.get(path)
            if facts is not None:
                find = {"python": self._python_name, "go": self._package_name, "java": self._package_name}.get(facts.lang, self._script_name)
                self._lookups[key] = find(facts, name)
        return self._lookups[key]

    def follow(self, facts: FileFacts, imp: Import) -> str | None:
        """What an import binding points to: a symbol, or a whole module (`path::<module>`)."""
        target = self.module(facts.path, imp.module, facts.lang)
        if target is None:
            return None
        if imp.name == "":
            return node_id(target, "<module>")
        return self.lookup(target, imp.name)

    def local(self, facts: FileFacts, expr: str) -> str | None:
        """The node id of `name` or `module.name` as written in `facts`' file; None if it can't be followed."""
        head, _, rest = expr.partition(".")
        if not rest and head in facts.symbols:
            return node_id(facts.path, head)
        imp = next((i for i in facts.imports if i.alias == head and not i.reexport), None)
        target = self.follow(facts, imp) if imp is not None else None
        if target is not None and target.endswith("::<module>"):  # a module: its name, or its default export
            return self.lookup(split_id(target)[0], rest or "default")
        return None if rest else target

    def _python_name(self, facts: FileFacts, name: str) -> str | None:
        if name in facts.symbols and "." not in name and name != "<module>":
            return node_id(facts.path, name)
        for imp in facts.imports:  # a name imported into a module can be imported from it
            if imp.alias == name:
                return self.follow(facts, imp)
        for imp in facts.imports:
            if imp.name == "*":
                target = self.module(facts.path, imp.module, "python")
                found = self.lookup(target, name) if target else None
                if found:
                    return found
        if facts.path.endswith("__init__.py"):  # from package import submodule
            sub = self._python_file(posixpath.join(posixpath.dirname(facts.path), name))
            if sub:
                return node_id(sub, "<module>")
        return None

    def _package_name(self, facts: FileFacts, name: str) -> str | None:
        """Go / Java: a top-level name of the file or of another file in its folder (package), or a member of
        the file's main class (import static a.B.name, import a.B.Inner)."""
        if name in facts.symbols and "." not in name and name != "<module>":
            return node_id(facts.path, name)
        member = f"{posixpath.splitext(posixpath.basename(facts.path))[0]}.{name}"
        if facts.lang == "java" and member in facts.symbols:
            return node_id(facts.path, member)
        return self.packages_index.get((posixpath.dirname(facts.path), name))

    def _script_name(self, facts: FileFacts, name: str) -> str | None:
        local = facts.exports.get(name)
        if local is not None:
            if local in facts.symbols:
                return node_id(facts.path, local)
            for imp in facts.imports:  # import { a } from './x'; export { a }
                if imp.alias == local:
                    return self.follow(facts, imp)
        for imp in facts.imports:
            if imp.reexport and imp.alias == name:  # export { a as b } from './x'
                return self.follow(facts, imp)
        for imp in facts.imports:
            if imp.reexport and imp.name == "*":  # export * from './x'
                target = self.module(facts.path, imp.module, facts.lang)
                found = self.lookup(target, name) if target else None
                if found:
                    return found
        if not facts.exports and not any(i.reexport for i in facts.imports):  # CommonJS or a plain script
            if name in facts.symbols and "." not in name and name != "<module>":
                return node_id(facts.path, name)
        if name == "default" and facts.path.endswith(COMPONENTS):  # import Comp from './Comp.vue': the component
            return node_id(facts.path, "<module>")
        return None


def prefixed(facts: dict[str, FileFacts], resolver: Resolver) -> dict[str, FileFacts]:
    """Facts whose routes carry their full path: the prefixes of every router they hang under, followed
    across files. A router nobody mounts, or mounted under a prefix we can't read, keeps its bare paths."""
    own: dict[str, str] = {}
    parents: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for path, f in facts.items():
        for m in f.mounts:
            if m.module:
                target = resolver.module(path, m.module, f.lang)
                child = node_id(target, m.child) if target else None
            else:
                child = resolver.local(f, m.child)
            if child is None:
                continue
            if not m.parent:
                own[child] = m.prefix
            else:  # a parent we can't follow (e.g. `app` made inside create_app()) is a root
                parents[child].append((resolver.local(f, m.parent) or node_id(path, m.parent), m.prefix))

    def full(nid: str, seen: frozenset) -> list[str]:
        mine = own.get(nid, "")
        above = [(p, pre) for p, pre in parents.get(nid, ()) if p not in seen]
        if not above:
            return [mine]
        return list(dict.fromkeys(join(join(top, pre), mine) for p, pre in above for top in full(p, seen | {nid})))

    out = dict(facts)
    for path, f in facts.items():
        routes = []
        for r in f.routes:
            heads = full(node_id(path, r.router), frozenset()) if r.router else [""]
            routes += [replace(r, path=join(h, r.path)) if h else r for h in heads]
        if routes != f.routes:
            out[path] = replace(f, routes=routes)
    return out


def join(prefix: str, path: str) -> str:
    return prefix.rstrip("/") + "/" + path.lstrip("/") if prefix and path else prefix or path
