"""A Markdown report to share with the people who will do the work."""

from __future__ import annotations

import re
from collections.abc import Sequence
from itertools import groupby

from .audits import NOTICE, Audit, SavedFinding
from .rules import metadata


def markdown(audit: Audit, findings: Sequence[SavedFinding]) -> str:
    active = [f for f in findings if f.dismissed is None]
    counts = f"Failures: {audit.failures}. To review by a person: {audit.to_review}."
    out = [
        "# Accessibility audit", "", f"Site: {_plain(audit.site)}  ", f"Date: {audit.created_at:%Y-%m-%d %H:%M} UTC  ",
        f"Pages checked: {audit.page_count}  ", f"{counts} Dismissed: {len(findings) - len(active)}.", "",
        f"> {NOTICE}", "",
    ]
    if audit.problems:
        out += ["## Not fully checked", "", *(f"- {_plain(p)}" for p in audit.problems), ""]
    for title, review in (("Failures", False), ("To review", True)):
        group = [f for f in active if f.finding.review is review]
        if group:
            out += [f"## {title}", ""]
        for rule, items in groupby(group, key=lambda f: f.finding.rule):
            out += _rule(rule, list(items))
    return "\n".join(out if active else [*out, "No open findings.", ""])


def _rule(name: str, items: Sequence[SavedFinding]) -> list[str]:
    rule = metadata()[name]
    where = f"WCAG {rule.wcag} ({rule.level})" if rule.level else "Best practice"
    out = [
        f"### {rule.title} ({len(items)})", "",
        f"{where}. Severity: {rule.severity}. Affects: {', '.join(rule.people)}.", "", rule.impact, "",
        f"**Fix:** {_plain(rule.fix)}", "",
    ]
    for f in (item.finding for item in items):
        out.append(f"- {_plain(f.page)}{f', line {f.line}' if f.line else ''}: {_plain(f.message)}")
        if f.snippet:
            out += ["", _code(f.snippet), ""]
    return [*out, ""]


def _plain(text: str) -> str:
    """Text from the audited pages must not become links, pictures or HTML in the report."""
    return re.sub(r"([\\`*_\[\]<>|#!~&])", r"\\\1", " ".join(text.split()))


def _code(text: str) -> str:
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}html\n{text}\n{fence}"
