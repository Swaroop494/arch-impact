# Research and decisions

What we learned before and while building Phases 0 and 1, and why each decision went the way it did.
Written 2026-12-23. Sources are linked at the end.

## 1. The goal

A CLI (and later a GitHub Action) that reads a pull request the way a reviewer wishes `git diff` did:
which functions, classes, endpoints and exports changed, what code depends on them, and what will
break. It is built on Tree-sitter, so it parses code without running or building it.

The product has to be **equal to or better than pr-impact and blast-radius**. Section 4 compares them
feature by feature.

## 2. Phase 0 findings

### 2.1 Tree-sitter from Python works, and is fast

Installed with `uv add`: `tree-sitter` 0.27.0 (reads grammar ABI 13–15), `tree-sitter-python` 0.25.0,
`tree-sitter-javascript` 0.25.0 and `tree-sitter-typescript` 0.23.2. All four ship prebuilt wheels, so
nothing compiled on Windows.

- The API is `Language(tree_sitter_python.language())` and `Parser(language)`. The Python and JavaScript
  wheels also expose `TAGS_QUERY`. The TypeScript wheel ships `queries/tags.scm` but no constant.
- Full parse plus a walk over every named node, on the repos next to this one:

| Repo | Files parsed | Size | Read from disk | Parse | Walk | Files with syntax errors |
|---|---|---|---|---|---|---|
| helia | 59 (55 .py, 4 .js) | 0.3 MB | 1.14 s | 0.12 s | 0.06 s (65k nodes) | 0 |
| Call-Centric-Crm- | 124 (.ts/.tsx) | 0.4 MB | 2.43 s | 0.14 s | 0.05 s (68k nodes) | 6 |
| leafora-bmsit | 173 (mixed) | 1.0 MB | 0.75 s | 0.29 s | 0.12 s (150k nodes) | 6 |
| Syntheos | 34 (.py/.js) | 0.4 MB | 0.88 s | 0.17 s | 0.07 s (87k nodes) | 0 |

Parsing is not the bottleneck: cold file reads on Windows are. So Phase 1 needs no cache and no parallel
parsing. The blob-SHA cache stays in Phase 2, for big monorepos in CI.

### 2.2 The TypeScript grammar has gaps

`tree-sitter-typescript` 0.23.2 is the newest release on PyPI (published 2024-11-11). It mis-parses:

- a bare `&` or `/` in JSX text: `<span>Trunk & Bark</span>`, `<th>Customer / recording</th>`
- `typeof import("…")` used as a type argument, which shows up in Vitest mocks

That affects 12 of the 297 TS/TSX files in your repos. Tree-sitter recovers around the error, so
everything outside the broken spot is still read. arch-impact says which changed files parsed only partly.

### 2.3 The name is free

`https://pypi.org/pypi/arch-impact/json` returned 404 on 2026-12-23, so `arch-impact` is free on PyPI.
I didn't check the GitHub Marketplace: that needs your GitHub login. Check it before the Phase 2 release.

### 2.4 Why not TypeScript with web-tree-sitter

The web-tree-sitter docs say WASM grammars run "considerably slower" in Node than native bindings, and no
npm package was found shipping `tree-sitter-typescript.wasm`, so you'd have to build it yourself. That means
more moving parts and slower code, for an engine you also want to read and understand.

## 3. The tools to match or beat

I read their documentation; I did **not** install or run them. You asked me not to run anything risky,
and all three are third-party packages: two are small and new, and installing them runs code
(npm install scripts, prebuilt binaries).

**pr-impact** (`@pr-impact/cli` 0.2.1, binary `pri`, MIT). Depends only on `simple-git` and `fast-glob`, so
it has no real parser and most likely matches imports and exports with regexes. It provides:

- a file-level import graph (`pri impact [file] --depth --format text|json|dot`)
- an exports and signature diff (`pri breaking --severity low|medium|high`)
- a 0–100 risk score from six weighted factors: breaking changes 0.30, untested changes 0.25,
  diff size 0.15, stale docs 0.10, config files 0.10, impact breadth 0.10
- a "test gap" check: a changed source file without a test update
- stale docs and `pri comment`, which posts a PR comment

