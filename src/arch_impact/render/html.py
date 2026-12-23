"""The impact map as one self-contained HTML page: a transit map that runs from the change, through the
code that depends on it, to the endpoints.

Every changed symbol starts a line; each station is a symbol that depends on it, one column per link.
It works without JavaScript: filters, tabs and the theme are CSS (`:has`), the side panel is `:target`.
The script only adds path highlighting, keyboard travel between stations and the sliding tab pill.
All code-derived text is escaped, and a hash-based Content-Security-Policy blocks anything else.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections import defaultdict
from html import escape

from .. import __version__
from ..model import Hit, Report, label
from .mermaid import pick

LIMIT = 160  # stations on the map; the rest are in the lists below it
COL_W, ROW_H, TOP, LEFT = 236, 50, 66, 26
LINES = 8  # line colours, c0..c7 in the stylesheet
SEVERITIES = ("breaking", "risky", "info")
RANK = {"breaking": 0, "risky": 1, "info": 2}


def e(value) -> str:
    return escape(str(value), quote=True)


def prose(message: str) -> str:
    """A finding's message, escaped, with its `code` spans set as <code>."""
    return re.sub(r"`([^`]*)`", r"<code>\1</code>", e(message))


def short(text: str, n: int = 26) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def render(report: Report) -> str:
    m = Map(report)
    script = SCRIPT
    style = STYLE + m.filter_css()
    csp = (
        f"default-src 'none'; style-src '{_sha(style)}'; script-src '{_sha(script)}'; "
        "base-uri 'none'; form-action 'none'"
    )
    body = "\n".join([m.header(), m.lead(), m.controls(), m.board(), m.tabs(), m.footer()])
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{csp}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>arch-impact · {e(report.risk['level'])} risk · {e(report.base)} → {e(report.head)}</title>\n"
        f"<style>{style}</style>\n</head>\n<body>\n"
        '<input type="checkbox" id="theme-light" class="sr" aria-label="Light theme">\n'
        f"{body}\n<script>{script}</script>\n</body>\n</html>\n"
    )


