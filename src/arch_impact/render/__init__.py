"""Report renderers: text for terminals, Markdown for pull requests, Mermaid for the map, JSON for tools,
annotations for GitHub Actions."""

from __future__ import annotations

import json
from dataclasses import asdict

from ..model import Report
from . import github, html, markdown, mermaid, text

FORMATS = ("text", "md", "json", "mermaid", "annotations", "html")


def render(report: Report, fmt: str) -> str:
    if fmt == "json":
        return json.dumps(asdict(report), indent=2, ensure_ascii=False)
    if fmt == "md":
        return markdown.render(report)
    if fmt == "mermaid":
        return mermaid.render(report)
    if fmt == "html":
        return html.render(report)
    if fmt == "annotations":
        return github.render(report)
    return text.render(report)
