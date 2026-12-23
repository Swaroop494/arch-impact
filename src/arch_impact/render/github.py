"""GitHub Actions workflow commands: one annotation per breaking or risky finding, on its file and line."""

from __future__ import annotations

from ..model import Report

LEVEL = {"breaking": "error", "risky": "warning"}


def escape(text: str, prop: bool = False) -> str:
    """Workflow-command escaping, so code-derived text can't end the line or start a new command."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if prop else text


def render(report: Report, limit: int = 10) -> str:
    """GitHub shows at most 10 errors and 10 warnings per step, so the rest stay in the report."""
    lines = []
    for severity, level in LEVEL.items():
        for f in [f for f in report.findings if f.severity == severity][:limit]:
            props = f"file={escape(f.file, True)},line={max(f.line, 1)},title={escape(f'arch-impact {f.rule}', True)}"
            lines.append(f"::{level} {props}::{escape(f.message)}")
    return "\n".join(lines) + ("\n" if lines else "")
