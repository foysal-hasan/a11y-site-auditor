"""Uploading a site and checking its pages in the background."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping, Sequence
from uuid import UUID

from foundation.domain.errors import InvalidInput, LimitReached, NotFound
from foundation.domain.plans import PLANS
from products.a11y_site_auditor.domain.audit import Finding
from products.a11y_site_auditor.domain.audits import SEVERITIES, Audit, AuditInfo, Status
from products.a11y_site_auditor.domain.intake import MAX_PROBLEMS, NO_PAGES, is_page, pack
from products.a11y_site_auditor.domain.rules import metadata

from .ports import AuditStore, AuditUnits, CheckedPage, SiteReader

AUDIT_JOB = "a11y_site_auditor.audit"
STORAGE_ITEM = 50_000  # Characters of pages that count as one item of a plan's storage.
MAX_FINDINGS = 5_000
PARALLEL = 2  # pages of one audit
SECONDS = 400  # A job must end before its lease does. Pages that are left then are reported.
NO_AUDIT = "There is no such audit."


async def existing(store: AuditStore, audit_id: UUID) -> Audit:
    audit = await store.audit(audit_id)
    if audit is None:
        raise NotFound(NO_AUDIT)
    return audit


class Auditing:
    def __init__(self, units: AuditUnits, reader: SiteReader, seconds: float = SECONDS):
        self._units, self._reader, self._seconds = units, reader, seconds

    async def add(
        self, org_id: UUID, site: str, lang: str | None, files: Sequence[tuple[str, bytes]], actor: str
    ) -> Audit:
        if not site.strip():
            raise InvalidInput("Give the site a name. Audits with the same name are compared.")
        upload = await asyncio.to_thread(pack, files)
        async with self._units(org_id) as unit:
            await _check_storage(unit.store, len(upload))
            audit_id = await unit.store.add(" ".join(site.split()), lang, upload, actor)
            await unit.jobs.add(AUDIT_JOB, {"audit_id": str(audit_id)}, org_id)
            return await existing(unit.store, audit_id)

    async def work(self, org_id: UUID, audit_id: UUID) -> None:
        async with self._units(org_id) as unit:
            audit, upload = await unit.store.audit(audit_id), await unit.store.upload(audit_id)
        if audit is None or audit.status is not Status.CHECKING:
            return
        if upload is not None:
            try:
                await self._unpack(org_id, audit_id, upload)
            except (InvalidInput, LimitReached) as e:
                await self._fail(org_id, audit_id, e.message)
                return
        async with self._units(org_id) as unit:
            files, audit = await unit.store.files(audit_id), await unit.store.audit(audit_id)
        if audit is None:
            return
        checked, problems = await self._check(files, audit.lang)
        findings = sorted((f for page in checked.values() for f in page.findings), key=_importance)
        if len(findings) > MAX_FINDINGS:
            problems.append(f"Only the {MAX_FINDINGS:,} most important of {len(findings):,} findings were kept.")
        async with self._units(org_id) as unit:
            await unit.store.save_result(
                audit_id, list(checked), findings[:MAX_FINDINGS], [*audit.problems, *problems][:2 * MAX_PROBLEMS]
            )

    async def _unpack(self, org_id: UUID, audit_id: UUID, upload: bytes) -> None:
        unpacked = await self._reader.unpack(upload)
        if not any(is_page(name) for name in unpacked.files):
            raise InvalidInput(" ".join(unpacked.problems[:5]) or NO_PAGES)
        async with self._units(org_id) as unit:
            await _check_storage(unit.store, sum(map(len, unpacked.files.values())) - len(upload))
            await unit.store.save_files(audit_id, unpacked.files, unpacked.problems)

    async def _check(self, files: Mapping[str, str], lang: str | None) -> tuple[dict[str, CheckedPage], list[str]]:
        styles = {name: text for name, text in files.items() if not is_page(name)}
        waiting = iter(sorted(name for name in files if is_page(name)))
        checked: dict[str, CheckedPage] = {}
        problems: dict[str, list[str]] = {}
        deadline = time.monotonic() + self._seconds

        async def check_pages() -> None:
            for name in waiting:
                if time.monotonic() > deadline:
                    problems[name] = [f"{name} was not checked. This upload takes too long. Split it."]
                    continue
                try:
                    checked[name] = page = await self._reader.check(name, files[name], styles, lang)
                    problems[name] = _notes(name, page)
                except InvalidInput as e:
                    problems[name] = [f"{name} was not checked. {e.message}"]

        await asyncio.gather(*(check_pages() for _ in range(PARALLEL)))
        return dict(sorted(checked.items())), [note for _, notes in sorted(problems.items()) for note in notes]

    async def give_up(self, org_id: UUID, audit_id: UUID) -> None:
        await self._fail(org_id, audit_id, "The app failed while checking this site.")

    async def _fail(self, org_id: UUID, audit_id: UUID, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.save_failure(audit_id, error)

    async def get(self, org_id: UUID, audit_id: UUID) -> Audit:
        async with self._units(org_id) as unit:
            return await existing(unit.store, audit_id)

    async def page(self, org_id: UUID, before: UUID | None, limit: int) -> list[AuditInfo]:
        async with self._units(org_id) as unit:
            return await unit.store.page(before, limit)

    async def delete(self, org_id: UUID, audit_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete(audit_id):
                raise NotFound(NO_AUDIT)


async def _check_storage(store: AuditStore, more: int) -> None:
    await store.lock_storage()
    limit = PLANS[await store.plan()].storage_items * STORAGE_ITEM
    if await store.characters() + more > limit:
        raise LimitReached(f"Your plan keeps {limit // 1_000_000} MB of pages. Delete old audits or upgrade.")


def _importance(f: Finding) -> tuple[bool, int, str, str, int]:
    return f.review, SEVERITIES.index(metadata()[f.rule].severity), f.rule, f.page, f.line


def _notes(name: str, page: CheckedPage) -> list[str]:
    notes = [
        f"{name}: the stylesheet {href} was not read, so contrast results may be incomplete. Stylesheets must be in "
        "the upload and linked from the page, not loaded with @import."
        for href in page.missing[:5]
    ]
    return notes + ([f"{name}: {page.left_out:,} more findings are not shown."] if page.left_out else [])
