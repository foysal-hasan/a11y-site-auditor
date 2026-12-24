"""Reads uploads and checks pages in child processes with limits."""

from __future__ import annotations

import asyncio
import base64
import posixpath
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any
from urllib.parse import quote

from foundation.infrastructure.limited import LimitedProcess
from products.a11y_site_auditor.application.ports import CheckedPage, Unpacked
from products.a11y_site_auditor.domain.audit import Finding
from products.a11y_site_auditor.domain.patches import Patch

DOMAIN = "products.a11y_site_auditor.domain"


class LimitedSiteReader:
    def __init__(self) -> None:
        self._process = LimitedProcess(seconds=20)

    async def unpack(self, upload: bytes) -> Unpacked:
        encoded = await asyncio.to_thread(lambda: base64.b64encode(upload).decode())
        found = await self._process.run(f"{DOMAIN}.intake:unpack", encoded)
        return Unpacked(found["files"], found["problems"])

    async def check(self, name: str, source: str, styles: Mapping[str, str], lang: str | None) -> CheckedPage:
        found = await self._process.run(
            f"{DOMAIN}.audit:audit_source",
            {"name": name, "source": source, "sheets": _mentioned(styles, source), "lang": lang},
        )
        return CheckedPage([_finding(f) for f in found["findings"]], found["left_out"], found["missing"])

    async def check_new_tag(
        self, finding: Finding, new_tag: str, source: str, styles: Mapping[str, str]
    ) -> list[str]:
        return await self._process.run(f"{DOMAIN}.audit:check_new_tag", {
            "finding": asdict(finding), "new_tag": new_tag, "name": finding.page, "source": source,
            "sheets": _mentioned(styles, source),
        })


def _mentioned(styles: Mapping[str, str], source: str) -> dict[str, str]:
    """Only the stylesheets whose name is on the page, so that a large site does not send all of them each time."""
    return {
        path: css for path, css in styles.items()
        if (name := posixpath.basename(path)) in source or quote(name) in source
    }


def _finding(values: dict[str, Any]) -> Finding:
    return Finding(**{**values, "patch": Patch(**values["patch"]) if values["patch"] else None})
