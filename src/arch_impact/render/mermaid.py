"""The impact map as a Mermaid flowchart: changed code on the left, what depends on it to the right,
grouped by area. Capped so it stays readable in a pull request comment."""

from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..model import Hit, Report, area, label

STYLES = (
    "classDef changed fill:#fff3d6,stroke:#b7791f,stroke-width:2px,color:#1f1f1f",
    "classDef broken fill:#fde2e1,stroke:#c53030,stroke-width:2px,color:#1f1f1f",
    "classDef endpoint fill:#e3ecff,stroke:#2b59c3,color:#1f1f1f",
    "classDef test fill:#e5f6e8,stroke:#2f855a,color:#1f1f1f",
    "classDef more fill:#f4f4f5,stroke:#a1a1aa,stroke-dasharray:3 3,color:#52525b",
    "classDef removed fill:#f4f4f5,stroke:#c53030,stroke-dasharray:4 3,color:#52525b",
)


def safe(text: str) -> str:
    """Code-derived text made inert inside a quoted Mermaid label."""
    text = re.sub(r"[\"`<>{}\n\r]", lambda m: {"<": "‹", ">": "›", "{": "(", "}": ")"}.get(m.group(0), "'"), text)
    return text if len(text) <= 42 else text[:41] + "…"


def pick(report: Report, limit: int):
    """The nodes worth drawing, at most `limit`, each with its whole path back to the change.
    Returns (chosen, hits, broken, breaks, changed), or None when nothing is reached or broken."""
    hits = {h.id: h for h in report.impacted}
    renamed = {c.old_id: c.id for c in report.changes if c.old_id}
    breaks = [(renamed.get(f.path[0], f.path[0]), f.path[-1]) for f in report.findings if f.severity == "breaking" and len(f.path) > 1]
    if not any(h.hop > 0 for h in hits.values()) and not breaks:
        return None
    for cause, _ in breaks:  # a removed symbol is no longer in the graph: draw it as a ghost
        if cause not in hits:
            path = cause.split("::")[0]
            line = next((c.line for c in report.changes if c.id == cause), 0)
            hits[cause] = Hit(cause, "removed", path, line, 0, "exact", "", "removed", area(path), False, True)
    changed = {c.id for c in report.changes}
    broken = {f.path[-1] for f in report.findings if f.severity == "breaking" and f.path}
    causes = {cause for cause, _ in breaks}
    # The map shows impact, not the diff: what depends on a change, what a change breaks, and the path
    # back to the change. Changed code that nothing depends on is in the semantic diff list instead.
    targets = [h for h in hits.values() if h.hop > 0 or h.id in broken or h.id in causes or h.id not in changed]
    order = sorted(
        targets, key=lambda h: (h.kind != "endpoint", label(h.id).startswith("PAGE "), h.id not in broken, h.confidence != "exact", h.hop, h.id)
    )  # API endpoints first, then pages, then code with breaking findings, then the nearest and surest
    chosen: dict[str, Hit] = {}
    for hit in order:
        chain = []
        while hit is not None and hit.id not in chosen:
            chain.append(hit)
            hit = hits.get(hit.via) if hit.via else None
        if len(chosen) + len(chain) <= limit:
            chosen.update((h.id, h) for h in chain)
    return chosen, hits, broken, breaks, changed


def render(report: Report, limit: int = 40) -> str:
    """The flowchart source, or "" when the change reaches nothing and breaks nothing."""
    picked = pick(report, limit)
    if picked is None:
        return ""
    chosen, hits, broken, breaks, changed = picked
    names = {nid: f"n{i}" for i, nid in enumerate(chosen)}
    groups: dict[str, list[Hit]] = defaultdict(list)
    for hit in chosen.values():
        groups["Endpoints" if hit.kind == "endpoint" else hit.area].append(hit)
    hidden = Counter("Endpoints" if h.kind == "endpoint" else h.area for h in hits.values() if h.id not in chosen and h.hop > 0)
    elsewhere = {group: n for group, n in hidden.items() if group not in groups}  # areas with nothing on the map
    if elsewhere:  # fold them into one box instead of one box each
        groups["other areas"] = []
        hidden["other areas"] = sum(elsewhere.values())
    lines = ["flowchart LR"]
    for g, (group, members) in enumerate(sorted(groups.items())):
        lines.append(f'  subgraph g{g}["{safe(group)}"]')
        for hit in members:
            text = label(hit.id) + (" (gone)" if hit.kind == "removed" else "")
            shape = f'(["{safe(text)}"])' if hit.kind == "endpoint" else f'["{safe(text)}"]'
            if hit.kind in ("endpoint", "removed"):
                style = hit.kind
            elif hit.id in broken or (hit.hop == 0 and hit.id not in changed):
                style = "broken"
            else:
                style = "changed" if hit.hop == 0 else "test" if hit.test else ""
            lines.append(f"    {names[hit.id]}{shape}" + (f":::{style}" if style else ""))
        if hidden.get(group):
            where = f" in {len(elsewhere)} areas" if group == "other areas" and len(elsewhere) > 1 else ""
            lines.append(f'    more{g}["+{hidden[group]} more{where}"]:::more')
        lines.append("  end")
    for hit in chosen.values():
        if hit.via in names:
            lines.append(f"  {names[hit.via]} {'-->' if hit.confidence == 'exact' else '-.->'} {names[hit.id]}")
    for cause, victim in dict.fromkeys(breaks):
        if cause in names and victim in names and chosen[victim].via != cause:
            lines.append(f"  {names[cause]} -. breaks .-> {names[victim]}")
    return "\n".join(lines + ["  " + s for s in STYLES])
