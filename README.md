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

Each link between two pieces of code has a confidence: **exact** (followed through imports), **likely**
(a method on an object whose class was inferred) or **possible** (matched by method name only, hidden
unless you pass `--all`).

Languages: Python, TypeScript, TSX, JavaScript. Frameworks: FastAPI, Flask, Express-style routers,
Next.js (app and pages routers), TanStack Router.

## Use it

```sh
uv sync                                                   # once
uv run arch-impact diff                                   # working tree (uncommitted too) vs origin/HEAD, main or master
uv run arch-impact diff --base main --head HEAD --format md --out report.md
uv run arch-impact diff --fail-on breaking                # exit 1 if anything breaks: for CI
uv run arch-impact impact src/app/users.py::get_user      # what depends on this, no diff needed
uv run arch-impact graph --out graph.json                 # the whole dependency graph
```

- Formats: `text` (default), `md` (a pull-request comment with a map), `json` (schema version 1),
  `mermaid`.
- Gates: `--fail-on breaking|risky`, `--fail-on-risk low|medium|high|critical`.
- Exit codes: 0 done, 1 a gate was reached, 2 error.
- Other options: `--repo PATH`, `--depth N` (default 4), `--all`.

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
containers and string-registered handlers are invisible or only *possible*. Router prefixes aren't applied
to route paths yet. The full list is in [research.md](research.md#7-known-limits).

## Develop

```sh
uv run pytest        # scenario tests build throwaway git repos in a temp folder
```
