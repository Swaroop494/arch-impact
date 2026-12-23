# arch-impact: plan

Turn a pull request into a symbol-level semantic diff, plus a map of the code, modules and endpoints it
could break. CLI first, then a GitHub Action. Built on Tree-sitter: deterministic, no LLM, no server.
Why each decision went the way it did: [research.md](research.md).

## Decisions (settled 2026-12-23)

1. **Engine:** Python 3.11+ with py-tree-sitter and the official grammar wheels. Easiest to build and to
   read, and measured fast enough (research.md §2.1).
2. **Languages:** picked per file from the repo under test. Now: Python, TypeScript, TSX, JavaScript.
3. **Delivery:** CLI, then a GitHub Action, then a GitHub App only if it's needed.
4. **CI default:** informational. Gates are opt-in: `--fail-on breaking|risky`, `--fail-on-risk LEVEL`.
5. **Name:** `arch-impact` (free on PyPI; check the Marketplace before release). MIT.
6. **Bar:** equal to or better than pr-impact and blast-radius; the comparison is in research.md §4.
7. **Report look:** chosen at the start of Phase 3, with your four-direction step.

## Phase 0 · Spike and homework — done

- [x] Parsed Python/TS/TSX/JS with py-tree-sitter on Windows and confirmed the node shapes the walkers need.
- [x] Timed a full parse of all four of your repos: under 0.3 s each (research.md §2.1).
- [x] Found the TypeScript grammar's gaps (JSX text with `&` or `/`, `typeof import()`), now reported as
      partial parses.
- [x] `arch-impact` is free on PyPI.
- [x] Studied pr-impact, blast-radius and code-review-graph from their docs. Changed from the original
      plan: I didn't install and run them, to avoid executing third-party code on your machine.

## Phase 1 · Engine and CLI — done

- [x] git layer: merge-base, renames, reading blobs in one batch, working-tree mode with untracked files.
- [x] Walkers: symbols with qualified names, parameters with defaults, decorators, imports/exports (ESM,
      CommonJS, re-exports), calls with argument counts and keywords, inferred receiver types.
- [x] Routes: FastAPI, Flask, Express-style routers, Next.js app and pages routers, TanStack Router.
- [x] Resolvers: Python source roots, relative imports and `__init__` re-exports; TS relative paths, index
      files, `.js`→`.ts`, tsconfig `paths`/`baseUrl`/`extends`, barrels and monorepo packages.
- [x] Semantic diff: added / removed / renamed / moved / signature / body / formatting-only, with calls
      added and removed.
- [x] Impact walk with exact / likely / possible links, weakest link wins.
- [x] Findings:
  - breaking: stale imports and references, call mismatches, removed or re-pathed endpoints
  - risky: affected API endpoints, wide changes, public API changes
  - info: new dependencies between areas, untested code, stale docs, config changes
- [x] Risk score 0–100 from seven factors, each shown in the report.
- [x] Output: text, Markdown (with a Mermaid map, under GitHub's comment limit), JSON (schema v1), Mermaid.
- [x] Commands: `diff`, `impact FILE[::Name]`, `graph`. Exit codes: 0 done, 1 gate reached, 2 error.
- [x] 30 tests: every scenario from the plan, plus units for the tricky parts.
- [x] Dogfooded on 42 commits: 11 breaking findings, all real (research.md §6).

Changed from the original plan: assertions on findings replaced golden JSON files; `--fail-on-risk`, `impact`
and `graph` were added for parity with the competitors.

## Phase 2 · GitHub Action and speed — done

- [x] Composite action (`action.yml`): setup-uv → `arch-impact diff` → step summary → sticky comment
      (found by `<!-- arch-impact -->`) → annotations for the top findings → JSON and Markdown as an artifact.
      Gates fail the step only after the comment and artifact are out.
- [x] The action stops with a clear message on a shallow clone; the docs ask for `fetch-depth: 0` and
      permissions `contents: read`, `pull-requests: write`.
- [x] Fork PRs: two workflows (analyse on `pull_request` with `comment: never`; `arch-impact/comment` on
      `workflow_run` checks the PR number from the artifact against the run's head SHA before posting).
- [x] Speed: facts cached by git blob SHA (`--cache`, actions/cache in the action), parallel parsing from
      300 files, and a shallower walk (2 links) on PRs with more than `huge-pr` changed symbols.
- [x] Config: `[tool.arch-impact]` or `.arch-impact.toml` with include/exclude, areas, entry points,
      ignore, fail-on, fail-on-risk, depth, huge-pr. Every key is validated.
- [x] CODEOWNERS → owners of changed and impacted code, in every format.
- [x] `arch-impact render report.json --format …`: any format from a saved report.
- [x] CI: tests on Python 3.11/3.12 on Linux, macOS and Windows.
- [x] Release workflow: PyPI trusted publishing on a `v*` tag.
- [ ] To do by hand: register the trusted publisher on pypi.org, tag `v0.1.0` and `v0`, and tick
      "Publish to Marketplace" on the release.
- [ ] Done when: a same-repo PR and a fork PR on a demo repo each end with one updated comment. Not yet
      checked: needs real PRs on GitHub.

Changed from the plan: no `git grep -w` pre-filter (dependents of dependents can't be found by grepping
for the changed names, and the blob cache already removes most parse time), and huge PRs get a shallower
walk instead of a module-level map.

## Phase 3 · Interactive impact map — next

- [ ] First, your direction step: research, then 4 options built on one idea from the subject. No 3D
      scene by default, since this is a dense work screen.
- [ ] One self-contained HTML file from the JSON report:
  - laid out as change → impacted code → endpoints
  - filters for severity, confidence, depth and area
  - a side panel with the signature before and after, the call sites and the path
- [ ] Works without JS, works fully by keyboard, honours reduced motion, and escapes all code-derived text.
- [ ] Done when: two people new to a PR can say what breaks and why within 30 s.

## Phase 4 · Deeper contracts and architecture

- [ ] Router prefixes: `include_router(prefix=…)`, `APIRouter(prefix=…)`, `app.use('/api', r)`.
- [ ] NestJS and Django routes.
- [ ] Request/response models: Pydantic fields, and TS types used by handlers.
- [ ] Inheritance and override links. DI-style receivers (`self.repo` set outside `__init__`).
- [ ] blast-radius parity in TS resolution: tsconfig project references, `extends` from node_modules,
      package.json `exports`/`imports` maps.
- [ ] Spec files: when they change, run oasdiff, `buf breaking` or graphql-inspector if installed.
- [ ] Architecture rules from config: forbidden dependencies between areas, new cycles.

## Phase 5 · More languages and precision

- [ ] Go and Java adapters (Syntheos has Java). Vue and Svelte script blocks. tree-sitter-language-pack
      for the long tail.
- [ ] A precise mode that reads SCIP indexes when the repo has them.
- [ ] A GitHub App, only if installing org-wide with zero config matters.

## Quality bar (kept from the plan)

- At least 90% of BREAKING findings real. So far 11 of 11 on replayed commits; recall isn't measured.
- Median run under 30 s cold on a 5,000-file repo. So far about 1–2 s on repos of up to 175 files.
- The default comment fits one screen: the map is capped at 40 nodes and sections are folded.
- No crashes on malformed code: partial parses are reported, not fatal.
