"""Runs every rule on one page, gives each finding a stable identity and proposes tested fixes."""

from __future__ import annotations

import hashlib
import time
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

from bs4 import Tag

from foundation.domain.errors import InvalidInput

from .css import attr
from .page import Page
from .patches import Patch, propose
from .rules import CHECKS, Hit

MAX_TAG = 2_000  # characters; a longer tag is shown in part and gets no fix
MAX_MESSAGE = 500
MAX_FINDINGS = 1_000  # for one page
PATCH_SECONDS = 6  # Each fix is tested by checking the page again, which can be slow.
TOO_DEEP = "It is nested too deeply."


@dataclass
class Finding:
    fingerprint: str
    rule: str
    page: str
    line: int  # 0 for the whole page
    start: int  # character offset of the tag, or -1
    snippet: str
    message: str
    review: bool
    data: dict[str, Any] = field(default_factory=dict)
    patch: Patch | None = None

    @property
    def is_whole_tag(self) -> bool:
        return self.start >= 0 and len(self.snippet) <= MAX_TAG


def _identity(page: Page, hit: Hit) -> str:
    """What the element is, not where it is or how it is styled. Moving it, or fixing another problem on it, must
    not make an old finding look new."""
    t = hit.tag
    if t is None:
        return hit.message
    if t.name in ("html", "body"):
        return t.name  # Their text is the whole page, so any edit would make an old finding look new.
    key = next((f"{a}={attr(t, a)}" for a in ("id", "name", "for", "src", "href", "onclick") if attr(t, a)), "")
    return f"{t.name}|{key}|{'' if key else page.text(t)[:80]}"


def audit_page(page: Page) -> list[Finding]:
    findings: list[Finding] = []
    seen: Counter[str] = Counter()
    for rule, check in CHECKS.items():
        for hit in check(page):
            key = f"{rule}|{page.name}|{_identity(page, hit)}"
            seen[key] += 1
            fingerprint = hashlib.sha256(f"{key}|{seen[key]}".encode()).hexdigest()[:16]
            snippet, line, start = _place(page, hit.tag)
            findings.append(Finding(
                fingerprint, rule, page.name, line, start, snippet, hit.message[:MAX_MESSAGE], hit.review, hit.data
            ))
    return findings


def _place(page: Page, tag: Tag | None) -> tuple[str, int, int]:
    if tag is None:
        return "", 0, -1
    source = page.tag_source(tag)
    snippet = source if len(source) <= MAX_TAG else source[:MAX_TAG] + "…"
    return snippet, tag.sourceline or 0, page.offset(tag)


def count_by_rule(findings: Iterable[Finding]) -> Counter[str]:
    return Counter(f.rule for f in findings)


def problems_after(page: Page, finding: Finding, before: Counter[str], source: str) -> list[str]:
    """Checks the edited page. Returns the reasons to refuse the edit, if any."""
    after = count_by_rule(audit_page(Page(page.name, source, page.sheets)))
    problems = [] if after[finding.rule] < before[finding.rule] else ["The problem is still there after the edit."]
    return problems + [f"The edit causes a new problem: {r}." for r, n in after.items() if n > before[r]]


def audit_source(argument: dict[str, Any]) -> dict[str, Any]:
    """Runs in a separate process, because a hostile page can need any amount of time."""
    def work() -> dict[str, Any]:
        page = Page(argument["name"], argument["source"], argument["sheets"])
        findings = audit_page(page)
        shown, before = findings[:MAX_FINDINGS], count_by_rule(findings)
        deadline = time.process_time() + PATCH_SECONDS
        for f in shown:
            if f.start < 0 or f.is_whole_tag:
                patch = propose(page, f, argument["lang"]) if time.process_time() < deadline else None
                if patch and not problems_after(page, f, before, patch.apply(page.source)):
                    f.patch = patch
        return {
            "findings": [asdict(f) for f in shown], "left_out": len(findings) - len(shown),
            "missing": list(dict.fromkeys(m[:200] for m in page.styles.missing)),
        }
    return _limited(work)


def _limited[T](work: Callable[[], T]) -> T:
    try:
        return work()
    except RecursionError as e:
        raise InvalidInput(TOO_DEEP) from e


def check_new_tag(argument: dict[str, Any]) -> list[str]:
    """Runs in a separate process: checks the page with a tag that the AI proposed."""
    def work() -> list[str]:
        page = Page(argument["name"], argument["source"], argument["sheets"])
        finding = Finding(**argument["finding"])
        patch = Patch(finding.start, finding.snippet, argument["new_tag"], "")
        return problems_after(page, finding, count_by_rule(audit_page(page)), patch.apply(page.source))
    return _limited(work)
