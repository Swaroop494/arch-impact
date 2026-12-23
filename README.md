# arch-impact

**What could this change break?** `git diff` shows lines. arch-impact shows what changed in the code
(functions, classes, routes, exports) and what depends on it, and flags what will break, with file and line.
It parses with Tree-sitter, so nothing is built or run, and nothing leaves your machine.

```text
$ arch-impact diff --base main
arch-impact  main ... working tree  (4 code files changed; analysed 18 Python, 42 TypeScript)
Risk: HIGH (61/100)  breaking 30 · untested 12 · endpoints 7.5 · breadth 4 · size 3.5 · docs 4

BREAKING (2)
  web/checkout.ts:41  `priceOrder(…)` doesn't pass the required `currency`; the signature is now `priceOrder(items, currency)`
  api/orders.py:12  imports `apply_coupon` from `billing.discounts`, but this change renamed it to `apply_promo`

RISKY (1)
  billing/discounts.py:30  1 endpoint runs code this change touched in `apply_promo`: `POST /orders`
...
```

## What it finds

- **Breaking**: imports and references to things the change removed or renamed; calls that no longer
  fit a changed signature (missing required arguments, too many, unknown keywords); API routes that
  were removed or moved to another path.
- **Risky**: API endpoints whose code changed, directly or through helpers they call; changes that many
  symbols depend on; changes to the public API of a library.
- **Notes**: the first import from one area of the codebase into another; changed code that no test
  reaches; docs that mention a changed name; build or CI config changes.
- **Semantic diff**: each changed symbol is added, removed, renamed, moved, signature, body or
  formatting-only.
- **Impact map**: a Mermaid diagram running from the change, through what depends on it, to the
  endpoints. It renders inside GitHub comments.
- **Risk score**: 0–100 from seven weighted factors, each shown in the report.
- **Interactive impact map**: one self-contained HTML file (`--format html`), drawn as a transit map.
  Each changed symbol starts a line, each station to its right depends on it, and the last stop is the
  endpoints. Pick a station to see its signature before and after, who calls it and where, and the path
  back to the change. Filters for severity, confidence, depth, area and tests. Dark by default with a
  light theme for printing. It works without JavaScript and by keyboard, honours reduced motion, and
  escapes all code-derived text under a strict Content-Security-Policy.

Each link between two pieces of code has a confidence: **exact** (followed through imports), **likely**
(a method on an object whose class was inferred) or **possible** (matched by method name only, hidden
unless you pass `--all`).

Languages: Python, TypeScript, TSX, JavaScript, Go, Java, and the scripts of Vue and Svelte components;
`pip install arch-impact[all-languages]` adds symbol-level facts for about a dozen more. Frameworks: FastAPI, Flask, Express-style routers
(with router prefixes), NestJS, Django, Go net/http, Spring, Next.js (app and pages routers), TanStack Router.

## Use it

```sh
uv sync                                                   # once
uv run arch-impact diff                                   # working tree (uncommitted too) vs origin/HEAD, main or master
uv run arch-impact diff --base main --head HEAD --format md --out report.md
uv run arch-impact diff --fail-on breaking                # exit 1 if anything breaks: for CI
uv run arch-impact impact src/app/users.py::get_user      # what depends on this, no diff needed
uv run arch-impact graph --out graph.json                 # the whole dependency graph
uv run arch-impact render report.json --format md         # a saved JSON report in another format
```

- Formats: `text` (default), `md` (a pull-request comment with a map), `json` (schema version 1),
  `mermaid`, `html` (the interactive impact map), `annotations` (GitHub Actions workflow commands).
- Gates: `--fail-on breaking|risky`, `--fail-on-risk low|medium|high|critical`.
- Exit codes: 0 done, 1 a gate was reached, 2 error.
- Other options: `--repo PATH`, `--depth N` (default 4), `--all`, `--cache DIR` (or `ARCH_IMPACT_CACHE`):
  parsed files are kept by git blob SHA, so a second run only parses what changed. Batches of 300 or
  more files are parsed in parallel.

## In GitHub Actions

Same-repo pull requests only: one workflow.

```yaml
on: pull_request
permissions:
  contents: read
  pull-requests: write
jobs:
  arch-impact:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          fetch-depth: 0               # the merge base must be in the clone
      - uses: Swaroop494/arch-impact@v0
        with:
          fail-on: breaking            # optional; the default only reports
```

Pull requests from forks too: two workflows, as in this repo's
[arch-impact.yml](.github/workflows/arch-impact.yml) (analyse with read-only access, `comment: never`)
and [arch-impact-comment.yml](.github/workflows/arch-impact-comment.yml) (on `workflow_run`, posts the
report after checking it belongs to that PR's head commit). Never use `pull_request_target` with a
checkout of the PR.

Each run writes the report to the job summary, keeps one comment up to date (found by
`<!-- arch-impact -->`), annotates the top breaking and risky findings on their lines, and uploads
`report.md`, `report.json` and `impact-map.html` as the `arch-impact` artifact. Inputs: `base`, `fail-on`, `fail-on-risk`,
`comment` (auto, always, never), `annotations`, `cache`, `python-version`, `args`, `artifact-name`.
Outputs: `risk-level`, `risk-score`, `breaking`, `report-json`.

## Configure (optional)

In `.arch-impact.toml`, or under `[tool.arch-impact]` in pyproject.toml. Every key is checked; a typo
is an error.

```toml
include = ["src/*"]                     # analyse only these (fnmatch: * crosses folders)
exclude = ["src/legacy/*", "*_pb2.py"]
entry-points = ["src/cli/*"]            # their exports count as public API
ignore = ["untested", "stale-doc:docs/archive/*"]   # rule, or rule:path-glob
fail-on = "breaking"                    # default for --fail-on
fail-on-risk = "critical"
depth = 4
huge-pr = 400                           # more changed symbols than this: follow 2 links only
forbid = ["ui -> db", "billing -> internal*"]   # area globs: a new import across one is breaking
scip = "index.scip"                     # precise mode (default: index.scip at the root, if any)
spec-tools = true                       # oasdiff, buf, graphql-inspector on changed specs, if installed

[areas]                                 # beats the folder-based areas
billing = ["src/payments/*", "src/invoices/*"]
```

A `CODEOWNERS` file (`.github/`, the root or `docs/`) adds the owners of changed and impacted code to
the report.

## How it works

1. **git**: what changed since the merge base. Old versions are read straight from git, so there's no
   second checkout.
2. **Tree-sitter**: one small walker per language records each symbol's qualified name, parameters,
   calls, imports and routes (`src/arch_impact/langs/`).
3. **Resolve**: imports are followed to files and names to symbols, through re-exports, tsconfig paths
   and package `__init__` files (`resolve.py`).
4. **Graph**: links from each symbol to what it uses, then a walk backwards from the changed symbols,
   strongest links first (`graph.py`).
5. **Diff and rules**: symbols are matched before and after (`semdiff.py`), then findings and the risk
   score are worked out (`rules.py`), then rendered (`render/`).

[research.md](research.md) explains each decision; [plan.md](plan.md) lists what's next.

## Limits

It reads syntax, not types. Calls on objects whose class it can't infer, reflection, dependency-injection
containers and string-registered handlers are invisible or only *possible*. Router prefixes that
aren't string literals are left off. The full list is in [research.md](research.md#7-known-limits).

## Develop

```sh
uv run pytest        # scenario tests build throwaway git repos in a temp folder
```
