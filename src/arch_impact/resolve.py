"""Find the file an import points to, and what a name means inside a file (following re-exports).

Python: relative imports, source roots (repo root, src/, the parent of each top-level package),
package __init__ re-exports, and sibling modules of scripts.
TypeScript / JavaScript: relative paths, index files, `.js` written for `.ts`, tsconfig `paths` and
`baseUrl` (nearest tsconfig, following relative `extends`), and packages of the same monorepo.
"""

from __future__ import annotations

import json
import posixpath
import re

from .model import FileFacts, Import, node_id

SCRIPT_EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
ASSET = re.compile(
    r"\.(css|scss|sass|less|styl|svg|png|jpe?g|gif|webp|avif|ico|bmp|json|md|mdx|html?|txt|ya?ml|woff2?|ttf|otf|eot"
    r"|mp[34]|wav|webm|wasm|glsl|vert|frag)(\?.*)?$"
)
CONFIG = re.compile(r"(^|/)(tsconfig[^/]*\.json|jsconfig[^/]*\.json|package\.json)$")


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
        self.json = {path: parse_jsonc(data) for path, data in configs.items()}
        self.tsconfigs = self._tsconfigs()
        self.packages = {
            cfg["name"]: posixpath.dirname(path)
            for path, cfg in self.json.items()
            if path.endswith("package.json") and isinstance(cfg.get("name"), str)
        }
        self._modules: dict[tuple, str | None] = {}
        self._lookups: dict[tuple[str, str], str | None] = {}

    # import specifier -> file

    def module(self, importer: str, spec: str, lang: str) -> str | None:
        key = (posixpath.dirname(importer), spec, lang == "python")
        if key not in self._modules:
            self._modules[key] = self._python(importer, spec) if lang == "python" else self._script(importer, spec)
        return self._modules[key]

    def looks_internal(self, importer: str, spec: str, lang: str) -> bool:
        """Would we expect this import to be a file in the repo? Used to count imports we failed to follow."""
        if spec.startswith("."):
            return lang == "python" or not ASSET.search(spec)
        if lang == "python" or ASSET.search(spec):
            return False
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

    def _script(self, importer: str, spec: str) -> str | None:
        if ASSET.search(spec):
            return None
        if spec.startswith("."):
            return self._script_file(posixpath.join(posixpath.dirname(importer), spec))
        config = self._tsconfig_for(importer)
        if config is not None:
            base_dir, paths, has_base_url = config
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
                found = self._script_file(posixpath.join(folder, rest)) if rest else self._package_entry(folder)
                if found:
                    return found
        return None

    def _script_file(self, base: str) -> str | None:
        base = posixpath.normpath(base)
        if base.endswith(SCRIPT_EXTENSIONS) and base in self.files:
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

    def _tsconfigs(self) -> dict[str, tuple[str, dict, bool]]:
        """folder -> (folder `paths` are relative to, paths, whether baseUrl is set), per tsconfig/jsconfig."""
        out = {}
        for path in sorted(self.json):
            if posixpath.basename(path) not in ("tsconfig.json", "jsconfig.json"):
                continue
            options = self._compiler_options(path, 0)
            folder = posixpath.dirname(path)
            base_url = options.get("baseUrl")
            base_dir = posixpath.normpath(posixpath.join(folder, base_url)) if isinstance(base_url, str) else folder
            paths = options.get("paths") if isinstance(options.get("paths"), dict) else {}
            # shortcut: `paths` inherited through `extends` are taken relative to the child config.
            out.setdefault(folder, ("" if base_dir == "." else base_dir, paths, isinstance(base_url, str)))
        return out

    def _compiler_options(self, path: str, depth: int) -> dict:
        cfg = self.json.get(path, {})
        options: dict = {}
        parent = cfg.get("extends")
        if isinstance(parent, str) and parent.startswith(".") and depth < 5:  # packages in node_modules are skipped
            parent_path = posixpath.normpath(posixpath.join(posixpath.dirname(path), parent))
            options.update(self._compiler_options(parent_path if parent_path.endswith(".json") else parent_path + ".json", depth + 1))
        own = cfg.get("compilerOptions")
        if isinstance(own, dict):
            options.update(own)
        return options

    def _tsconfig_for(self, importer: str):
        folder = posixpath.dirname(importer)
        while True:
            if folder in self.tsconfigs:
                return self.tsconfigs[folder]
            if not folder:
                return None
            folder = posixpath.dirname(folder)

    # name inside a module -> node id

    def lookup(self, path: str, name: str) -> str | None:
        """The node id that `name` refers to in module `path`, following re-exports; None if it isn't there."""
        key = (path, name)
        if key not in self._lookups:
            self._lookups[key] = None  # breaks import cycles
            facts = self.facts.get(path)
            if facts is not None:
                self._lookups[key] = self._python_name(facts, name) if facts.lang == "python" else self._script_name(facts, name)
        return self._lookups[key]

    def follow(self, facts: FileFacts, imp: Import) -> str | None:
        """What an import binding points to: a symbol, or a whole module (`path::<module>`)."""
        target = self.module(facts.path, imp.module, facts.lang)
        if target is None:
            return None
        if imp.name == "":
            return node_id(target, "<module>")
        return self.lookup(target, imp.name)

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
        return None
