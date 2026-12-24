import asyncio
import io
import zipfile
from typing import Any
from uuid import uuid4

import httpx
import pytest

from foundation.domain.errors import Unavailable
from foundation.domain.plans import PLANS
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from products.a11y_site_auditor.application.auditing import Auditing
from products.a11y_site_auditor.infrastructure.reader import LimitedSiteReader
from products.a11y_site_auditor.infrastructure.store import PostgresAuditUnits
from tests.conftest import World

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/a11y-site-auditor"
PAGE = '<!doctype html><html lang="en"><head><title>T</title></head><body><main>{}</main></body></html>'
BUTTON = PAGE.replace("{}", '<button class="b"></button>')
TABLES = ("sites", "audits", "files", "findings", "decisions")


async def add(
    client: httpx.AsyncClient, files: dict[str, str | bytes], site: str = "Shop", **form: str
) -> httpx.Response:
    return await client.post(
        f"{BASE}/audits", data={"site": site} | form, files=[("files", (name, data)) for name, data in files.items()]
    )


async def audit(world: World, client: httpx.AsyncClient, source: str = BUTTON, **form: str) -> dict[str, Any]:
    response = await add(client, {"index.html": source}, **form)
    assert response.status_code == 202 and response.json()["status"] == "checking", response.text
    await world.work()
    return (await client.get(f"{BASE}/audits/{response.json()['id']}")).json()


async def findings(client: httpx.AsyncClient, found: dict[str, Any], query: str = "") -> list[dict[str, Any]]:
    return (await client.get(f"{BASE}/audits/{found['id']}/findings{query}")).json()


