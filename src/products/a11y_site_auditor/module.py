"""Connects the parts of the accessibility auditor and hands them to the service."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.advising import ADVISE_JOB, PRODUCT, Advising
from .application.auditing import AUDIT_JOB, Auditing
from .application.reviewing import Reviewing
from .infrastructure.reader import LimitedSiteReader
from .infrastructure.store import PostgresAuditUnits

EXAMPLE = Path(__file__).parent / "data" / "bakery"


def create(services: Services) -> ProductModule:
    units, reader = PostgresAuditUnits(services.database), LimitedSiteReader()
    auditing, advising = Auditing(units, reader), Advising(units, reader, services.model)

    async def audit(job: Job) -> None:
        await auditing.work(*_target(job))

    async def audit_failed(job: Job) -> None:
        await auditing.give_up(*_target(job))

    async def advise(job: Job) -> None:
        await advising.advise(*_target(job), UUID(job.payload["finding_id"]), job.payload["run"])

    async def advice_failed(job: Job) -> None:
        org_id, _ = _target(job)
        await advising.give_up(org_id, UUID(job.payload["finding_id"]), job.payload["run"])

    return ProductModule(
        slug=PRODUCT,
        name="Accessibility auditor",
        summary="Check the HTML of your site against WCAG 2.2 rules, see who is affected and get tested fixes.",
        router=build_router(
            auditing, Reviewing(units), advising, [(p.name, p.read_bytes()) for p in sorted(EXAMPLE.iterdir())]
        ),
        jobs={AUDIT_JOB: audit, ADVISE_JOB: advise},
        failed_jobs={AUDIT_JOB: audit_failed, ADVISE_JOB: advice_failed},
    )


def _target(job: Job) -> tuple[UUID, UUID]:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id, UUID(job.payload["audit_id"])
