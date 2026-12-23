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
7. **Report look:** a transit map (Phase 3), chosen 2026-12-23.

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

## Phase 3 · Interactive impact map — done

- [x] Direction (2026-12-23): a transit map in your usual style: glass surfaces, a spring tab pill, the
      panel rising from the station it belongs to. Dark by default, light theme for printing, subtle motion.
- [x] `--format html` (and `render report.json --format html`): one self-contained file, also in the
      Action's artifact.
  - laid out as change → impacted code → endpoints: each changed symbol starts a coloured line, one column
    per link, endpoints as termini, removed symbols as ghost stations, breaks as red dashed links
  - tidy-tree layout: a parent sits level with its first dependent; a fan of dependents shares a trunk
  - filters for severity, confidence, depth, area and tests
  - a side panel with the signature before and after, findings, the path back to the change and the
    call sites (`Hit.at`, new in the JSON, with a default so older reports still load)
  - a lead that says how many things break, with one card per break linking to its station
- [x] Works without JS (filters, tabs and theme are CSS `:has`, the panel is `:target`), works by keyboard
      (arrows travel along lines and columns, Esc closes), honours reduced motion, escapes all code-derived
      text, and a hash-based CSP allows only its own style and script.
- [ ] Done when: two people new to a PR can say what breaks and why within 30 s. Needs two real people.

## Phase 4 · Deeper contracts and architecture

- [x] Router prefixes: `include_router(prefix=…)`, `APIRouter(prefix=…)`, Flask blueprints,
      `app.use('/api', r)`, composed across files.
- [x] NestJS (`@Controller` + method decorators) and Django (`path`, `re_path`, `include`) routes.
- [x] Request/response models: Pydantic fields and TS interfaces, types and DTO classes used by handlers.
      A removed field or a newly required one on an endpoint's model is breaking (`model-changed`).
- [x] Inheritance and override links (`override-mismatch` when an override no longer fits). DI-style
      receivers: class annotations and `self.x = param` in any method give likely links.
- [x] blast-radius parity in TS resolution: tsconfig project references, `extends` from node_modules and
      workspace packages (arrays too), package.json `exports`/`imports` maps, and `outDir` paths mapped back
      to `rootDir` sources.
- [x] Spec files: when they change, run oasdiff, `buf breaking` or graphql-inspector if installed (list
      args, 60 s limit); otherwise one note naming the tool. Off with `spec-tools = false`.
- [x] Architecture rules from config: `forbid` between areas (breaking), new file-level import cycles (risky).

## Phase 5 · More languages and precision

- [x] Go and Java adapters (symbols, imports via go.mod and source roots, calls, net/http and Spring
      routes). Vue and Svelte script blocks. tree-sitter-language-pack for the long tail, as the optional
      `arch-impact[all-languages]` extra (symbols only, no imports).
- [x] A precise mode that reads SCIP indexes when the repo has them: `--scip PATH`, config `scip`, action
      input `scip`, or `index.scip` at the root. Confirmed links become exact, unbacked name-only guesses
      are dropped. No new dependency: a small protobuf reader.
- [ ] A GitHub App, only if installing org-wide with zero config matters. Not built (2026-12-23): nobody
      has asked for it yet, and it needs a hosted server, against the "no server" decision above.

## Quality bar (kept from the plan)

- At least 90% of BREAKING findings real. So far 11 of 11 on replayed commits; recall isn't measured.
- Median run under 30 s cold on a 5,000-file repo. So far about 1–2 s on repos of up to 175 files.
- The default comment fits one screen: the map is capped at 40 nodes and sections are folded.
- No crashes on malformed code: partial parses are reported, not fatal.
