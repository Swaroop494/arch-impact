"""Plain text for terminals."""

from __future__ import annotations

from ..model import Report, label

KIND_MARK = {"added": "+", "removed": "-", "renamed": ">", "moved": ">", "signature": "~", "body": "~", "formatting": "."}


def render(report: Report, limit: int = 25) -> str:
    risk = report.risk
    langs = ", ".join(f"{n} {lang}" for lang, n in sorted(report.languages.items()))
    out = [
        f"arch-impact  {report.base} ... {report.head}  ({report.stats['code_files_changed']} code files changed; analysed {langs})",
        f"Risk: {risk['level'].upper()} ({risk['score']}/100)  "
        + " · ".join(f"{f['name']} {f['points']:g}" for f in risk["factors"] if f["points"]),
        "",
    ]
    for severity in ("breaking", "risky", "info"):
        items = [f for f in report.findings if f.severity == severity]
        if items:
            out.append(f"{severity.upper()} ({len(items)})")
            for f in items[:limit]:
                sure = "" if f.confidence == "exact" else f"  [{f.confidence}]"
                out.append(f"  {f.file}:{f.line}  {f.message}{sure}")
            if len(items) > limit:
                out.append(f"  … and {len(items) - limit} more")
            out.append("")
    if report.endpoints:
        out.append("Endpoints: " + " · ".join(f"{e['endpoint']} ({e['status']})" for e in report.endpoints[:limit]))
    if report.areas:
        out.append(
            "Impact by area: "
            + " · ".join(f"{a['area']} {a['direct'] + a['indirect']} ({a['direct']} direct)" for a in report.areas[:8] if a["direct"] + a["indirect"])
        )
    if report.owners:
        out.append("Owners: " + " · ".join(f"{o['owner']} ({o['changed']} changed, {o['impacted']} impacted)" for o in report.owners[:8]))
    if report.tests:
        out.append("Tests that reach the change: " + ", ".join(report.tests[:limit]))
    real = [c for c in report.changes if c.kind != "formatting"]
    if real:
        out.append(f"\nChanges ({len(real)}, plus {len(report.changes) - len(real)} formatting-only)")
        for c in real[:limit]:
            detail = f"{c.before} -> {c.after}" if c.before != c.after else c.note if c.note != label(c.id).rsplit(".", 1)[-1] else ""
            if c.kind in ("renamed", "moved"):
                detail = f"was {label(c.old_id)}" + (f" in {c.old_id.split('::')[0]}" if c.kind == "moved" else "")
            out.append(f"  {KIND_MARK[c.kind]} {c.kind:<10} {c.file}:{c.line}  {label(c.id)}  {detail}".rstrip())
        if len(real) > limit:
            out.append(f"  … and {len(real) - limit} more")
    for w in report.warnings:
        out.append(f"\nnote: {w}")
    return "\n".join(out).rstrip() + "\n"
