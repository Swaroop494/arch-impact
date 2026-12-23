"""Command line: `arch-impact diff`, `arch-impact impact`, `arch-impact graph`.

Exit codes: 0 done, 1 a --fail-on threshold was reached, 2 error (including bad arguments).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__, git
from .analyze import analyze, impact_of, working_tree_graph
from .model import label
from .render import FORMATS, render

LEVELS = ("low", "medium", "high", "critical")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles default to a legacy code page
    parser = argparse.ArgumentParser(prog="arch-impact", description="What could this change break? A semantic diff plus an impact map.")
    parser.add_argument("--version", action="version", version=f"arch-impact {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    diff = commands.add_parser("diff", help="analyse a change set: the working tree, or a commit range with --head")
    diff.add_argument("--base", help="branch or commit to compare against (default: origin/HEAD, main or master)")
    diff.add_argument("--head", help="commit to analyse (default: the working tree, uncommitted edits included)")
    diff.add_argument("--format", choices=FORMATS, default="text")
    diff.add_argument("--fail-on", choices=("never", "risky", "breaking"), default="never", help="exit 1 when findings this severe exist")
    diff.add_argument("--fail-on-risk", choices=LEVELS, help="exit 1 when the risk level is this or higher")

    impact = commands.add_parser("impact", help="what depends on a file or symbol (FILE or FILE::Name), no diff needed")
    impact.add_argument("target")
    impact.add_argument("--format", choices=("text", "json"), default="text")

    graph = commands.add_parser("graph", help="dump the dependency graph of the working tree as JSON")
    graph.add_argument("--format", choices=("json",), default="json")

    for sub in (diff, impact, graph):
        sub.add_argument("--repo", default=".", help="path inside the git repository (default: .)")
        sub.add_argument("--out", help="write to this file instead of stdout")
    for sub in (diff, impact):
        sub.add_argument("--depth", type=int, default=4, help="how many links to follow from the change (default: 4)")
        sub.add_argument("--all", action="store_true", help="also follow links matched by method name only")

    args = parser.parse_args(argv)
    try:
        if args.command == "diff":
            report = analyze(args.repo, args.base, args.head, args.depth, args.all)
            write(render(report, args.format), args.out)
            severities = {f.severity for f in report.findings}
            failing = {"never": set(), "risky": {"risky", "breaking"}, "breaking": {"breaking"}}[args.fail_on]
            too_risky = args.fail_on_risk is not None and LEVELS.index(report.risk["level"]) >= LEVELS.index(args.fail_on_risk)
            return 1 if severities & failing or too_risky else 0
        if args.command == "impact":
            hits, seeds = impact_of(args.repo, args.target, args.depth, args.all)
            if not seeds:
                print(f"arch-impact: nothing found at {args.target!r}; use a repo-relative path, optionally with ::Name", file=sys.stderr)
                return 2
            write(json.dumps([asdict(h) for h in hits], indent=2) if args.format == "json" else impact_text(hits), args.out)
            return 0
        g = working_tree_graph(args.repo)
        write(json.dumps({"nodes": [asdict(n) for n in g.nodes.values()], "edges": [asdict(e) for e in g.edges.values()]}, indent=2), args.out)
        return 0
    except git.GitError as error:
        print(f"arch-impact: {error}", file=sys.stderr)
        return 2


def impact_text(hits) -> str:
    lines = []
    for hit in hits:
        if hit.hop == 0:
            continue
        how = f"{hit.reason} {label(hit.via)}"
        sure = "" if hit.confidence == "exact" else f"  [{hit.confidence}]"
        lines.append(f"{'  ' * (hit.hop - 1)}{label(hit.id)}  ({hit.file}:{hit.line})  {how}{sure}")
    return "\n".join(lines or ["nothing depends on it"]) + "\n"


def write(text: str, out: str | None) -> None:
    if out:
        Path(out).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