It does not document which kinds of breaking change it finds.

**blast-radius** (Rust, v0.8.0 of 2026-06-22, MIT, npm `blast-radius-cli`):

- Languages: JS/TS with Vue and Svelte; Python and Rust are in beta.
- A file import graph with a symbol layer for named imports and JSX use.
- Very thorough JS/TS module resolution: tsconfig `paths`, `extends` and project references, package
  `exports`/`imports`, and workspaces.
- Risk tiers (minor, moderate, risky, high) with gates `--fail-on-risk` and `--fail-threshold n`, plus a
  confidence line that counts ambiguous edges, unresolved imports and parse failures.
- Output: `tree`, `json`, `mermaid` or `dot`, and a sticky PR comment through a composite Action.
- No signature or breaking-change detection. Its "endpoint" just means a file nothing imports.

**code-review-graph** (33k stars, PyPI 2.4.0.1, MIT). The biggest and broadest of the three:

- dozens of languages, a SQLite graph, an MCP server, a D3 HTML viewer, a risk score and test gaps
- edge confidence tiers (1.0 / 0.8 / 0.4 / 0.2)
- endpoints for Laravel and Spring only; no signature-change checks
- its own benchmark reports a mean precision of **0.546** for impact. Half of what it flags isn't real,
  which shows how quickly a blast radius turns into noise.

Also in this space: impactgraph, blastline, cascade, Arbor and Ctxo. Most report "everything reachable".

## 4. Where arch-impact stands after Phase 1

| | pr-impact | blast-radius | **arch-impact** |
|---|---|---|---|
| Parsing | regex (no parser dependency) | its own Rust parsers | Tree-sitter |
| Languages | not documented | JS/TS, Vue, Svelte; Python/Rust beta | Python, TypeScript, TSX, JavaScript, picked per file |
| Unit of analysis | files + export lists | files + named imports | **symbols**: functions, methods, classes, types, routes |
| Breaking changes | export/signature diff (kinds undocumented) | none | **stale imports and references, call sites that no longer fit the new signature (argument count, keywords), removed or re-pathed endpoints, public API removals** |
| API endpoints | none | "endpoint" = a file nothing imports | **FastAPI, Flask, Express-style routers, Next.js app and pages routers, TanStack Router** |
| Semantic diff | no | no | **added / removed / renamed / moved / signature / body / formatting-only** |
| Confidence | no | one line per run | **per link**: exact / likely / possible, weakest link wins |
| Risk score | 0–100, 6 factors | 4 tiers, formula undocumented | 0–100, 7 factors, each shown in the output; any break ⇒ at least "high" |
| Untested code | changed file without a test update | none (tests are just nodes) | **changed symbols no test reaches**, including HTTP test clients matched to routes and `vi.mock`/`jest.mock` |
| Stale docs | yes | no | yes (`git grep` of docs for changed public names) |
| Config changes | yes | no | yes |
| Architecture | no | hotspots by area | impact by area + **first import between two areas** |
| Output | md, json, text, dot | tree, json, mermaid, dot | text, md (with a Mermaid map), json, mermaid |
| Gating | `breaking --severity`, `risk --threshold` | `--fail-on-risk`, `--fail-threshold` | `--fail-on breaking\|risky`, `--fail-on-risk low…critical` |
| Ad-hoc queries | `pri impact FILE` | `file`, `export`, `graph` | `impact FILE[::Name]`, `graph` |
| PR comment | `pri comment` | composite Action | Markdown is ready (with its marker); the Action is Phase 2 |

**Still behind** (planned):

- blast-radius resolves more of the JS/TS world: tsconfig project references, package.json
  `exports`/`imports` maps, Vue/Svelte, prebuilt binaries.
- pr-impact can post a PR comment today; ours comes with the Phase 2 Action.
- Neither competitor's DOT output is copied: Mermaid renders inside GitHub, DOT doesn't.

## 5. Decisions, and why

