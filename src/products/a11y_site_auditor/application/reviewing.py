"""Working through the findings of an audit: decisions, comparison, fixes and reports."""

from __future__ import annotations

import asyncio
import io
import zipfile
from collections.abc import Callable, Sequence
from uuid import UUID

from foundation.domain.errors import Conflict, InvalidInput, NotFound
from products.a11y_site_auditor.domain.audits import Audit, Comparison, SavedFinding, Status
from products.a11y_site_auditor.domain.patches import Patch, apply_patches, unified_diff
from products.a11y_site_auditor.domain.report import markdown

from .auditing import existing
from .ports import AuditStore, AuditUnits, Filters

NO_FINDING = "There is no such finding in this audit."
SHOWN = 200  # findings in each part of a comparison

type Pages = list[tuple[str, str, list[Patch]]]  # name, source, fixes


async def finished(store: AuditStore, audit_id: UUID) -> Audit:
    audit = await existing(store, audit_id)
    if audit.status is not Status.READY:
        raise Conflict("This audit is not finished.")
    return audit


async def existing_finding(store: AuditStore, audit_id: UUID, finding_id: UUID) -> SavedFinding:
    finding = await store.finding(audit_id, finding_id)
    if finding is None:
        raise NotFound(NO_FINDING)
    return finding


class Reviewing:
    def __init__(self, units: AuditUnits):
        self._units = units

    async def findings(
        self, org_id: UUID, audit_id: UUID, filters: Filters, after: UUID | None, limit: int
    ) -> list[SavedFinding]:
        async with self._units(org_id) as unit:
            await existing(unit.store, audit_id)
            return await unit.store.findings(audit_id, filters, after, limit)

    async def finding(self, org_id: UUID, audit_id: UUID, finding_id: UUID) -> SavedFinding:
        async with self._units(org_id) as unit:
            return await existing_finding(unit.store, audit_id, finding_id)

    async def decide(
        self, org_id: UUID, audit_id: UUID, finding_id: UUID, reason: str | None, actor: str
    ) -> SavedFinding:
        """Record why a finding is not a problem, or reopen it. It counts for every audit of the site."""
        if reason is not None and not reason.strip():
            raise InvalidInput("Give a reason, so that others can check the decision later.")
        async with self._units(org_id) as unit:
            key = (await existing_finding(unit.store, audit_id, finding_id)).finding.fingerprint
            if reason is None:
                changed = await unit.store.reopen(audit_id, key, actor)
            else:
                changed = await unit.store.dismiss(audit_id, key, reason.strip(), actor)
            if not changed:
                raise Conflict("Someone else decided about this finding already. Open the audit again to see it.")
            return await existing_finding(unit.store, audit_id, finding_id)

    async def compare(self, org_id: UUID, audit_id: UUID, since: UUID | None) -> Comparison | None:
        """What changed since an earlier audit of the same site. None if there is no earlier one."""
        async with self._units(org_id) as unit:
            audit = await finished(unit.store, audit_id)
            old = since or audit.previous
            if old is None:
                return None
            if (await finished(unit.store, old)).site_id != audit.site_id:
                raise InvalidInput("These audits are for different sites.")
            return await unit.store.compare(audit_id, old, SHOWN)

    async def report(self, org_id: UUID, audit_id: UUID) -> str:
        async with self._units(org_id) as unit:
            audit = await finished(unit.store, audit_id)
            findings = await unit.store.findings(audit_id, Filters())
        return await asyncio.to_thread(markdown, audit, findings)

    async def fixes(self, org_id: UUID, audit_id: UUID) -> str:
        """The tested fixes as a patch file. It is empty if there are none."""
        return await self._with_fixes(org_id, audit_id, _diff)

    async def fixed_pages(self, org_id: UUID, audit_id: UUID) -> bytes:
        """A zip of the pages that have fixes, with the fixes applied."""
        return await self._with_fixes(org_id, audit_id, _zip)

    async def _with_fixes[T](self, org_id: UUID, audit_id: UUID, build: Callable[[Pages], T]) -> T:
        async with self._units(org_id) as unit:
            await finished(unit.store, audit_id)
            patches: dict[str, list[Patch]] = {}
            for f in await unit.store.findings(audit_id, Filters(dismissed=False)):
                if f.finding.patch:
                    patches.setdefault(f.finding.page, []).append(f.finding.patch)
            sources = {name: await unit.store.source(audit_id, name) or "" for name in sorted(patches)}
        return await asyncio.to_thread(build, [(name, source, patches[name]) for name, source in sources.items()])


def _diff(pages: Sequence[tuple[str, str, list[Patch]]]) -> str:
    return "".join(unified_diff(*page) for page in pages)


def _zip(pages: Sequence[tuple[str, str, list[Patch]]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, source, patches in pages:
            archive.writestr(name, apply_patches(source, patches))
    return buffer.getvalue()
