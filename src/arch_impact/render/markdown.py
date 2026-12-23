"""Markdown for a pull request comment or job summary. Stays under GitHub's 65,536-character limit."""

from __future__ import annotations

from .. import __version__
from ..model import Report, label
from . import mermaid

MARKER = "<!-- arch-impact -->"  # lets the GitHub Action find and update its own comment
MAX_CHARS = 60_000
ICON = {"breaking": "🔴", "risky": "🟠", "info": "🔵"}


def code(value: str) -> str:
    value = " ".join(value.replace("`", "'").split())
    return "`" + (value if len(value) <= 120 else value[:119] + "…") + "`"


def render(report: Report) -> str:
    for limit, map_nodes in ((25, 40), (10, 25), (5, 0)):  # shrink until it fits in one comment
        body = _render(report, limit, map_nodes)
        if len(body) <= MAX_CHARS:
            return body
    return body[: MAX_CHARS - 40] + "\n\n…(truncated)\n"


def _render(report: Report, limit: int, map_nodes: int) -> str:
    risk = report.risk
    counts = {s: sum(f.severity == s for f in report.findings) for s in ("breaking", "risky", "info")}
    downstream = sum(1 for h in report.impacted if h.hop > 0 and h.kind != "endpoint")
    areas = sum(1 for a in report.areas if a["direct"] + a["indirect"])
    out = [
        MARKER,
        f"### arch-impact · {risk['level']} risk ({risk['score']}/100)",
        "",
        f"**{counts['breaking']} breaking** · {counts['risky']} risky · {counts['info']} note{'s' if counts['info'] != 1 else ''} · "
        f"{report.stats['symbols_changed']} symbols changed · {downstream} downstream in {areas} area{'s' if areas != 1 else ''}",
    ]
    if report.endpoints:
        shown = [f"{code(e['endpoint'])} {e['status']}" for e in report.endpoints[:limit]]
        out += ["", "**Endpoints:** " + " · ".join(shown) + (f" · and {len(report.endpoints) - limit} more" if len(report.endpoints) > limit else "")]
    graph = mermaid.render(report, map_nodes) if map_nodes else ""
    if graph:
        out += ["", "```mermaid", graph, "```"]
    for severity, title in (("breaking", "Breaking"), ("risky", "Risky"), ("info", "Notes")):
        items = [f for f in report.findings if f.severity == severity]
        if not items:
            continue
        rows = [f"- {ICON[severity]} {code(f'{f.file}:{f.line}')} {f.message}" + ("" if f.confidence == "exact" else f" _({f.confidence})_") for f in items[:limit]]
        if len(items) > limit:
            rows.append(f"- … and {len(items) - limit} more (see the JSON report)")
        out += ["", f"#### {title} ({len(items)})", *rows] if severity == "breaking" else ["", _details(f"{title} ({len(items)})", rows)]
    real = [c for c in report.changes if c.kind != "formatting"]
    if real:
        rows = []
        for c in real[:limit]:
            if c.kind in ("renamed", "moved"):
                detail = f"was {code(label(c.old_id))}" + (f" in {code(c.old_id.split('::')[0])}" if c.kind == "moved" else "")
            elif c.before != c.after:
                detail = f"{code(c.before)} → {code(c.after)}"
            elif c.kind in ("added", "removed"):
                detail = code(c.note) if c.note and c.note != label(c.id).rsplit(".", 1)[-1] else ""
            else:
                detail = c.note
            rows.append(f"- **{c.kind}** {code(label(c.id))} in {code(c.file)} {detail}".rstrip())
        if len(real) > limit:
            rows.append(f"- … and {len(real) - limit} more")
        formatting = len(report.changes) - len(real)
        title = f"Semantic diff ({len(real)} symbols" + (f", {formatting} formatting-only" if formatting else "") + ")"
        out += ["", _details(title, rows)]
    if report.areas:
        rows = [f"- {code(a['area'])}: {a['changed']} changed, {a['direct']} direct, {a['indirect']} indirect" for a in report.areas[:limit]]
        out += ["", _details("Impact by area", rows)]
    if report.owners:
        rows = [f"- {code(o['owner'])}: {o['changed']} changed, {o['impacted']} impacted ({', '.join(code(a) for a in o['areas'][:5])})" for o in report.owners[:limit]]
        out += ["", _details(f"Owners of changed and impacted code ({len(report.owners)})", rows)]
    if report.tests:
        rows = [f"- {code(t)}" for t in report.tests[:limit]]
        out += ["", _details(f"Tests that reach this change ({len(report.tests)})", rows)]
    rows = [f"- {f['name']}: {f['points']:g} of {100 * f['weight']:g} points — {f['detail']}" for f in risk["factors"]]
    out += ["", _details("How the risk score was worked out", rows + ["- any breaking finding raises the score to at least 51 (high)"])]
    if report.warnings:
        out += ["", _details("Limits of this analysis", [f"- {w}" for w in report.warnings])]
    out += [
        "",
        f"<sub>arch-impact {__version__} · {code(report.base)} → {code(report.head)} · links followed by name only "
        "are hidden; run with <code>--all</code> to see them</sub>",
    ]
    return "\n".join(out) + "\n"


def _details(summary: str, rows: list[str]) -> str:
    return "\n".join([f"<details><summary>{summary}</summary>", "", *rows, "", "</details>"])