1. **Engine: Python + py-tree-sitter + the official grammar wheels.** You asked for the faster, easier
   option whose code you can understand. Prebuilt wheels everywhere, native parsing speed (2.1), no
   compiling, and you already use uv. `tree-sitter-language-pack` was the other candidate. Its 1.x line
   downloads parsers on demand, which is a network fetch and a supply-chain question at run time, so it
   waits for Phase 5, when more languages are needed.
2. **Languages come from the repo under test.** Each file's extension picks its grammar. Changed files in
   other languages are listed as "not analysed" rather than silently skipped.
3. **One hand-written tree walker per language, not tags.scm queries.** We need things tags.scm doesn't
   give: nesting (`Class.method`), parameters with defaults, imports and exports, route decorators. A
   plain `if node.type == ...` walker is the easiest to read and debug. The tags.scm files served as the
   checklist of node types to handle.
4. **A symbol graph with three confidence levels.** *Exact* means followed through imports or defined in
   the same file. *Likely* means a method on an object whose class we inferred (`x = Foo()`,
   `svc: Service`, `this.repo` from a constructor parameter). *Possible* means only the method name
   matched. A path is as strong as its weakest link, and *possible* is hidden unless you pass `--all`.
   That is the answer to the 0.546-precision problem above.
5. **Breaking findings only where a compiler or the runtime would reject the code**: a stale import or
   reference, a call that no longer fits the new parameters, a removed or re-pathed route. Plain JS lets
   callers leave arguments out, so there a too-short call is *risky*, not *breaking*.
6. **No second full parse of the base revision.** Only changed files are parsed at the merge base.
   Unchanged files are identical there, so their facts are reused.
7. **Merge-base semantics, like GitHub's PR view.** Locally, the default compares your working tree,
   uncommitted and untracked files included, against `origin/HEAD` (or `main`/`master`).
8. **Risk score.** Seven factors with fixed weights, each shown in the report: breaking 0.30,
   untested 0.20, endpoints 0.15, breadth 0.10, size 0.10, config 0.10, docs 0.05. The level bands match
   pr-impact's (0–25 low, 26–50 medium, 51–75 high, 76–100 critical). Any breaking finding lifts the score
   to at least 51, because a weighted average would otherwise let a definite break look "medium".
9. **Tests by reachability.** A changed symbol counts as tested if a test reaches it through the graph.
   This also covers API tests that call `client.get("/items/3")`, which we match to the route.
   pr-impact's rule (did the test file change?) can't see either.
10. **The map shows impact, not the diff.** It shows changed code that something depends on, what depends
    on it, the endpoints it reaches, and the code it breaks. Removed symbols appear as "(gone)" ghosts with
    a "breaks" edge. It is capped at 40 nodes, with overflow folded into "+N more".
11. **Few dependencies.** At run time: `tree-sitter` and the three grammars. Everything else is the
    standard library (argparse, json, hashlib, subprocess). For development: pytest.
12. **Generated files are skipped by name**: `*.gen.*`, `*.generated.*`, `*_pb2.py`, `*.d.ts`, `*.min.js`.
    TanStack's `routeTree.gen.ts` imports every route and was flooding the impact.
13. **Tests are before/after mini-repos written inline.** Each scenario is two dicts of files, committed
    into a throwaway git repo, with assertions on the findings. That replaces golden JSON files, which
    break on every line-number change.
14. **Nothing third-party is executed**, competitors included (see section 3).

## 6. Phase 1 results on real code

I replayed 42 recent commits across your four repos. Each took 0.9–1.7 s measured in-process, and about
2 s through `uv run arch-impact` with start-up included.

- **11 breaking findings, and all 11 are real.** They come from three leafora commits that left the build
  broken until later commits repaired it:
  - `4c47e45` deleted `src/components/QrTagModal.tsx`, but `roadmap.tsx` and `trees.$id.tsx` still
    imported it.
  - `409eb0f` deleted `GradCamOverlay`, which was still imported in two places.
  - `ba8c3d7` removed `identifySpeciesWithTreeID`, `IdentificationResult`, `LeafFeatures`,
    `makeSampleTreePhotos` and `GradCamPoint`, which were still imported. It also gave
    `screenTreeHealthFromPhotos` a required `leaf` parameter that `capture.tsx:218` doesn't pass, and
    narrowed `screenTreeHealth` to 2 parameters while `trees.$id.tsx:105` still passes 3.