def _sha(text: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


class Map:
    """Lays the stations and lines out once; the page sections read from it."""

    def __init__(self, report: Report):
        self.r = report
        picked = pick(report, LIMIT)
        self.chosen, hits, self.broken, breaks, self.changed = picked or ({}, {}, set(), [], set())
        self.hits: dict[str, Hit] = hits
        self.breaks = list(dict.fromkeys(breaks))
        self.ids = {nid: f"n{i}" for i, nid in enumerate(self.chosen)}
        self.change_of = {}
        for c in report.changes:
            self.change_of.setdefault(c.id, c)
            if c.old_id:
                self.change_of.setdefault(c.old_id, c)
        self.cause_of = {victim: cause for cause, victim in self.breaks}
        self.findings_on: dict[str, list] = defaultdict(list)
        for f in report.findings:
            target = f.path[-1] if f.path else f.change
            if target in self.chosen:
                self.findings_on[target].append(f)
        self.users: dict[str, list[Hit]] = defaultdict(list)
        for h in self.chosen.values():
            if h.via in self.chosen:
                self.users[h.via].append(h)
        self.area_ids = {a: f"a{i}" for i, a in enumerate(sorted({self._area(h) for h in self.chosen.values()}))}
        self._layout()

    # layout

    def _root(self, h: Hit) -> str:
        seen = set()
        while h.via and h.via in self.hits and h.id not in seen:
            seen.add(h.id)
            h = self.hits[h.via]
        return h.id

    def _area(self, h: Hit) -> str:
        return "Endpoints" if h.kind == "endpoint" else h.area

    def _layout(self) -> None:
        chosen = self.chosen
        self.root = {nid: self._root(h) for nid, h in chosen.items()}
        # a symbol broken by a removed one hangs off that ghost, one column to its right
        shift = {nid: 1 if self.root[nid] in self.cause_of and self.root[nid] not in self.changed else 0 for nid in chosen}
        code = [h for h in chosen.values() if h.kind != "endpoint"]
        self.last = max((h.hop + shift[h.id] for h in code), default=0) + 1
        self.col = {nid: self.last if h.kind == "endpoint" else h.hop + shift[nid] for nid, h in chosen.items()}
        roots = sorted({self.cause_of.get(r, r) for r in self.root.values()}, key=lambda r: (r not in self.cause_of.values(), r))
        colour = {r: i % LINES for i, r in enumerate(roots)}
        self.colour = {nid: colour.get(self.cause_of.get(self.root[nid], self.root[nid]), 0) for nid in chosen}
        # every station hangs off one other (its `via`, or the removed symbol it breaks on), so the map is a
        # forest: leaves take rows depth-first and a parent sits level with its first child, so lines run straight
        kids: dict[str, list[str]] = defaultdict(list)
        for nid, h in chosen.items():
            parent = h.via if h.via in chosen else self.cause_of.get(nid)
            if parent in chosen and self.col[parent] < self.col[nid]:
                kids[parent].append(nid)
        has_parent = {k for ks in kids.values() for k in ks}
        order = lambda nid: (RANK.get(self._sev(nid), 3), chosen[nid].kind == "endpoint", nid)  # noqa: E731
        self.slot: dict[str, int] = {}
        row = 0
        stack = [(nid, False) for nid in sorted((n for n in chosen if n not in has_parent), key=order, reverse=True)]
        while stack:  # iterative depth-first walk: deep chains can't hit the recursion limit
            nid, done = stack.pop()
            children = sorted(kids.get(nid, []), key=order)
            if done:
                self.slot[nid] = self.slot[children[0]]
            elif not children:
                self.slot[nid] = row
                row += 1
            else:
                stack.append((nid, True))
                stack.extend((k, False) for k in reversed(children))
        rows = max(self.slot.values(), default=0) + 1
        self.width = LEFT + (self.last + 1) * COL_W + 40
        self.height = TOP + rows * ROW_H + 12

    def _xy(self, nid: str) -> tuple[int, int]:
        return LEFT + self.col[nid] * COL_W + 10, TOP + self.slot[nid] * ROW_H + 12

    def _sev(self, nid: str) -> str:
        found = self.findings_on.get(nid)
        return min((f.severity for f in found), key=RANK.get) if found else ""

    # sections

    def header(self) -> str:
        r = self.r
        score, level = r.risk["score"], r.risk["level"]
        dash = round(2 * 3.14159 * 26 * score / 100, 1)
        return f"""<header class="top">
  <a class="mark" href="#map"><span class="dot"></span>arch-impact</a>
  <p class="range"><code>{e(r.base)}</code><span aria-hidden="true">→</span><code>{e(r.head)}</code></p>
  <div class="risk lvl-{e(level)}" role="img" aria-label="Risk {score} of 100, {e(level)}">
    <svg viewBox="0 0 64 64" aria-hidden="true"><circle class="track" cx="32" cy="32" r="26"/>
      <circle class="arc" cx="32" cy="32" r="26" stroke-dasharray="{dash} 400"/></svg>
    <span class="score">{score}</span><span class="lvl">{e(level)} risk</span>
  </div>
  <label class="theme" for="theme-light"><span class="sr">Switch theme</span><span class="sun" aria-hidden="true"></span></label>
</header>"""

    def lead(self) -> str:
        r = self.r
        breaking = [f for f in r.findings if f.severity == "breaking"]
        risky = sum(f.severity == "risky" for f in r.findings)
        downstream = sum(1 for h in r.impacted if h.hop > 0 and h.kind != "endpoint")
        endpoints = len(r.endpoints)
        if breaking:
            title = f"{len(breaking)} thing{'s' if len(breaking) != 1 else ''} will break"
        elif risky:
            title = f"Nothing breaks. {risky} thing{'s' if risky != 1 else ''} to review"
        else:
            title = "Nothing breaks"
        facts = (
            f"{r.stats['symbols_changed']} symbols changed · {downstream} depend on them · "
            f"{endpoints} endpoint{'s' if endpoints != 1 else ''} · {len(r.tests)} test file{'s' if len(r.tests) != 1 else ''} reach the change"
        )
        cards = []
        for f in breaking[:6]:
            target = f.path[-1] if f.path else ""
            link = f' href="#d-{self.ids[target]}"' if target in self.ids else ""
            tag = "a" if link else "div"
            cards.append(
                f'<{tag} class="card sev-breaking" data-sev="breaking"{link}><span class="where">{e(f.file)}:{f.line}</span>'
                f'<span class="msg">{prose(f.message)}</span>{"<span class=go>Show on map →</span>" if link else ""}</{tag}>'
            )
        more = f'<p class="more">and {len(breaking) - 6} more in Findings below</p>' if len(breaking) > 6 else ""
        cards = f'<div class="cards">{"".join(cards)}</div>{more}' if cards else ""
        return f"""<section class="lead" aria-labelledby="lead-title">
  <p class="eyebrow">Impact of this change</p>
  <h1 id="lead-title">{e(title)}</h1>
  <p class="facts">{e(facts)}</p>
  {cards}
</section>"""

    def controls(self) -> str:
        present = {h.confidence for h in self.chosen.values()}
        hops = sorted({h.hop for h in self.chosen.values() if h.hop > 0})
        counts = {s: sum(f.severity == s for f in self.r.findings) for s in SEVERITIES}
        groups = []
        groups.append(self._chips("Findings", [(f"f-sev-{s}", s, counts[s], True) for s in SEVERITIES]))
        groups.append(self._chips("Links", [(f"f-conf-{c}", c, None, True) for c in ("exact", "likely", "possible") if c in present]))
        if len(hops) > 1:
            radios = [(f"f-depth-{d}", f"{d} link{'s' if d != 1 else ''}") for d in hops[:-1]] + [("f-depth-all", "all")]
            items = "".join(
                f'<input type="radio" name="depth" id="{i}" class="sr"{" checked" if i == "f-depth-all" else ""}><label for="{i}" class="chip">{e(t)}</label>'
                for i, t in radios
            )
            groups.append(f'<div class="group" role="group" aria-label="Depth"><span class="gl">Depth</span>{items}</div>')
        if len(self.area_ids) > 1:
            groups.append(self._chips("Areas", [(f"f-area-{aid[1:]}", name, None, True) for name, aid in self.area_ids.items()]))
        if any(h.test for h in self.chosen.values()):
            groups.append(self._chips("Show", [("f-tests", "tests", None, True)]))
        return f'<nav class="controls" aria-label="Filters">{"".join(groups)}</nav>'

    def _chips(self, title: str, items) -> str:
        if not items:
            return ""
        chips = "".join(
            f'<input type="checkbox" id="{i}" class="sr"{" checked" if on else ""}>'
            f'<label for="{i}" class="chip">{e(text)}{f"<span class=n>{n}</span>" if n is not None else ""}</label>'
            for i, text, n, on in items
        )
        return f'<div class="group" role="group" aria-label="{e(title)}"><span class="gl">{e(title)}</span>{chips}</div>'

    def filter_css(self) -> str:
        rules = [
            f':root:has(#f-sev-{s}:not(:checked)) [data-sev="{s}"]:not(.st){{display:none}}'
            f':root:has(#f-sev-{s}:not(:checked)) .st[data-sev="{s}"] .alert{{opacity:0}}'
            for s in SEVERITIES
        ]
        off = [f':root:has(#f-conf-{c}:not(:checked)) :is(.st,.ln)[data-conf="{c}"]' for c in ("exact", "likely", "possible")]
        hops = sorted({h.hop for h in self.chosen.values() if h.hop > 0})
        for d in hops[:-1]:
            deeper = ",".join(f'[data-hop="{h}"]' for h in hops if h > d)
            off.append(f":root:has(#f-depth-{d}:checked) :is(.st,.ln):is({deeper})")
        off += [f':root:has(#f-area-{aid[1:]}:not(:checked)) :is(.st,.ln)[data-area="{aid}"]' for aid in self.area_ids.values()]
        off.append(':root:has(#f-tests:not(:checked)) :is(.st,.ln)[data-test="1"]')
        return "\n".join(rules) + "\n" + ",\n".join(off) + "{opacity:.08;pointer-events:none}\n"

    def board(self) -> str:
        details = "".join(self.detail(nid) for nid in self.chosen)
        return f"""<main class="board" id="map">
  <div class="map-wrap" tabindex="-1">
    {self.svg()}
  </div>
  <aside class="panel" aria-label="Details" aria-live="polite">
    {self.default_panel()}
    {details}
  </aside>
</main>"""

    def svg(self) -> str:
        if not self.chosen:
            return '<div class="empty"><p class="eyebrow">Quiet line</p><p>Nothing else in the repo depends on what changed, and nothing breaks.</p></div>'
        heads = []
        for col in range(self.last + 1):
            name = "Changed" if col == 0 else "Endpoints" if col == self.last else f"{col} link{'s' if col != 1 else ''} away"
            heads.append(f'<text class="colhead" x="{LEFT + col * COL_W}" y="24">{e(name)}</text>')
        lines = []
        for nid, h in self.chosen.items():
            if h.via in self.chosen:
                lines.append(self._line(h.via, nid, f"conf-{h.confidence}"))
        for cause, victim in self.breaks:
            if cause in self.chosen and victim in self.chosen and self.chosen[victim].via != cause:
                lines.append(self._line(cause, victim, "breaks"))
        stations = [self._station(nid, h) for nid, h in self.chosen.items()]
        hidden = sum(1 for h in self.hits.values() if h.hop > 0 and h.id not in self.chosen)
        note = f'<text class="colhead" x="{LEFT}" y="{self.height - 4}">+{hidden} more not drawn: see the lists below</text>' if hidden else ""
        return (
            f'<svg class="map" viewBox="0 0 {self.width} {self.height}" width="{self.width}" height="{self.height}" role="group" aria-label="Impact map">'
            f'<g class="heads">{"".join(heads)}</g><g class="lines">{"".join(lines)}</g><g class="stations">{"".join(stations)}</g>{note}</svg>'
        )

    def _line(self, source: str, target: str, kind: str) -> str:
        (x1, y1), (x2, y2) = self._xy(source), self._xy(target)
        fan = len(self.users.get(source, ())) > 2
        if x2 > x1 and y2 != y1 and (fan or abs(y2 - y1) > 2 * ROW_H):  # a fan or a long drop shares a trunk, with rounded bends
            t, r, sign = x1 + 24, 12, 1 if y2 > y1 else -1
            d = f"M{x1} {y1}H{t - r}Q{t} {y1} {t} {y1 + sign * r}V{y2 - sign * r}Q{t} {y2} {t + r} {y2}H{x2}"
        elif x2 > x1:  # transit style: level, a 45° run, level again
            run = min(abs(y2 - y1), max(0, x2 - x1 - 40))
            mid = (x1 + x2) / 2
            d = f"M{x1} {y1}H{mid - run / 2:.1f}L{mid + run / 2:.1f} {y2}H{x2}"
        else:  # same column: loop out to the right
            d = f"M{x1} {y1}C{x1 + 70} {y1} {x2 + 70} {y2} {x2} {y2}"
        h = self.chosen[target]
        return (
            f'<path class="ln c{self.colour[target]} {kind}" d="{d}" data-from="{self.ids[source]}" data-to="{self.ids[target]}" '
            f'data-hop="{h.hop}" data-conf="{h.confidence}" data-area="{self.area_ids[self._area(h)]}" data-test="{int(h.test)}"/>'
        )

    def _station(self, nid: str, h: Hit) -> str:
        x, y = self._xy(nid)
        sid = self.ids[nid]
        text = label(nid) + (" (gone)" if h.kind == "removed" else "")
        sev = self._sev(nid)
        changed = h.hop == 0 and nid in self.changed
        kind = "endpoint" if h.kind == "endpoint" else "ghost" if h.kind == "removed" else "changed" if changed else "test" if h.test else "code"
        if kind == "endpoint":
            w = min(200, 16 + 7 * len(short(text, 24)))
            mark = f'<rect class="term" x="{x - 8}" y="{y - 11}" width="{w}" height="22" rx="11"/>'
            words = f'<text x="{x + 2}" y="{y + 4}">{e(short(text, 24))}</text>'
        else:
            r = 7 if kind in ("changed", "ghost") else 5
            mark = f'<circle class="dot" cx="{x}" cy="{y}" r="{r}"/>'
            words = f'<text x="{x - 6}" y="{y - 15}">{e(short(text))}</text>'  # above the track, never on it
        alert = f'<circle class="alert" cx="{x}" cy="{y}" r="12"/>' if sev == "breaking" or nid in self.broken else ""
        where = f"{h.file}:{h.line}" if h.line else h.file
        state = "changed" if changed else "removed" if kind == "ghost" else f"{h.hop} link{'s' if h.hop != 1 else ''} away"
        aria = f"{text}, {h.kind}, {state}, {where}" + (f", {sev}" if sev else "")
        sev_attr = f' data-sev="{sev}"' if sev else ""
        via = f' data-via="{self.ids[h.via]}"' if h.via in self.ids else (f' data-via="{self.ids[self.cause_of[nid]]}"' if self.cause_of.get(nid) in self.ids else "")
        return (
            f'<a class="st k-{kind} c{self.colour[nid]}" id="st-{sid}" href="#d-{sid}" data-id="{sid}" data-col="{self.col[nid]}" '
            f'data-hop="{h.hop}" data-conf="{h.confidence}" data-area="{self.area_ids[self._area(h)]}" data-test="{int(h.test)}"'
            f'{sev_attr}{via} aria-label="{e(aria)}">'
            f"<title>{e(text)} · {e(where)}</title>{alert}{mark}{words}</a>"
        )

    def default_panel(self) -> str:
        return """<section class="detail-default">
  <p class="eyebrow">How to read it</p>
  <h2>Follow a line from the change</h2>
  <p>Each changed symbol starts a line. Every station to its right depends on it, one link per column, and
  the last column is the endpoints it can reach. Pick a station to see why it is on the map.</p>
  <ul class="legend">
    <li><span class="lg k-changed"></span>changed in this pull request</li>
    <li><span class="lg k-code"></span>depends on a change</li>
    <li><span class="lg k-alert"></span>breaks</li>
    <li><span class="lg k-endpoint"></span>endpoint</li>
    <li><span class="lg ln-solid"></span>followed through imports</li>
    <li><span class="lg ln-dash"></span>likely: inferred from types</li>
  </ul>
  <p class="keys">Keys: <kbd>Tab</kbd> to a station, <kbd>←</kbd> <kbd>→</kbd> along its line, <kbd>↑</kbd> <kbd>↓</kbd> in its column, <kbd>Esc</kbd> to close.</p>
</section>"""

    def detail(self, nid: str) -> str:
        h, sid = self.chosen[nid], self.ids[nid]
        text = label(nid) + (" (gone)" if h.kind == "removed" else "")
        change = self.change_of.get(nid)
        state = (
            f"changed · {change.kind}" if change and h.hop == 0 else "removed" if h.kind == "removed"
            else f"{h.hop} link{'s' if h.hop != 1 else ''} away · {h.confidence}"
        )
        parts = [
            f'<section class="detail c{self.colour[nid]}" id="d-{sid}" aria-labelledby="h-{sid}" tabindex="-1">',
            '<a class="close" href="#map" aria-label="Close details">×</a>',
            f'<p class="eyebrow"><span class="sw c{self.colour[nid]}"></span>{e(h.kind)} · {e(state)}</p>',
            f'<h2 id="h-{sid}"><code>{e(text)}</code></h2>',
            f'<p class="loc"><code>{e(h.file)}{f":{h.line}" if h.line else ""}</code></p>',
        ]
        if change and change.before and change.after and change.before != change.after:
            parts.append(f'<p class="k">Signature</p><pre class="sig before"><span>was</span>{e(change.before)}</pre><pre class="sig after"><span>now</span>{e(change.after)}</pre>')
        elif change and (change.note or change.old_id):
            note = change.note or ""
            if change.old_id and change.old_id != change.id:
                note = f"was {label(change.old_id)} in {change.old_id.split('::')[0]}"
            parts.append(f'<p class="note">{e(note)}</p>')
        found = sorted(self.findings_on.get(nid, []), key=lambda f: RANK[f.severity])
        if found:
            rows = "".join(f'<li class="sev-{f.severity}" data-sev="{f.severity}"><span class="sv">{f.severity}</span>{prose(f.message)}</li>' for f in found)
            parts.append(f'<p class="k">Findings</p><ul class="flist">{rows}</ul>')
        trail = self._trail(nid)
        if len(trail) > 1:
            parts.append(f'<p class="k">Why it is on the map</p><ol class="trail">{"".join(trail)}</ol>')
        users = sorted(self.users.get(nid, []), key=lambda u: (u.kind == "endpoint", u.file, u.at))
        if users:
            rows = "".join(
                f'<li><a href="#d-{self.ids[u.id]}"><code>{e(label(u.id))}</code></a><span>{e(u.reason)} it'
                f'{f" at {e(u.file)}:{u.at}" if u.at else ""}</span></li>'
                for u in users[:30]
            )
            parts.append(f'<p class="k">Used by ({len(users)})</p><ul class="uses">{rows}</ul>')
        parts.append("</section>")
        return "".join(parts)

    def _trail(self, nid: str) -> list[str]:
        chain, seen = [nid], {nid}
        while True:
            h = self.chosen[chain[-1]]
            parent = h.via if h.via in self.chosen else self.cause_of.get(chain[-1])
            if not parent or parent in seen:
                break
            chain.append(parent)
            seen.add(parent)
        out = []
        for i, step in enumerate(reversed(chain)):
            h = self.chosen[step]
            if i == 0:
                how = "removed" if h.kind == "removed" else f"changed · {self.change_of[step].kind}" if step in self.change_of else "start"
            elif h.via != chain[len(chain) - i]:
                how = "breaks: it still points at it"
            else:
                how = f"{h.reason} it" + (f" at {h.file}:{h.at}" if h.at else "") + ("" if h.confidence == "exact" else f" · {h.confidence}")
            out.append(f'<li><a href="#d-{self.ids[step]}"><code>{e(label(step))}</code></a><span>{e(how)}</span></li>')
        return out

    def tabs(self) -> str:
        r = self.r
        panes = [
            ("findings", f"Findings ({len(r.findings)})", self._findings()),
            ("changes", f"Changes ({sum(c.kind != 'formatting' for c in r.changes)})", self._changes()),
            ("endpoints", f"Endpoints ({len(r.endpoints)})", self._endpoints()),
            ("areas", "Areas and owners", self._areas()),
            ("risk", "Risk", self._risk()),
        ]
        radios = "".join(f'<input type="radio" name="tab" id="tab-{k}" class="sr"{" checked" if i == 0 else ""}>' for i, (k, _, _) in enumerate(panes))
        labels = "".join(f'<label for="tab-{k}" class="tab" id="tl-{k}">{e(t)}</label>' for k, t, _ in panes)
        bodies = "".join(f'<div class="pane" id="pane-{k}" role="region" aria-labelledby="tl-{k}">{b}</div>' for k, _, b in panes)
        return f'<section class="lists">{radios}<div class="tabbar"><span class="pill" aria-hidden="true"></span>{labels}</div>{bodies}</section>'

    def _station_link(self, nid: str) -> str:
        return f' <a class="onmap" href="#d-{self.ids[nid]}">on map</a>' if nid in self.ids else ""

    def _findings(self) -> str:
        if not self.r.findings:
            return '<p class="none">No findings.</p>'
        rows = []
        for f in self.r.findings:
            target = f.path[-1] if f.path else f.change
            sure = "" if f.confidence == "exact" else f' <span class="conf">{e(f.confidence)}</span>'
            rows.append(
                f'<li class="sev-{f.severity}" data-sev="{f.severity}"><span class="sv">{f.severity}</span>'
                f'<span class="body">{prose(f.message)}{sure}</span><code class="at">{e(f.file)}:{f.line}</code>{self._station_link(target)}</li>'
            )
        return f'<ul class="rows">{"".join(rows)}</ul>'

    def _changes(self) -> str:
        real = [c for c in self.r.changes if c.kind != "formatting"]
        if not real:
            return '<p class="none">Only formatting changed.</p>'
        rows = []
        for c in real:
            if c.kind in ("renamed", "moved"):
                detail = f"was <code>{e(label(c.old_id))}</code>" + (f" in <code>{e(c.old_id.split('::')[0])}</code>" if c.kind == "moved" else "")
            elif c.before != c.after:
                detail = f"<code>{e(c.before)}</code> → <code>{e(c.after)}</code>"
            else:
                detail = e(c.note) if c.note and c.note != label(c.id).rsplit(".", 1)[-1] else ""
            rows.append(
                f'<tr><td><span class="kind k-{e(c.kind)}">{e(c.kind)}</span></td><td><code>{e(label(c.id))}</code>{self._station_link(c.id)}</td>'
                f"<td><code>{e(c.file)}:{c.line}</code></td><td>{detail}</td></tr>"
            )
        return f'<table><thead><tr><th>Kind</th><th>Symbol</th><th>Where</th><th>Detail</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'

    def _endpoints(self) -> str:
        if not self.r.endpoints:
            return '<p class="none">No endpoint is reached by this change.</p>'
        rows = "".join(
            f'<tr><td><code>{e(x["endpoint"])}</code>{self._station_link("endpoint::" + x["endpoint"])}</td>'
            f'<td><span class="kind st-{e(x["status"])}">{e(x["status"])}</span></td><td>{"<code>" + e(x["via"]) + "</code>" if x.get("via") else ""}</td>'
            f'<td><code>{e(x["file"])}:{x["line"]}</code></td></tr>'
            for x in self.r.endpoints
        )
        return f'<table><thead><tr><th>Endpoint</th><th>Status</th><th>Through</th><th>Where</th></tr></thead><tbody>{rows}</tbody></table>'

    def _areas(self) -> str:
        out = []
        if self.r.areas:
            rows = "".join(f'<tr><td><code>{e(a["area"])}</code></td><td>{a["changed"]}</td><td>{a["direct"]}</td><td>{a["indirect"]}</td></tr>' for a in self.r.areas)
            out.append(f'<table><thead><tr><th>Area</th><th>Changed</th><th>Direct</th><th>Indirect</th></tr></thead><tbody>{rows}</tbody></table>')
        if self.r.owners:
            rows = "".join(
                f'<tr><td><code>{e(o["owner"])}</code></td><td>{o["changed"]}</td><td>{o["impacted"]}</td><td>{e(", ".join(o["areas"]))}</td></tr>'
                for o in self.r.owners
            )
            out.append(f'<table><thead><tr><th>Owner</th><th>Changed files</th><th>Impacted files</th><th>Areas</th></tr></thead><tbody>{rows}</tbody></table>')
        if self.r.tests:
            out.append('<p class="k">Tests that reach the change</p><ul class="plain">' + "".join(f"<li><code>{e(t)}</code></li>" for t in self.r.tests) + "</ul>")
        return "".join(out) or '<p class="none">Nothing outside the changed files.</p>'

    def _risk(self) -> str:
        rows = "".join(
            f'<li><span class="fn">{e(f["name"])}</span><svg class="bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">'
            f'<rect class="bg" width="100" height="6" rx="3"/><rect class="fg" width="{max(0.0, min(100.0, 100 * f["value"])):.0f}" height="6" rx="3"/></svg>'
            f'<span class="pts">{f["points"]:g} / {100 * f["weight"]:g}</span><span class="dt">{e(f["detail"])}</span></li>'
            for f in self.r.risk["factors"]
        )
        return f'<ul class="factors">{rows}</ul><p class="none">Any breaking finding raises the score to at least 51 (high).</p>'

    def footer(self) -> str:
        notes = "".join(f"<li>{e(w)}</li>" for w in self.r.warnings)
        limits = f'<details class="limits"><summary>Limits of this analysis ({len(self.r.warnings)})</summary><ul>{notes}</ul></details>' if notes else ""
        return f"""<footer class="foot">{limits}
  <p>arch-impact {e(__version__)} · <code>{e(self.r.base)}</code> → <code>{e(self.r.head)}</code> · merge base <code>{e(self.r.merge_base[:12])}</code>
  · links matched by name only are hidden unless the report was made with <code>--all</code></p>
</footer>"""


STYLE = r"""
:root{color-scheme:dark;--bg:#0b0e13;--bg2:#10141b;--ink:#e9edf3;--ink2:#a3adbd;--ink3:#6b7587;--line:rgba(255,255,255,.08);
--glass:rgba(20,25,33,.72);--glass2:rgba(255,255,255,.035);--accent:#f5a524;--bad:#ff5a5f;--warn:#f59e0b;--note:#60a5fa;
--ease:cubic-bezier(.16,1,.3,1);--shadow:0 1px 0 rgba(255,255,255,.04) inset,0 10px 30px -12px rgba(0,0,0,.6),0 2px 6px rgba(0,0,0,.25);
--sans:"Avenir Next","Segoe UI Variable Display","Segoe UI","Helvetica Neue",Helvetica,system-ui,sans-serif;
--mono:ui-monospace,"Cascadia Code","SF Mono",Menlo,Consolas,monospace}
.c0{--c:#f5a524}.c1{--c:#38bdf8}.c2{--c:#a78bfa}.c3{--c:#34d399}.c4{--c:#fb7185}.c5{--c:#fb923c}.c6{--c:#60a5fa}.c7{--c:#facc15}
:root:has(#theme-light:checked){color-scheme:light;--bg:#f4f2ec;--bg2:#ebe8df;--ink:#15181d;--ink2:#4a5160;--ink3:#7d8492;--line:rgba(20,24,32,.1);
--glass:rgba(255,255,255,.78);--glass2:rgba(20,24,32,.03);--bad:#d92d33;--warn:#b45309;--note:#2563eb;
--shadow:0 1px 0 rgba(255,255,255,.8) inset,0 12px 28px -14px rgba(30,30,40,.35),0 2px 6px rgba(30,30,40,.08)}
:root:has(#theme-light:checked) :is(.c0){--c:#d97706}:root:has(#theme-light:checked) .c1{--c:#0284c7}:root:has(#theme-light:checked) .c2{--c:#7c3aed}
:root:has(#theme-light:checked) .c3{--c:#059669}:root:has(#theme-light:checked) .c4{--c:#e11d48}:root:has(#theme-light:checked) .c5{--c:#ea580c}
:root:has(#theme-light:checked) .c6{--c:#2563eb}:root:has(#theme-light:checked) .c7{--c:#ca8a04}
*{box-sizing:border-box}
html{background:var(--bg)}
body{margin:0;color:var(--ink);font:15px/1.55 var(--sans);-webkit-font-smoothing:antialiased;min-height:100vh;
background:radial-gradient(1200px 500px at 15% -10%,rgba(245,165,36,.07),transparent 60%),
linear-gradient(var(--line) 1px,transparent 1px) 0 0/100% 44px,var(--bg);transition:background-color .45s var(--ease),color .45s var(--ease)}
code,pre,kbd{font-family:var(--mono);font-size:.86em}
a{color:inherit}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;opacity:0}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:6px}
.eyebrow,.k,.gl,.colhead{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--ink3);font-weight:600}
.top{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:20px;padding:14px 28px;background:var(--glass);
backdrop-filter:blur(18px) saturate(1.4);-webkit-backdrop-filter:blur(18px) saturate(1.4);border-bottom:1px solid var(--line)}
.mark{display:flex;align-items:center;gap:9px;font-weight:700;letter-spacing:-.01em;text-decoration:none}
.mark .dot{width:12px;height:12px;border-radius:50%;border:3px solid var(--accent);background:var(--bg)}
.range{margin:0;display:flex;gap:8px;align-items:center;color:var(--ink2);min-width:0;overflow:hidden}
.range code{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:28ch}
.risk{margin-left:auto;display:grid;grid-template-columns:40px auto;grid-template-rows:auto auto;column-gap:10px;align-items:center}
.risk svg{grid-row:span 2;width:40px;height:40px;transform:rotate(-90deg)}
.risk .track{fill:none;stroke:var(--line);stroke-width:7}
.risk .arc{fill:none;stroke:var(--note);stroke-width:7;stroke-linecap:round;animation:dial 1.1s var(--ease) both}
.risk.lvl-medium .arc{stroke:var(--warn)}.risk.lvl-high .arc,.risk.lvl-critical .arc{stroke:var(--bad)}
.risk .score{font-weight:700;font-size:18px;line-height:1}.risk .lvl{font-size:12px;color:var(--ink2);text-transform:capitalize}
@keyframes dial{from{stroke-dasharray:0 400}}
.theme{width:38px;height:22px;border-radius:11px;border:1px solid var(--line);background:var(--glass2);position:relative;cursor:pointer}
.theme .sun{position:absolute;top:3px;left:3px;width:14px;height:14px;border-radius:50%;background:var(--ink2);transition:transform .3s var(--ease)}
:root:has(#theme-light:checked) .theme .sun{transform:translateX(16px);background:var(--accent)}
:root:has(#theme-light:focus-visible) .theme{outline:2px solid var(--accent);outline-offset:3px}
.lead{padding:44px 28px 8px;max-width:1240px;animation:rise .6s var(--ease) both}
.lead h1{margin:6px 0 6px;font-size:clamp(32px,4.4vw,54px);line-height:1.02;letter-spacing:-.035em;font-weight:700}
.lead .facts{margin:0;color:var(--ink2)}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:12px;margin-top:22px}
.card{display:flex;flex-direction:column;gap:6px;padding:14px 16px;border-radius:16px;background:var(--glass);border:1px solid var(--line);
box-shadow:var(--shadow);text-decoration:none;border-left:3px solid var(--bad);transition:transform .25s var(--ease),border-color .25s var(--ease)}
a.card:hover{transform:translateY(-2px)}a.card:active{transform:scale(.97)}
.card .where{font:12px var(--mono);color:var(--ink3)}.card .go{font-size:12px;color:var(--bad);font-weight:600}
.more{color:var(--ink3);font-size:13px}
.controls{display:flex;flex-wrap:wrap;gap:10px 22px;padding:14px 28px;align-items:center}
.group{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.gl{margin-right:4px}
.chip{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:999px;border:1px solid var(--line);background:var(--glass);
color:var(--ink3);font-size:13px;cursor:pointer;user-select:none;backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
transition:background-color .2s var(--ease),color .2s var(--ease),border-color .2s var(--ease),transform .15s var(--ease)}
.chip:active{transform:scale(.97)}
.chip .n{font-size:11px;padding:0 6px;border-radius:999px;background:var(--glass2)}
input:checked+.chip{color:var(--ink);border-color:color-mix(in srgb,var(--accent) 45%,var(--line));background:color-mix(in srgb,var(--accent) 12%,var(--glass))}
input:focus-visible+.chip,input:focus-visible+.tab{outline:2px solid var(--accent);outline-offset:2px}
.board{display:grid;grid-template-columns:minmax(0,1fr) 400px;gap:18px;padding:6px 28px 24px;align-items:start}
.map-wrap{overflow:auto;border-radius:22px;background:var(--glass2);border:1px solid var(--line);padding:10px 6px;min-height:240px;outline:none}
svg.map{display:block;font-family:var(--sans)}
.colhead{fill:var(--ink3)}
.ln{fill:none;stroke:var(--c);stroke-width:4;stroke-linecap:round;stroke-linejoin:round;opacity:.9;transition:opacity .3s var(--ease),stroke-width .3s var(--ease)}
.ln.conf-likely{stroke-dasharray:2 7}.ln.conf-possible{stroke-dasharray:1 5;stroke-width:2.5}
.ln.breaks{stroke:var(--bad);stroke-width:2.5;stroke-dasharray:6 6}
.st{cursor:pointer;outline:none;transition:opacity .3s var(--ease)}
.st text{fill:var(--ink);font-size:13px;font-weight:550;paint-order:stroke;stroke:var(--bg);stroke-width:4px;stroke-linejoin:round}
.st .dot{fill:var(--bg);stroke:var(--c);stroke-width:3.5;transition:r .25s var(--ease)}
.st.k-changed .dot{stroke-width:4.5;fill:var(--ink)}
.st.k-ghost .dot{stroke:var(--bad);stroke-dasharray:3 3}.st.k-ghost text{fill:var(--ink3);text-decoration:line-through}
.st.k-test .dot{stroke-dasharray:2 2}.st.k-test text{fill:var(--ink2);font-weight:450}
.st .term{fill:var(--bg2);stroke:var(--c);stroke-width:2.5}
.st .alert{fill:none;stroke:var(--bad);stroke-width:2.5;transition:opacity .3s var(--ease)}
.st:hover .dot,.st:focus-visible .dot{r:8}
.st:focus-visible text{fill:var(--accent)}
.st:focus-visible .term{stroke-width:4}
.map-wrap.focus .ln:not(.on),.map-wrap.focus .st:not(.on){opacity:.22}
.map-wrap.focus .ln.on{stroke-width:5.5;opacity:1}
.empty{padding:60px 30px;text-align:center;color:var(--ink2)}
.panel{position:sticky;top:86px;max-height:calc(100vh - 104px);overflow:auto;border-radius:22px;background:var(--glass);border:1px solid var(--line);
box-shadow:var(--shadow);backdrop-filter:blur(18px) saturate(1.4);-webkit-backdrop-filter:blur(18px) saturate(1.4)}
.detail,.detail-default{padding:22px 22px 24px}
.detail{display:none;position:relative;outline:none}
.detail:target{display:block;animation:open .45s var(--ease) both;transform-origin:var(--ox,0) var(--oy,0)}
.panel:has(.detail:target) .detail-default{display:none}
html.js .detail:target{display:none;animation:none}
html.js .detail.open{display:block;animation:open .45s var(--ease) both;transform-origin:0 var(--oy,0)}
html.js .detail.closing{display:block;animation:close .25s ease-in both}
html.js .panel:has(.detail:target) .detail-default{display:block}
html.js .panel:has(.detail.open,.detail.closing) .detail-default{display:none}
@keyframes open{from{opacity:0;transform:translateY(28px) scale(.96)}}
@keyframes close{to{opacity:0;transform:translateY(10px) scale(.98)}}
@keyframes rise{from{opacity:0;transform:translateY(36px)}}
.detail h2,.detail-default h2{margin:6px 0 2px;font-size:24px;letter-spacing:-.02em;line-height:1.15;word-break:break-word}
.detail h2 code{font-size:1em}
.loc{margin:0 0 10px;color:var(--ink2)}
.close{position:absolute;top:14px;right:16px;width:30px;height:30px;display:grid;place-items:center;border-radius:50%;text-decoration:none;
font-size:20px;color:var(--ink2);background:var(--glass2);border:1px solid var(--line)}
.close:hover{color:var(--ink)}
.sw{display:inline-block;width:10px;height:10px;border-radius:50%;background:var(--c);margin-right:8px;vertical-align:0}
.k{margin:18px 0 8px}
.sig{margin:0 0 6px;padding:10px 12px;border-radius:12px;background:var(--glass2);border:1px solid var(--line);white-space:pre-wrap;word-break:break-word}
.sig span{display:block;font:600 10px var(--sans);letter-spacing:.14em;text-transform:uppercase;color:var(--ink3);margin-bottom:3px}
.sig.before{opacity:.75;text-decoration:line-through;text-decoration-color:color-mix(in srgb,var(--bad) 60%,transparent)}
.sig.before span{text-decoration:none}
.sig.after{border-color:color-mix(in srgb,var(--accent) 40%,var(--line))}
.note{color:var(--ink2)}
.flist,.trail,.uses,.rows,.plain,.factors{list-style:none;margin:0;padding:0}
.flist li{padding:8px 10px;border-radius:10px;background:var(--glass2);margin-bottom:6px;border-left:3px solid var(--note)}
.sv{display:inline-block;font:700 10px var(--sans);letter-spacing:.12em;text-transform:uppercase;margin-right:8px;color:var(--note)}
.sev-breaking{border-left-color:var(--bad)!important}.sev-breaking .sv{color:var(--bad)}
.sev-risky{border-left-color:var(--warn)!important}.sev-risky .sv{color:var(--warn)}
.trail{counter-reset:t;position:relative}
.trail li{position:relative;padding:0 0 12px 26px}
.trail li::before{content:"";position:absolute;left:5px;top:6px;width:10px;height:10px;border-radius:50%;border:3px solid var(--c);background:var(--bg)}
.trail li:not(:last-child)::after{content:"";position:absolute;left:10px;top:18px;bottom:-4px;width:3px;margin-left:-1px;background:var(--c);opacity:.5}
.trail li:last-child::before{background:var(--c)}
.trail span,.uses span{display:block;font-size:13px;color:var(--ink2)}
.uses li{padding:6px 0;border-bottom:1px solid var(--line)}
.trail a,.uses a{text-decoration:none}.trail a:hover code,.uses a:hover code{color:var(--accent)}
.legend{list-style:none;padding:0;margin:16px 0;display:grid;gap:8px;font-size:14px;color:var(--ink2)}
.lg{display:inline-block;vertical-align:middle;margin-right:10px;width:14px;height:14px;border-radius:50%}
.lg.k-changed{background:var(--ink);border:4px solid var(--accent)}.lg.k-code{border:3px solid var(--accent)}
.lg.k-alert{border:2.5px solid var(--bad)}.lg.k-endpoint{width:26px;border-radius:7px;border:2.5px solid var(--accent);background:var(--bg2)}
.lg.ln-solid,.lg.ln-dash{width:26px;height:0;border-radius:0;border-top:4px solid var(--accent)}.lg.ln-dash{border-top-style:dotted}
.keys{font-size:13px;color:var(--ink3)}
kbd{padding:1px 6px;border-radius:6px;border:1px solid var(--line);background:var(--glass2)}
.lists{padding:6px 28px 30px;max-width:1400px}
.tabbar{position:relative;display:inline-flex;flex-wrap:wrap;gap:2px;padding:4px;border-radius:999px;background:var(--glass);border:1px solid var(--line);
box-shadow:var(--shadow);margin-bottom:16px}
.tab{position:relative;z-index:1;padding:7px 16px;border-radius:999px;cursor:pointer;font-size:14px;color:var(--ink2);transition:color .2s var(--ease)}
.pill{position:absolute;z-index:0;top:4px;left:0;height:35px;width:0;border-radius:999px;background:color-mix(in srgb,var(--accent) 16%,var(--glass2));
border:1px solid color-mix(in srgb,var(--accent) 40%,transparent);opacity:0}
html.js .pill{opacity:1}
.pane{display:none;animation:fade .45s var(--ease) both}
@keyframes fade{from{opacity:0;transform:translateY(8px)}}
#tab-findings:checked~.tabbar #tl-findings,#tab-changes:checked~.tabbar #tl-changes,#tab-endpoints:checked~.tabbar #tl-endpoints,
#tab-areas:checked~.tabbar #tl-areas,#tab-risk:checked~.tabbar #tl-risk{color:var(--ink)}
html:not(.js) #tab-findings:checked~.tabbar #tl-findings,html:not(.js) #tab-changes:checked~.tabbar #tl-changes,html:not(.js) #tab-endpoints:checked~.tabbar #tl-endpoints,
html:not(.js) #tab-areas:checked~.tabbar #tl-areas,html:not(.js) #tab-risk:checked~.tabbar #tl-risk{background:color-mix(in srgb,var(--accent) 16%,transparent)}
#tab-findings:checked~#pane-findings,#tab-changes:checked~#pane-changes,#tab-endpoints:checked~#pane-endpoints,
#tab-areas:checked~#pane-areas,#tab-risk:checked~#pane-risk{display:block}
.rows li{display:grid;grid-template-columns:86px minmax(0,1fr) auto auto;gap:6px 14px;align-items:baseline;padding:10px 14px;border-radius:12px;
background:var(--glass2);border-left:3px solid var(--note);margin-bottom:6px}
.rows .at{color:var(--ink3);font-size:12px;white-space:nowrap}
.onmap{font-size:12px;color:var(--accent);text-decoration:none;white-space:nowrap}.onmap:hover{text-decoration:underline}
.conf{font-size:11px;color:var(--ink3);border:1px solid var(--line);border-radius:999px;padding:0 6px}
table{width:100%;border-collapse:collapse;margin-bottom:18px;font-size:14px}
th{text-align:left;font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--ink3);font-weight:600;padding:8px 10px;border-bottom:1px solid var(--line)}
td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top;word-break:break-word}
.kind{font-size:12px;padding:1px 8px;border-radius:999px;background:var(--glass2);border:1px solid var(--line);white-space:nowrap}
.k-removed,.st-removed,.st-moved{color:var(--bad)}.k-added{color:#34d399}.k-signature{color:var(--warn)}
.factors li{display:grid;grid-template-columns:90px 160px 70px minmax(0,1fr);gap:14px;align-items:center;padding:7px 0;border-bottom:1px solid var(--line);font-size:14px}
.bar{width:160px;height:6px}.bar .bg{fill:var(--glass2)}.bar .fg{fill:var(--accent)}
.fn{text-transform:capitalize}.pts{font-family:var(--mono);font-size:12px;color:var(--ink2)}.dt{color:var(--ink2)}
.none{color:var(--ink3)}
.foot{padding:10px 28px 40px;color:var(--ink3);font-size:13px}
.limits summary{cursor:pointer;color:var(--ink2)}
@media (max-width:1000px){.board{grid-template-columns:1fr}.panel{position:static;max-height:none}
.rows li{grid-template-columns:1fr}.factors li{grid-template-columns:1fr 1fr}.top{flex-wrap:wrap}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
@media print{:root,:root:has(#theme-light:checked){color-scheme:light;--bg:#fff;--bg2:#f3f3f3;--ink:#111;--ink2:#444;--ink3:#666;--line:#ddd;--glass:#fff;--glass2:#f6f6f6;--shadow:none}
body{background:#fff}.top{position:static}.theme,.controls,.close,.tabbar{display:none}
.board{grid-template-columns:1fr}.panel{position:static;max-height:none;box-shadow:none}.map-wrap{overflow:visible}
.pane{display:block!important;break-inside:avoid-page}.detail{display:none!important}}
"""

SCRIPT = r"""
(() => {
  const root = document.documentElement;
  root.classList.add('js');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const wrap = document.querySelector('.map-wrap');
  const panel = document.querySelector('.panel');
  const theme = document.getElementById('theme-light');
  const st = (id) => document.getElementById('st-' + id);
  let open = null;

  try { theme.checked = localStorage.getItem('arch-impact-theme') === 'light'; } catch (_) {}
  theme.addEventListener('change', () => { try { localStorage.setItem('arch-impact-theme', theme.checked ? 'light' : 'dark'); } catch (_) {} });

  // the chain of stations from the change to `id`, and the lines between them
  function trail(id) {
    const ids = [];
    for (let cur = id, guard = 0; cur && guard < 64; guard++) { ids.unshift(cur); cur = st(cur)?.dataset.via; }
    return ids;
  }

  function highlight(id) {
    wrap.querySelectorAll('.on').forEach((n) => n.classList.remove('on'));
    if (!id) { wrap.classList.remove('focus'); return; }
    const ids = trail(id);
    wrap.classList.add('focus');
    ids.forEach((n) => st(n)?.classList.add('on'));
    // and everything downstream of it, without the draw-in
    for (let todo = [id], seen = new Set(ids); todo.length;) {
      const cur = todo.pop();
      wrap.querySelectorAll(`.st[data-via="${cur}"]`).forEach((s) => {
        wrap.querySelector(`.ln[data-from="${cur}"][data-to="${s.dataset.id}"]`)?.classList.add('on');
        if (!seen.has(s.dataset.id)) { seen.add(s.dataset.id); s.classList.add('on'); todo.push(s.dataset.id); }
      });
    }
    ids.slice(1).forEach((n, i) => {
      const line = wrap.querySelector(`.ln[data-from="${ids[i]}"][data-to="${n}"]`);
      if (!line) return;
      line.classList.add('on');
      if (reduce.matches || line.classList.contains('conf-likely') || line.classList.contains('conf-possible') || line.classList.contains('breaks')) return;
      const len = line.getTotalLength();
      line.style.strokeDasharray = `${len}`;
      const anim = line.animate([{ strokeDashoffset: len }, { strokeDashoffset: 0 }],
        { duration: 450, delay: i * 70, easing: 'cubic-bezier(0.16, 1, 0.3, 1)', fill: 'backwards' });
      anim.onfinish = anim.oncancel = () => { line.style.strokeDasharray = ''; };
    });
  }

  function show(id, fromStation) {
    const next = id && document.getElementById('d-' + id);
    if (open && open !== next) {
      const old = open;
      old.classList.remove('open');
      if (!reduce.matches && !next) {
        old.classList.add('closing');
        setTimeout(() => old.classList.remove('closing'), 250);
      }
    }
    open = next || null;
    if (next) {
      const s = st(id);
      if (s) {  // the panel grows from the height of the station it belongs to
        const y = s.getBoundingClientRect().top - panel.getBoundingClientRect().top;
        next.style.setProperty('--oy', `${Math.max(0, y)}px`);
      }
      next.classList.add('open');
      panel.scrollTop = 0;
      if (!fromStation) next.focus({ preventScroll: true });
    }
    highlight(id);
    history.replaceState(null, '', id ? '#d-' + id : location.pathname + location.search);
  }

  document.addEventListener('click', (ev) => {
    const a = ev.target.closest('a[href^="#d-"], a.close');
    if (!a || ev.metaKey || ev.ctrlKey || ev.shiftKey) return;
    ev.preventDefault();
    if (a.classList.contains('close')) { const back = open && st(open.id.slice(2)); show(null); back?.focus(); return; }
    const id = a.getAttribute('href').slice(3);
    const inMap = a.classList.contains('st');
    show(id, inMap);
    if (!inMap) st(id)?.scrollIntoView({ block: 'center', inline: 'center', behavior: reduce.matches ? 'auto' : 'smooth' });
  });

  // keyboard travel: along the line with left/right, through the column with up/down
  wrap.addEventListener('keydown', (ev) => {
    const cur = ev.target.closest('.st');
    if (!cur) return;
    const live = (n) => n && getComputedStyle(n).pointerEvents !== 'none';
    let next = null;
    if (ev.key === 'ArrowLeft') next = st(cur.dataset.via);
    else if (ev.key === 'ArrowRight') next = [...wrap.querySelectorAll(`.st[data-via="${cur.dataset.id}"]`)].find(live);
    else if (ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
      const col = [...wrap.querySelectorAll(`.st[data-col="${cur.dataset.col}"]`)].filter(live);
      next = col[col.indexOf(cur) + (ev.key === 'ArrowUp' ? -1 : 1)];
    } else if (ev.key === ' ') { ev.preventDefault(); show(cur.dataset.id, true); return; }
    if (next && live(next)) { ev.preventDefault(); next.focus(); }
  });
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !open) return;
    const back = st(open.id.slice(2));
    show(null);
    back?.focus();
  });

  // filtered-out stations leave the tab order too
  const sync = () => wrap.querySelectorAll('.st').forEach((s) => {
    s.setAttribute('tabindex', getComputedStyle(s).pointerEvents === 'none' ? '-1' : '0');
  });
  document.querySelector('.controls')?.addEventListener('change', () => requestAnimationFrame(sync));
  sync();

  // one pill slides between the tabs on a spring (stiffness 420, damping 38)
  const bar = document.querySelector('.tabbar');
  const pill = bar?.querySelector('.pill');
  if (pill) {
    let x = 0, w = 0, vx = 0, vw = 0, tx = 0, tw = 0, y = 0, raf = 0, last = 0;
    const target = () => {
      const on = document.querySelector('input[name="tab"]:checked');
      const label = on && bar.querySelector(`label[for="${on.id}"]`);
      if (!label) return;
      tx = label.offsetLeft; tw = label.offsetWidth; y = label.offsetTop - 4;  // the bar can wrap onto two rows
    };
    const step = (t) => {
      const dt = Math.min(0.032, (t - (last || t)) / 1000 || 0.016); last = t;
      vx += (420 * (tx - x) - 38 * vx) * dt; x += vx * dt;
      vw += (420 * (tw - w) - 38 * vw) * dt; w += vw * dt;
      pill.style.transform = `translate(${x}px, ${y}px)`; pill.style.width = `${w}px`;
      if (Math.abs(tx - x) + Math.abs(tw - w) + Math.abs(vx) + Math.abs(vw) > 0.3) raf = requestAnimationFrame(step);
      else { x = tx; w = tw; pill.style.transform = `translate(${x}px, ${y}px)`; pill.style.width = `${w}px`; raf = 0; last = 0; }
    };
    const move = (instant) => {
      target();
      if (instant || reduce.matches) { x = tx; w = tw; vx = vw = 0; step(performance.now()); return; }
      if (!raf) raf = requestAnimationFrame(step);
    };
    document.querySelectorAll('input[name="tab"]').forEach((r) => r.addEventListener('change', () => move(false)));
    addEventListener('resize', () => move(true));
    move(true);
  }

  const start = location.hash.startsWith('#d-') && location.hash.slice(3);
  if (start && document.getElementById('d-' + start)) show(start, false);
})();
"""
