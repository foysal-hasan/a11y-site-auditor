"""Audits in Postgres. Row-level security limits every query to one organization, and every query names it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.a11y_site_auditor.application.ports import Filters
from products.a11y_site_auditor.domain.advice import Advice
from products.a11y_site_auditor.domain.audit import Finding
from products.a11y_site_auditor.domain.audits import (
    AiStatus,
    Audit,
    AuditInfo,
    Comparison,
    Group,
    SavedFinding,
    Status,
)
from products.a11y_site_auditor.domain.intake import is_page
from products.a11y_site_auditor.domain.patches import Patch

DISMISSED = """(SELECT count(*) FROM a11y_site_auditor_decisions d JOIN a11y_site_auditor_findings f
    ON f.org_id = d.org_id AND f.audit_id = a.id AND f.fingerprint = d.fingerprint
    WHERE d.org_id = a.org_id AND d.site_id = a.site_id AND d.reason IS NOT NULL AND f.review = {review})"""
INFO = f"""a.id, a.site_id, s.name AS site, a.status, a.page_count, a.created_by, a.created_at,
    a.failures - {DISMISSED.format(review="false")} AS failures,
    a.to_review - {DISMISSED.format(review="true")} AS to_review"""
AUDITS = """a11y_site_auditor_audits a JOIN a11y_site_auditor_sites s ON s.org_id = a.org_id AND s.id = a.site_id
    WHERE a.org_id = %(org)s"""
FINDING = """f.id, f.fingerprint, f.rule, f.page, f.line, f.start, f.snippet, f.message, f.review, f.data, f.patch,
    f.ai_status, f.ai_run, f.ai_error, f.advice, d.reason, d.decided_by"""
FINDINGS = """a11y_site_auditor_findings f JOIN a11y_site_auditor_audits a ON a.org_id = f.org_id AND a.id = f.audit_id
    LEFT JOIN a11y_site_auditor_decisions d
        ON d.org_id = f.org_id AND d.site_id = a.site_id AND d.fingerprint = f.fingerprint
    WHERE f.org_id = %(org)s"""
IN_AUDIT = """EXISTS (SELECT 1 FROM a11y_site_auditor_findings o
    WHERE o.org_id = f.org_id AND o.audit_id = %(other)s AND o.fingerprint = f.fingerprint)"""
PAGE_IN_AUDIT = """EXISTS (SELECT 1 FROM a11y_site_auditor_files p
    WHERE p.org_id = f.org_id AND p.audit_id = %(other)s AND p.name = f.page AND p.checked)"""


class PostgresAudits(OrganizationStore):
    async def lock_storage(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('a11y_site_auditor:' || %(org)s::text, 0))")

    async def characters(self) -> int:
        row = await self._one(
            "SELECT coalesce(sum(characters), 0)::bigint AS n FROM a11y_site_auditor_audits WHERE org_id = %(org)s"
        )
        return row["n"] if row else 0

    async def add(self, site: str, lang: str | None, upload: bytes, actor: str) -> UUID:
        row = await self._one(
            """WITH site AS (
                   INSERT INTO a11y_site_auditor_sites (org_id, name) VALUES (%(org)s, %(site)s)
                   ON CONFLICT (org_id, lower(name)) DO UPDATE SET name = excluded.name RETURNING id)
               INSERT INTO a11y_site_auditor_audits (org_id, site_id, lang, upload, characters, created_by)
               SELECT %(org)s, id, %(lang)s, %(upload)s, %(characters)s, %(actor)s FROM site RETURNING id""",
            site=site, lang=lang, upload=upload, characters=len(upload), actor=actor,
        )
        assert row is not None  # noqa: S101
        return row["id"]

    async def audit(self, audit_id: UUID) -> Audit | None:
        row = await self._one(
            f"""SELECT {INFO}, a.lang, a.error, a.problems,
                    (SELECT max(b.id::text)::uuid FROM a11y_site_auditor_audits b WHERE b.org_id = a.org_id
                        AND b.site_id = a.site_id AND b.id < a.id AND b.status = 'ready') AS previous
                FROM {AUDITS} AND a.id = %(id)s""",  # noqa: S608
            id=audit_id,
        )
        if row is None:
            return None
        groups = {column: await self._groups(audit_id, column) for column in ("rule", "page")}
        by_page = {g.name: g for g in groups["page"]}
        names = await self._all(
            """SELECT name FROM a11y_site_auditor_files
               WHERE org_id = %(org)s AND audit_id = %(id)s AND checked ORDER BY name""",
            id=audit_id,
        )
        pages = [by_page.get(r["name"]) or Group(r["name"], 0, 0, 0) for r in names]
        return Audit(**{**row, "status": Status(row["status"]), "rules": groups["rule"], "pages": pages})

    async def _groups(self, audit_id: UUID, column: str) -> list[Group]:
        rows = await self._all(
            f"""SELECT f.{column} AS name, count(*) FILTER (WHERE d.reason IS NULL AND NOT f.review) AS failures,
                    count(*) FILTER (WHERE d.reason IS NULL AND f.review) AS to_review,
                    count(*) FILTER (WHERE d.reason IS NOT NULL) AS dismissed
                FROM {FINDINGS} AND f.audit_id = %(id)s GROUP BY 1 ORDER BY min(f.id::text)""",  # noqa: S608
            id=audit_id,
        )
        return [Group(**r) for r in rows]

    async def page(self, before: UUID | None, limit: int) -> list[AuditInfo]:
        older = " AND a.id < %(before)s" if before else ""
        rows = await self._all(
            f"SELECT {INFO} FROM {AUDITS}{older} ORDER BY a.id DESC LIMIT %(limit)s", before=before, limit=limit  # noqa: S608
        )
        return [AuditInfo(**{**r, "status": Status(r["status"])}) for r in rows]

    async def delete(self, audit_id: UUID) -> bool:
        await self.lock_storage()  # A new audit of the same site must not lose its site.
        row = await self._one(
            "DELETE FROM a11y_site_auditor_audits WHERE org_id = %(org)s AND id = %(id)s RETURNING site_id",
            id=audit_id,
        )
        if row is None:
            return False
        await self._changed(
            """DELETE FROM a11y_site_auditor_sites s WHERE s.org_id = %(org)s AND s.id = %(site)s AND NOT EXISTS
                   (SELECT 1 FROM a11y_site_auditor_audits a WHERE a.org_id = %(org)s AND a.site_id = s.id)""",
            site=row["site_id"],
        )
        return True

    async def upload(self, audit_id: UUID) -> bytes | None:
        row = await self._one(
            "SELECT upload FROM a11y_site_auditor_audits WHERE org_id = %(org)s AND id = %(id)s", id=audit_id
        )
        return row["upload"] if row else None

    async def save_files(self, audit_id: UUID, files: Mapping[str, str], problems: Sequence[str]) -> None:
        saved = await self._changed(
            """UPDATE a11y_site_auditor_audits SET upload = NULL, characters = %(characters)s, problems = %(problems)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'checking' AND upload IS NOT NULL""",
            id=audit_id, characters=sum(map(len, files.values())), problems=list(problems),
        )
        if not saved:
            return
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO a11y_site_auditor_files (org_id, audit_id, name, is_style, content)
                   VALUES (%s, %s, %s, %s, %s)""",
                [(self._org, audit_id, name, not is_page(name), text) for name, text in files.items()],
            )

    async def files(self, audit_id: UUID) -> dict[str, str]:
        rows = await self._all(
            "SELECT name, content FROM a11y_site_auditor_files WHERE org_id = %(org)s AND audit_id = %(id)s",
            id=audit_id,
        )
        return {r["name"]: r["content"] for r in rows}

    async def styles(self, audit_id: UUID) -> dict[str, str]:
        rows = await self._all(
            """SELECT name, content FROM a11y_site_auditor_files
               WHERE org_id = %(org)s AND audit_id = %(id)s AND is_style""",
            id=audit_id,
        )
        return {r["name"]: r["content"] for r in rows}

    async def source(self, audit_id: UUID, name: str) -> str | None:
        row = await self._one(
            """SELECT content FROM a11y_site_auditor_files
               WHERE org_id = %(org)s AND audit_id = %(id)s AND name = %(name)s""",
            id=audit_id, name=name,
        )
        return row["content"] if row else None

    async def save_result(
        self, audit_id: UUID, checked: Sequence[str], findings: Sequence[Finding], problems: Sequence[str]
    ) -> None:
        review = sum(f.review for f in findings)
        saved = await self._changed(
            """UPDATE a11y_site_auditor_audits SET status = 'ready', page_count = %(pages)s, failures = %(failures)s,
                   to_review = %(review)s, problems = %(problems)s
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'checking'""",
            id=audit_id, pages=len(checked), failures=len(findings) - review, review=review, problems=list(problems),
        )
        if not saved:
            return
        await self._changed(
            """UPDATE a11y_site_auditor_files SET checked = true
               WHERE org_id = %(org)s AND audit_id = %(id)s AND name = ANY(%(names)s)""",
            id=audit_id, names=list(checked),
        )
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO a11y_site_auditor_findings
                       (org_id, audit_id, fingerprint, rule, page, line, start, snippet, message, review, data, patch)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (self._org, audit_id, f.fingerprint, f.rule, f.page, f.line, f.start, f.snippet, f.message,
                     f.review, Jsonb(f.data), Jsonb(asdict(f.patch)) if f.patch else None)
                    for f in findings
                ],
            )

    async def save_failure(self, audit_id: UUID, error: str) -> None:
        await self._changed(
            """UPDATE a11y_site_auditor_audits SET status = 'failed', error = %(error)s, upload = NULL, characters = 0
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'checking'""",
            id=audit_id, error=error,
        )
        await self._changed(
            """DELETE FROM a11y_site_auditor_files f USING a11y_site_auditor_audits a
               WHERE f.org_id = %(org)s AND f.audit_id = %(id)s AND a.id = f.audit_id AND a.status = 'failed'""",
            id=audit_id,
        )

    async def findings(
        self, audit_id: UUID, filters: Filters, after: UUID | None = None, limit: int | None = None
    ) -> list[SavedFinding]:
        parts = {
            " AND f.rule = %(rule)s": filters.rule, " AND f.page = %(page)s": filters.page,
            " AND f.review = %(review)s": filters.review,
            " AND (d.reason IS NOT NULL) = %(dismissed)s": filters.dismissed,
            " AND f.id > %(after)s": after,
        }
        wanted = "".join(sql for sql, value in parts.items() if value is not None)
        rows = await self._all(
            f"""SELECT {FINDING} FROM {FINDINGS} AND f.audit_id = %(id)s{wanted} ORDER BY f.id LIMIT %(limit)s""",  # noqa: S608
            id=audit_id, after=after, limit=limit, **vars(filters),
        )
        return [_finding(r) for r in rows]

    async def finding(self, audit_id: UUID, finding_id: UUID) -> SavedFinding | None:
        row = await self._one(
            f"SELECT {FINDING} FROM {FINDINGS} AND f.audit_id = %(audit)s AND f.id = %(id)s",  # noqa: S608
            audit=audit_id, id=finding_id,
        )
        return _finding(row) if row else None

    async def dismiss(self, audit_id: UUID, fingerprint: str, reason: str, actor: str) -> bool:
        return await self._changed(
            """INSERT INTO a11y_site_auditor_decisions AS d (org_id, site_id, fingerprint, reason, decided_by)
               SELECT org_id, site_id, %(fingerprint)s, %(reason)s, %(actor)s FROM a11y_site_auditor_audits
               WHERE org_id = %(org)s AND id = %(id)s
               ON CONFLICT (site_id, fingerprint) DO UPDATE
               SET reason = excluded.reason, decided_by = excluded.decided_by, decided_at = now()
               WHERE d.org_id = %(org)s AND d.reason IS NULL""",
            id=audit_id, fingerprint=fingerprint, reason=reason, actor=actor,
        )

    async def reopen(self, audit_id: UUID, fingerprint: str, actor: str) -> bool:
        return await self._changed(
            """UPDATE a11y_site_auditor_decisions d SET reason = NULL, decided_by = %(actor)s, decided_at = now()
               FROM a11y_site_auditor_audits a
               WHERE a.org_id = %(org)s AND a.id = %(id)s AND d.org_id = %(org)s AND d.site_id = a.site_id
                 AND d.fingerprint = %(fingerprint)s AND d.reason IS NOT NULL""",
            id=audit_id, fingerprint=fingerprint, actor=actor,
        )

    async def compare(self, new: UUID, old: UUID, limit: int) -> Comparison:
        added, added_count = await self._difference(new, old, f"NOT {IN_AUDIT}", limit)
        fixed, fixed_count = await self._difference(old, new, f"NOT {IN_AUDIT} AND {PAGE_IN_AUDIT}", limit)
        gone, gone_count = await self._difference(old, new, f"NOT {PAGE_IN_AUDIT}", limit)
        _, unchanged = await self._difference(new, old, IN_AUDIT, 0)
        return Comparison(old, added, fixed, gone, added_count, fixed_count, gone_count, unchanged)

    async def _difference(self, audit: UUID, other: UUID, condition: str, limit: int) -> tuple[list[SavedFinding], int]:
        """Findings that were not dismissed, up to the limit, and how many there are."""
        found = f"FROM {FINDINGS} AND f.audit_id = %(audit)s AND d.reason IS NULL AND {condition}"
        count = await self._one(f"SELECT count(*) AS n {found}", audit=audit, other=other)
        rows = await self._all(
            f"SELECT {FINDING} {found} ORDER BY f.id LIMIT %(limit)s", audit=audit, other=other, limit=limit
        )
        return [_finding(r) for r in rows], count["n"] if count else 0

    async def start_advice(self, audit_id: UUID, finding_id: UUID) -> int | None:
        row = await self._one(
            """UPDATE a11y_site_auditor_findings SET ai_status = 'working', ai_run = ai_run + 1, ai_error = NULL
               WHERE org_id = %(org)s AND audit_id = %(audit)s AND id = %(id)s AND ai_status <> 'working'
               RETURNING ai_run""",
            audit=audit_id, id=finding_id,
        )
        return row["ai_run"] if row else None

    async def save_advice(self, finding_id: UUID, run: int, advice: Advice) -> None:
        await self._finish_advice(finding_id, run, "ready", advice=Jsonb(asdict(advice)))

    async def save_advice_failure(self, finding_id: UUID, run: int, error: str) -> None:
        await self._finish_advice(finding_id, run, "failed", error=error)

    async def _finish_advice(self, finding_id: UUID, run: int, status: str, **values: Any) -> None:
        """Earlier advice stays when a new attempt fails."""
        await self._changed(
            """UPDATE a11y_site_auditor_findings SET ai_status = %(status)s, ai_error = %(error)s,
                   advice = coalesce(%(advice)s, advice)
               WHERE org_id = %(org)s AND id = %(id)s AND ai_run = %(run)s AND ai_status = 'working'""",
            id=finding_id, run=run, status=status, **{"error": None, "advice": None} | values,
        )


def _patch(value: Row | None) -> Patch | None:
    return Patch(**value) if value else None


def _finding(row: Row) -> SavedFinding:
    names = ("fingerprint", "rule", "page", "line", "start", "snippet", "message", "review", "data")
    finding = Finding(**{n: row[n] for n in names}, patch=_patch(row["patch"]))
    raw = row["advice"]
    advice = Advice(raw["explanation"], raw["to_check"], raw["refused"], _patch(raw["patch"])) if raw else None
    return SavedFinding(
        row["id"], finding, row["reason"], row["decided_by"], AiStatus(row["ai_status"]), row["ai_run"],
        row["ai_error"], advice,
    )


@dataclass(frozen=True)
class AuditSession:
    store: PostgresAudits
    jobs: PostgresJobs


class PostgresAuditUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[AuditSession]:
        async with self._database.transaction(org_id) as connection:
            yield AuditSession(PostgresAudits(connection, org_id), PostgresJobs(connection))
