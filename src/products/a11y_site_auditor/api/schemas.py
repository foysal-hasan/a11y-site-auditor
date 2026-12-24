"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from foundation.api.text import Text
from products.a11y_site_auditor.domain.audits import NOTICE, AiStatus, Comparison, SavedFinding, Status

LANGUAGE = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}$"


class FromObject(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RuleOut(FromObject):
    title: str
    wcag: str
    level: str
    severity: Literal["critical", "serious", "moderate", "minor"]
    people: list[str]
    impact: str
    fix: str


class AuditInfoOut(FromObject):
    id: UUID
    site: str
    status: Status
    page_count: int
    failures: int = Field(description="Without those that were dismissed")
    to_review: int = Field(description="A person must decide whether these are failures")
    created_by: str
    created_at: datetime


class GroupOut(FromObject):
    name: str
    failures: int
    to_review: int
    dismissed: int


class AuditOut(AuditInfoOut):
    lang: str | None
    error: str | None
    problems: list[str] = Field(description="What could not be checked")
    previous: UUID | None = Field(description="The audit of this site before this one")
    rules: list[GroupOut]
    pages: list[GroupOut]
    notice: str = NOTICE


class PatchOut(FromObject):
    start: int
    old: str
    new: str
    check: str = Field(description="What a person should confirm")


class AdviceOut(FromObject):
    explanation: str
    to_check: str
    refused: list[str] = Field(description="Why the AI's code change was refused, if it was")
    patch: PatchOut | None


class FindingOut(BaseModel):
    id: UUID
    fingerprint: str = Field(description="The same in every audit of the site while the element stays")
    rule: str
    page: str
    line: int = Field(description="0 when the problem is about the whole page")
    snippet: str
    message: str
    review: bool = Field(description="True when a person must decide whether it is a failure")
    patch: PatchOut | None = Field(description="Tested by checking the changed page")
    dismissed: str | None = Field(description="Why it is not a problem")
    decided_by: str | None
    ai_status: AiStatus
    ai_error: str | None
    advice: AdviceOut | None

    @classmethod
    def of(cls, saved: SavedFinding) -> FindingOut:
        f = saved.finding
        return cls(
            id=saved.id, fingerprint=f.fingerprint, rule=f.rule, page=f.page, line=f.line, snippet=f.snippet,
            message=f.message, review=f.review, patch=PatchOut.model_validate(f.patch) if f.patch else None,
            dismissed=saved.dismissed, decided_by=saved.decided_by, ai_status=saved.ai_status,
            ai_error=saved.ai_error, advice=AdviceOut.model_validate(saved.advice) if saved.advice else None,
        )


class DecisionIn(BaseModel):
    reason: Text | None = Field(max_length=500, description="Why this is not a problem, or null to reopen it")


class ComparisonOut(BaseModel):
    old: UUID
    added: list[FindingOut] = Field(description="The first of them; `added_count` has the number")
    fixed: list[FindingOut]
    not_checked: list[FindingOut] = Field(description="Earlier findings on pages that are not in the new audit")
    added_count: int
    fixed_count: int
    not_checked_count: int
    unchanged: int

    @classmethod
    def of(cls, c: Comparison) -> ComparisonOut:
        lists = {name: [FindingOut.of(f) for f in getattr(c, name)] for name in ("added", "fixed", "not_checked")}
        return cls(**{**vars(c), **lists})