async def test_from_example_to_fixed_pages(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    started = (await client.post(f"{BASE}/audits/example")).json()
    await world.work()
    url = f"{BASE}/audits/{started['id']}"
    found = (await client.get(url)).json()
    assert (found["status"], found["page_count"], found["failures"], found["to_review"]) == ("ready", 2, 13, 9)
    assert found["problems"] == [] and found["previous"] is None and "qualified specialist" in found["notice"]
    assert sum(r["failures"] for r in found["rules"]) == sum(p["failures"] for p in found["pages"]) == 13
    everything = await findings(client, found, "?limit=100")
    assert len(everything) == 22 and [f["review"] for f in everything] == sorted(f["review"] for f in everything)
    labels = await findings(client, found, "?rule=form-label&page=order.html&review=false&dismissed=false")
    assert len(labels) == 2 and labels[0]["patch"]
    rest = await findings(client, found, f"?limit=100&after={everything[4]['id']}")
    assert rest == everything[5:]
    assert "+<html lang=\"en\">" in (await client.get(f"{url}/fixes.patch")).text
    assert (await client.get(f"{url}/report.md")).text.startswith("# Accessibility audit")
    with zipfile.ZipFile(io.BytesIO((await client.get(f"{url}/fixed-pages.zip")).content)) as fixed:
        assert set(fixed.namelist()) == {"index.html", "order.html"}
        assert b'<html lang="en">' in fixed.read("index.html")
    assert (await client.get(f"{BASE}/rules")).json()["contrast"]["wcag"] == "1.4.3"
    assert (await client.delete(url)).status_code == 204 and (await client.get(url)).status_code == 404


async def test_changes_since_the_last_audit(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    first = await audit(world, client, PAGE.replace("{}", '<img src="a.png"><a href="x"></a>'))
    url = f"{BASE}/audits/{first['id']}"
    assert (await client.get(f"{url}/changes")).json() is None
    await audit(world, client, site="Another shop")
    second = await audit(world, client, PAGE.replace("{}", '<p>New</p><a href="x"></a><button></button>'), site="SHOP")
    assert second["previous"] == first["id"]
    changes = (await client.get(f"{BASE}/audits/{second['id']}/changes")).json()
    assert [f["rule"] for f in changes["added"]] == ["button-name"] and changes["unchanged"] == 1
    assert [f["rule"] for f in changes["fixed"]] == ["img-alt"] and changes["not_checked"] == []
    other = (await add(client, {"about.html": PAGE}, "Shop")).json()
    await world.work()
    gone = (await client.get(f"{BASE}/audits/{other['id']}/changes?since={first['id']}")).json()
    assert (gone["not_checked_count"], gone["fixed_count"], gone["old"]) == (2, 0, first["id"])
    elsewhere = (await client.get(f"{BASE}/audits?limit=3")).json()[2]
    wrong = f"{BASE}/audits/{other['id']}/changes?since={elsewhere['id']}"
    assert elsewhere["site"] == "Another shop" and (await client.get(wrong)).status_code == 422


async def test_a_decision_counts_for_later_audits(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    first = await audit(world, client)
    button = (await findings(client, first))[0]
    url = f"{BASE}/audits/{first['id']}/findings/{button['id']}/dismissal"
    assert (await client.put(url, json={"reason": " "})).status_code == 422
    both = await asyncio.gather(*(client.put(url, json={"reason": f"Reason {i}"}) for i in range(3)))
    assert sorted(r.status_code for r in both) == [200, 409, 409]
    second = await audit(world, client)
    assert (second["failures"], second["rules"][0]["dismissed"]) == (0, 1)
    assert (await client.get(f"{BASE}/audits")).json()[1]["failures"] == 0
    kept = (await findings(client, second, "?dismissed=true"))[0]
    assert kept["dismissed"].startswith("Reason") and kept["decided_by"] == "sam@example.com"
    assert (await client.get(f"{BASE}/audits/{second['id']}/fixes.patch")).text == ""
    assert (await client.put(url, json={"reason": None})).json()["dismissed"] is None
    assert (await client.put(url, json={"reason": None})).status_code == 409
    assert (await client.get(f"{BASE}/audits/{second['id']}")).json()["failures"] == 1


async def test_ai_advice_is_tested(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    found = await audit(world, client)
    url = f"{BASE}/audits/{found['id']}/findings/{(await findings(client, found))[0]['id']}"
    for tag, reason in (
        ('<button class="b" aria-label="Send">', None), ('<button aria-label="Send">', "drops: class"),
        ('<button class="b" title="">', "still there"),
    ):
        world.model.answers = [{"explanation": "People hear only button.", "new_tag": tag, "to_check": "The name"}]
        assert (await client.post(f"{url}/advice")).json()["ai_status"] == "working"
        assert (await client.post(f"{url}/advice")).status_code == 409
        await world.work()
        advice = (await client.get(url)).json()["advice"]
        assert (advice["patch"]["new"] == tag and not advice["refused"]) if reason is None else advice["patch"] is None
        assert reason is None or reason in advice["refused"][0]
    assert "<page_source>" in world.model.prompts[0]


async def test_without_ai_the_audit_still_works_and_old_advice_stays(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    found = await audit(world, client)
    url = f"{BASE}/audits/{found['id']}/findings/{(await findings(client, found))[0]['id']}"
    good, busy = {"explanation": "Why."}, Unavailable("Busy.")
    for answers, message in (([], "not switched on"), ([good], None), ([busy], "Busy")):
        world.model.answers = list(answers)
        await client.post(f"{url}/advice")
        await world.work()
        after = (await client.get(url)).json()
        assert message in after["ai_error"] if message else after["ai_error"] is None
    assert after["ai_status"] == "failed" and after["advice"]["explanation"] == "Why."


async def test_unusable_uploads(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    page = {"a.html": PAGE}
    for files, form in (
        ({"a.png": b"x"}, {}), (page, {"lang": "not a code"}), (page, {"site": " "}), (page, {"site": "x" * 101}),
        ({"a.zip": b"x", "b.html": PAGE}, {}),
    ):
        assert (await add(client, files, **form)).status_code == 422
    assert (await client.post(f"{BASE}/audits", data={"site": "x"})).status_code == 422
    for files, reason in (
        ({"a.zip": b"nonsense"}, "damaged"), ({"a.html": b"\xff\xf0"}, "not UTF-8"), ({"a.css": "p{}"}, "No HTML"),
    ):
        started = (await add(client, files)).json()
        await world.work()
        failed = (await client.get(f"{BASE}/audits/{started['id']}")).json()
        assert failed["status"] == "failed" and reason in failed["error"]
    assert (await client.get(f"{BASE}/audits/{started['id']}/report.md")).status_code == 409
    mixed = (await add(client, {"a.html": b"\xff", "deep.html": "<button>" + "<b>" * 5_000, "ok.html": PAGE})).json()
    await world.work()
    found = (await client.get(f"{BASE}/audits/{mixed['id']}")).json()
    assert [p["name"] for p in found["pages"]] == ["ok.html"] and len(found["problems"]) == 2


async def test_an_audit_that_takes_too_long_reports_what_is_left(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    started = (await add(client, {"a.html": PAGE, "b.html": PAGE})).json()
    async with world.services.database.transaction() as db:
        job = (await (await db.execute("DELETE FROM jobs RETURNING org_id")).fetchone())["org_id"]
    slow = Auditing(PostgresAuditUnits(world.services.database), LimitedSiteReader(), seconds=-1)
    await slow.work(job, started["id"])
    found = (await client.get(f"{BASE}/audits/{started['id']}")).json()
    assert found["status"] == "ready" and found["page_count"] == 0
    assert len(found["problems"]) == 2 and "Split it" in found["problems"][0]


async def test_customers_cannot_reach_each_other(world: World) -> None:
    ann, bob = await world.sign_up("ann@example.com"), await world.sign_up("bob@example.com")
    found, own = await audit(world, ann), await audit(world, bob)
    url = f"{BASE}/audits/{found['id']}"
    finding = f"{url}/findings/{(await findings(ann, found))[0]['id']}"
    attempts = [
        bob.get(url), bob.delete(url), bob.get(f"{url}/findings"), bob.get(finding), bob.post(f"{finding}/advice"),
        bob.put(f"{finding}/dismissal", json={"reason": "x"}), bob.get(f"{url}/changes"), bob.get(f"{url}/report.md"),
        bob.get(f"{url}/fixes.patch"), bob.get(f"{url}/fixed-pages.zip"),
        bob.get(f"{BASE}/audits/{own['id']}/changes?since={found['id']}"), ann.get(f"{url}/findings/{uuid4()}"),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    assert own["previous"] is None and [a["id"] for a in (await bob.get(f"{BASE}/audits")).json()] == [own["id"]]


async def test_the_database_itself_separates_customers(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    found = await audit(world, client)
    button = (await findings(client, found))[0]
    await client.put(f"{BASE}/audits/{found['id']}/findings/{button['id']}/dismissal", json={"reason": "x"})

    async def rows(org: Any = None) -> list[int]:
        async with world.services.database.transaction(org) as db:
            return [
                (await (await db.execute(f"SELECT count(*) AS n FROM a11y_site_auditor_{t}")).fetchone())["n"]
                for t in TABLES
            ]

    async with world.services.database.transaction() as db:
        org = (await (await db.execute("SELECT id FROM organizations")).fetchone())["id"]
    assert await rows() == [0] * 5 and await rows(org) == [1] * 5
    assert (await client.delete(f"{BASE}/audits/{found['id']}")).status_code == 204
    assert await rows(org) == [0] * 5  # A site goes with its last audit.


async def test_paging_and_plan_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await world.sign_up("sam@example.com")
    monkeypatch.setitem(PLANS, "free", PLANS["free"].__class__(**{**vars(PLANS["free"]), "storage_items": 1}))
    text = PAGE.replace("{}", "word " * 3_000)
    answers = await asyncio.gather(*(add(client, {"a.html": text}) for _ in range(5)))
    assert sorted(r.status_code for r in answers) == [202, 202, 202, 402, 402]
    first = (await client.get(f"{BASE}/audits?limit=2")).json()
    rest = (await client.get(f"{BASE}/audits?limit=2&before={first[-1]['id']}")).json()
    assert len({a["id"] for a in first + rest}) == 3 and len(rest) == 1
    await world.work()
    for a in first + rest:
        await client.delete(f"{BASE}/audits/{a['id']}")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.html", text * 5)
    small = (await add(client, {"a.zip": buffer.getvalue()})).json()
    await world.work()
    assert "Your plan keeps" in (await client.get(f"{BASE}/audits/{small['id']}")).json()["error"]


async def test_a_stale_job_changes_nothing_and_a_failing_one_is_reported(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    found = await audit(world, client)
    url = f"{BASE}/audits/{found['id']}/findings/{(await findings(client, found))[0]['id']}"
    world.model.answers = [RuntimeError("bug")] * MAX_ATTEMPTS
    await client.post(f"{url}/advice")
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")
    failed = (await client.get(url)).json()
    assert failed["ai_status"] == "failed" and "app failed" in failed["ai_error"]
    world.model.answers = [{"explanation": "Late."}]
    async with world.services.database.transaction() as db:
        await db.execute("UPDATE jobs SET failed_at = NULL, run_at = now(), attempts = 0")
    await world.work()
    assert (await client.get(url)).json()["advice"] is None and len(world.model.prompts) == MAX_ATTEMPTS
