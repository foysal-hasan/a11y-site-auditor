"""HTTP routes. They translate between HTTP and the use cases, and nothing else."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Response, UploadFile

from foundation.api.dependencies import PrincipalDep
from foundation.api.text import Text
from products.a11y_site_auditor.application.advising import Advising
from products.a11y_site_auditor.application.auditing import Auditing
from products.a11y_site_auditor.application.ports import Filters
from products.a11y_site_auditor.application.reviewing import Reviewing
from products.a11y_site_auditor.domain.rules import metadata

from .schemas import LANGUAGE, AuditInfoOut, AuditOut, ComparisonOut, DecisionIn, FindingOut, RuleOut

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="Return audits older than this id")]
After = Annotated[UUID | None, Query(description="Return findings after this id")]
Name = Annotated[Text | None, Query(max_length=300)]
Language = Annotated[
    str | None, Form(pattern=LANGUAGE, description="Proposed for pages that do not say their language")
]


def build_router(
    auditing: Auditing, reviewing: Reviewing, advising: Advising, example: Sequence[tuple[str, bytes]]
) -> APIRouter:
    router = APIRouter(tags=["Accessibility auditor"])

    @router.get("/rules")
    async def list_rules(_: PrincipalDep) -> dict[str, RuleOut]:
        """Every check, with its WCAG criterion, who it affects and how to fix it."""
        return {name: RuleOut.model_validate(r) for name, r in metadata().items()}

    @router.post("/audits", status_code=202)
    async def add_audit(
        who: PrincipalDep, site: Annotated[Text, Form(min_length=1, max_length=100)],
        files: Annotated[list[UploadFile], File(max_length=300)], lang: Language = None,
    ) -> AuditOut:
        """HTML and CSS files, or one zip, up to 5 MB. Nothing is fetched from the web. Read the audit until its
        status is no longer `checking`. Audits with the same site name are compared."""
        uploads = [(f.filename or "page.html", await f.read()) for f in files]
        return AuditOut.model_validate(await auditing.add(who.org_id, site, lang, uploads, who.actor))

    @router.post("/audits/example", status_code=202)
    async def add_example(who: PrincipalDep) -> AuditOut:
        """An invented bakery site with deliberate problems, to try the product with."""
        return AuditOut.model_validate(await auditing.add(who.org_id, "Example bakery", "en", example, who.actor))

    @router.get("/audits")
    async def list_audits(who: PrincipalDep, before: Before = None, limit: Limit = 50) -> list[AuditInfoOut]:
        return [AuditInfoOut.model_validate(a) for a in await auditing.page(who.org_id, before, limit)]

    @router.get("/audits/{audit_id}")
    async def get_audit(audit_id: UUID, who: PrincipalDep) -> AuditOut:
        """The status, the numbers for each rule and page, and what could not be checked."""
        return AuditOut.model_validate(await auditing.get(who.org_id, audit_id))

    @router.delete("/audits/{audit_id}", status_code=204)
    async def delete_audit(audit_id: UUID, who: PrincipalDep) -> None:
        """The last audit of a site also takes the decisions about it."""
        await auditing.delete(who.org_id, audit_id)

    @router.get("/audits/{audit_id}/findings")
    async def list_findings(
        audit_id: UUID, who: PrincipalDep, rule: Name = None, page: Name = None, review: bool | None = None,
        dismissed: bool | None = None, after: After = None, limit: Limit = 50,
    ) -> list[FindingOut]:
        """The most important come first."""
        filters = Filters(rule, page, review, dismissed)
        return [FindingOut.of(f) for f in await reviewing.findings(who.org_id, audit_id, filters, after, limit)]

    @router.get("/audits/{audit_id}/findings/{finding_id}")
    async def get_finding(audit_id: UUID, finding_id: UUID, who: PrincipalDep) -> FindingOut:
        return FindingOut.of(await reviewing.finding(who.org_id, audit_id, finding_id))

    @router.put("/audits/{audit_id}/findings/{finding_id}/dismissal")
    async def decide(audit_id: UUID, finding_id: UUID, body: DecisionIn, who: PrincipalDep) -> FindingOut:
        """Counts for every audit of the site."""
        return FindingOut.of(await reviewing.decide(who.org_id, audit_id, finding_id, body.reason, who.actor))

    @router.post("/audits/{audit_id}/findings/{finding_id}/advice", status_code=202)
    async def ask_advice(audit_id: UUID, finding_id: UUID, who: PrincipalDep) -> FindingOut:
        """Sends the finding and the code around it to the AI. Read the finding until `ai_status` is no longer
        `working`. A code change is only returned if checking the changed page shows that it works."""
        return FindingOut.of(await advising.start(who.org_id, audit_id, finding_id))

    @router.get("/audits/{audit_id}/changes")
    async def compare(
        audit_id: UUID, who: PrincipalDep,
        since: Annotated[UUID | None, Query(description="An earlier audit; by default the one before")] = None,
    ) -> ComparisonOut | None:
        """Null if there is no earlier audit of this site."""
        found = await reviewing.compare(who.org_id, audit_id, since)
        return ComparisonOut.of(found) if found else None

    @router.get("/audits/{audit_id}/report.md", response_class=Response)
    async def report(audit_id: UUID, who: PrincipalDep) -> Response:
        """The open findings as a Markdown file."""
        return _file(await reviewing.report(who.org_id, audit_id), "text/markdown", "accessibility-audit.md")

    @router.get("/audits/{audit_id}/fixes.patch", response_class=Response)
    async def fixes(audit_id: UUID, who: PrincipalDep) -> Response:
        """The tested fixes, for `patch -p1` or `git apply`."""
        return _file(await reviewing.fixes(who.org_id, audit_id), "text/plain", "accessibility-fixes.patch")

    @router.get("/audits/{audit_id}/fixed-pages.zip", response_class=Response)
    async def fixed_pages(audit_id: UUID, who: PrincipalDep) -> Response:
        """The pages that have tested fixes, with the fixes applied."""
        return _file(await reviewing.fixed_pages(who.org_id, audit_id), "application/zip", "fixed-pages.zip")

    return router


def _file(content: str | bytes, media_type: str, name: str) -> Response:
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response(content, media_type=media_type, headers=headers)
