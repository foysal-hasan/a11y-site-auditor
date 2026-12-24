"""Saved audits of a site, and what people decided about their findings."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .advice import Advice
from .audit import Finding

NOTICE = (
    "Automated checks find only some accessibility problems. A clean result does not mean the site meets WCAG or the "
    "law. Test with a keyboard, a screen reader and disabled people, and ask a qualified specialist about legal duties."
)
SEVERITIES = ("critical", "serious", "moderate", "minor")


class Status(StrEnum):
    CHECKING = "checking"
    READY = "ready"
    FAILED = "failed"


class AiStatus(StrEnum):
    NONE = "none"
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class AuditInfo:
    id: UUID
    site_id: UUID
    site: str
    status: Status
    page_count: int
    failures: int  # without those that were dismissed
    to_review: int
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class Group:
    """Findings of one rule or on one page."""

    name: str
    failures: int
    to_review: int
    dismissed: int


@dataclass(frozen=True)
class Audit(AuditInfo):
    lang: str | None
    error: str | None
    problems: list[str]  # what could not be checked
    previous: UUID | None
    rules: list[Group]
    pages: list[Group]


@dataclass(frozen=True)
class SavedFinding:
    id: UUID
    finding: Finding
    dismissed: str | None  # the reason
    decided_by: str | None
    ai_status: AiStatus
    ai_run: int
    ai_error: str | None
    advice: Advice | None


@dataclass(frozen=True)
class Comparison:
    old: UUID
    added: list[SavedFinding]
    fixed: list[SavedFinding]
    not_checked: list[SavedFinding]  # on pages that are not in the new audit
    added_count: int
    fixed_count: int
    not_checked_count: int
    unchanged: int