- No breaking findings in the other 39 commits.
- **Not measured: recall**, meaning the breaks it missed. Measuring that means running `tsc` or pytest on
  old checkouts of your repos, which would change their working trees, so I didn't.

Dogfooding led to these fixes, all covered by tests now:

- Variables inside test callbacks were being read as top-level symbols.
- `Foo(...).method()` is now resolved.
- Calling a class now reaches its constructor.
- Generated files are skipped.
- 19 near-identical "endpoint affected" findings were grouped, and pages became notes instead of risks.
- The map showed the diff instead of the impact.
- Long TypeScript types swamped the signatures, so displayed signatures now leave out types.
- A crash drawing removed symbols.

## 7. Known limits

- **Syntax only, no types.** Calls on objects whose class can't be inferred are *possible* links.
  Reflection, `getattr`, dependency-injection containers and string-registered handlers are invisible.
- Router prefixes (`APIRouter(prefix=…)`, `include_router`, `register_blueprint`, `app.use('/api', r)`,
  Django `include()`) are applied when they are string literals. A change to the mounting file alone
  doesn't flag the routes below it. NestJS `setGlobalPrefix`/`RouterModule`, Express `router.route()`
  chains and `re_path` regex matching aren't covered.
- tsconfig: `paths`, `baseUrl`, `extends` (relative, node_modules, workspace packages), project references
  and package.json `exports`/`imports` maps work. Inherited `paths`/`outDir`/`rootDir` are read relative to
  the child config, an unset `rootDir` is the config's folder, and `extends` only finds files named
  `tsconfig*.json`, `jsconfig*.json` or `package.json`.
- Spec checks were tested with a fake tool; the buf and graphql-inspector output formats come from their
  docs, not real runs. Added or deleted specs aren't checked, and buf sees the changed `.proto` alone.
- Go: a method links to its type only within one file; chained receivers (`s.repo.Find()`) match by name;
  only net/http routes. Java: overloads are told apart by name only; no inheritance. Vue/Svelte template
  uses are invisible, so every script import counts as used. The language-pack extractor has no imports
  and was never run here (it isn't installed by default).
- SCIP: the index is read from the working tree, not `--head`; a file edited after indexing isn't detected,
  so its lines can be off. Same-file possible links aren't pruned.
- Models: a field whose type changed isn't flagged, and `Optional[...]` without a default counts as
  required. Overrides: interface method signatures and `super().x()` aren't followed; an override that
  already didn't fit is flagged once either side changes.
- Cycles are found between files, not areas; imports inside functions don't count.
- Python decides what is "public" by `__all__` or `__init__.py`. JS/TS uses explicit exports, in packages
  whose package.json isn't `"private": true`.
- Tests ran on Python 3.14 only; `requires-python` is 3.11+.

## Sources

- py-tree-sitter: https://github.com/tree-sitter/py-tree-sitter
- web-tree-sitter (WASM in Node is "considerably slower"): https://github.com/tree-sitter/tree-sitter/blob/master/lib/binding_web/README.md
- tree-sitter-typescript on PyPI: https://pypi.org/project/tree-sitter-typescript/
- tree-sitter-language-pack: https://pypi.org/project/tree-sitter-language-pack
- github/stack-graphs (archived Sept 2025): https://github.com/github/stack-graphs
- pr-impact: https://unpkg.com/@pr-impact/core/README.md and https://unpkg.com/@pr-impact/cli/README.md
- blast-radius: https://github.com/ehermanson/blast-radius and https://docs.rs/crate/blast-radius/latest/source/README.md
- code-review-graph: https://github.com/tirth8205/code-review-graph and https://pypi.org/project/code-review-graph/
- Others: https://pypi.org/project/impactgraph/ · https://socket.dev/npm/package/blastline/overview/0.8.0 ·
  https://github.com/marketplace/actions/cascade-code-intelligence · https://github.com/optave/ops-codegraph-tool/wiki
- Mermaid flowchart syntax: https://github.com/mermaid-js/mermaid/blob/develop/packages/docs/syntax/flowchart.md
