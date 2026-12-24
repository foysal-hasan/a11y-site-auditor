"""The background job that asks the AI about one finding and tests the code it proposes."""

from __future__ import annotations

from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, Unavailable
from products.a11y_site_auditor.domain.advice import INSTRUCTIONS, DraftAdvice, accept, build_prompt, refusals
from products.a11y_site_auditor.domain.audits import AiStatus, SavedFinding

from .ports import AuditUnits, SiteReader
from .reviewing import existing_finding

PRODUCT = "a11y-site-auditor"
ADVISE_JOB = "a11y_site_auditor.advise"


class Advising:
    def __init__(self, units: AuditUnits, reader: SiteReader, model: LanguageModel):
        self._units, self._reader, self._model = units, reader, model

    async def start(self, org_id: UUID, audit_id: UUID, finding_id: UUID) -> SavedFinding:
        async with self._units(org_id) as unit:
            await existing_finding(unit.store, audit_id, finding_id)
            run = await unit.store.start_advice(audit_id, finding_id)
            if run is None:
                raise Conflict("The AI is explaining this finding already.")
            payload = {"audit_id": str(audit_id), "finding_id": str(finding_id), "run": run}
            await unit.jobs.add(ADVISE_JOB, payload, org_id)
            return await existing_finding(unit.store, audit_id, finding_id)

    async def advise(self, org_id: UUID, audit_id: UUID, finding_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            saved, plan = await unit.store.finding(audit_id, finding_id), await unit.store.plan()
            if saved is None or saved.ai_status is not AiStatus.WORKING or saved.ai_run != run:
                return
            source = await unit.store.source(audit_id, saved.finding.page) or ""
            styles = await unit.store.styles(audit_id)
        try:
            draft = await self._model.structured(
                org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                prompt=build_prompt(saved.finding, source), schema=DraftAdvice,
            )
        except (LimitReached, Unavailable) as e:
            await self.give_up(org_id, finding_id, run, e.message)
            return
        refused: list[str] = []
        if new_tag := (draft.new_tag or "").strip():
            refused = refusals(saved.finding, new_tag)
            if not refused:
                try:
                    refused = await self._reader.check_new_tag(saved.finding, new_tag, source, styles)
                except InvalidInput:
                    refused = ["The page could not be checked with the proposal."]
        async with self._units(org_id) as unit:
            await unit.store.save_advice(finding_id, run, accept(draft, saved.finding, refused))

    async def give_up(
        self, org_id: UUID, finding_id: UUID, run: int, error: str = "The app failed while explaining this finding."
    ) -> None:
        async with self._units(org_id) as unit:
            await unit.store.save_advice_failure(finding_id, run, error)
