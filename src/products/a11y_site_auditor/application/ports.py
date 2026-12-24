"""Storage for audits, and the process that reads hostile files. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.a11y_site_auditor.domain.advice import Advice
from products.a11y_site_auditor.domain.audit import Finding
from products.a11y_site_auditor.domain.audits import Audit, AuditInfo, Comparison, SavedFinding


@dataclass(frozen=True)
class Filters:
    """Which findings to list. None means all."""

    rule: str | None = None
    page: str | None = None
    review: bool | None = None
    dismissed: bool | None = None


@dataclass(frozen=True)
class Unpacked:
    files: dict[str, str]
    problems: list[str]


@dataclass(frozen=True)
class CheckedPage:
    findings: list[Finding]
    left_out: int  # findings above the limit for one page
    missing: list[str]  # stylesheets that were not read


class SiteReader(Protocol):
    """Every method raises InvalidInput if a file needs too much time or memory."""

    async def unpack(self, upload: bytes) -> Unpacked: ...
    async def check(self, name: str, source: str, styles: Mapping[str, str], lang: str | None) -> CheckedPage: ...
    async def check_new_tag(
        self, finding: Finding, new_tag: str, source: str, styles: Mapping[str, str]
    ) -> list[str]:
        """Reasons to refuse the tag."""


class AuditStore(Protocol):
    async def plan(self) -> str: ...
    async def lock_storage(self) -> None: ...
    async def characters(self) -> int: ...
    async def add(self, site: str, lang: str | None, upload: bytes, actor: str) -> UUID: ...
    async def audit(self, audit_id: UUID) -> Audit | None: ...
    async def page(self, before: UUID | None, limit: int) -> list[AuditInfo]: ...
    async def delete(self, audit_id: UUID) -> bool:
        """A site goes with its last audit."""

    async def upload(self, audit_id: UUID) -> bytes | None:
        """What was uploaded. It is only kept until its files are saved."""

    async def save_files(self, audit_id: UUID, files: Mapping[str, str], problems: Sequence[str]) -> None: ...
    async def files(self, audit_id: UUID) -> dict[str, str]: ...
    async def styles(self, audit_id: UUID) -> dict[str, str]: ...
    async def source(self, audit_id: UUID, name: str) -> str | None: ...
    async def save_result(
        self, audit_id: UUID, checked: Sequence[str], findings: Sequence[Finding], problems: Sequence[str]
    ) -> None:
        """Only while the audit is being worked on."""

    async def save_failure(self, audit_id: UUID, error: str) -> None:
        """Only while the audit is being worked on."""

    async def findings(
        self, audit_id: UUID, filters: Filters, after: UUID | None = None, limit: int | None = None
    ) -> list[SavedFinding]: ...
    async def finding(self, audit_id: UUID, finding_id: UUID) -> SavedFinding | None: ...
    async def dismiss(self, audit_id: UUID, fingerprint: str, reason: str, actor: str) -> bool:
        """For this and later audits of the site. False if it is dismissed already."""

    async def reopen(self, audit_id: UUID, fingerprint: str, actor: str) -> bool:
        """False if it is open already."""

    async def compare(self, new: UUID, old: UUID, limit: int) -> Comparison: ...

    async def start_advice(self, audit_id: UUID, finding_id: UUID) -> int | None:
        """Return the new run number, or None if the AI is working on this finding already."""

    async def save_advice(self, finding_id: UUID, run: int, advice: Advice) -> None: ...
    async def save_advice_failure(self, finding_id: UUID, run: int, error: str) -> None: ...


class AuditUnit(Protocol):
    @property
    def store(self) -> AuditStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class AuditUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[AuditUnit]: ...


