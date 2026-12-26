"""Lists that go on from the last one that was seen."""

from datetime import date, timedelta
from uuid import UUID

import pytest
from sqlalchemy import text

from src.database.engine import tenant
from src.utils import cursor

FIRST = date(2026, 12, 31)


async def fill(office, how_many: int = 130) -> None:
    """Straight in the database: many in a day, and many saved in the same moment."""
    person = office.people["admin"]["id"]
    async with tenant(UUID(office.id)) as db:
        for number in range(how_many):
            of_this = {
                "company": office.id,
                "person": person,
                "date": FIRST - timedelta(days=number // 20),
                "text": f"n{number}",
            }
            await db.execute(
                text(
                    "INSERT INTO expenses (id, company_id, created_by, category, date,"
                    " amount, description, supplier, paid, source) VALUES"
                    " (gen_random_uuid(), :company, :person, 'fuel', :date, 10,"
                    " :text, '', true, 'manual')"
                ),
                of_this,
            )


async def pages_of(client, path: str, **query) -> list[dict]:
    pages, after = [], ""
    while True:
        params = {**query, **({"after": after} if after else {})}
        answer = await client.get(path, params=params)
        assert answer.status_code == 200, answer.text
        pages.append(answer.json())
        after = pages[-1]["next"]
        if not after:
            return pages
        assert len(pages) < 50, "it never ends"


def ids(pages: list[dict]) -> list[str]:
    return [item["id"] for page in pages for item in page["items"]]


async def test_every_one_comes_once_and_from_the_newest(office):
    await fill(office)
    path = f"{office.url}/expenses"
    pages = await pages_of(office.admin, path)
    assert [len(page["items"]) for page in pages] == [50, 50, 30]
    assert len(set(ids(pages))) == 130
    days = [item["date"] for page in pages for item in page["items"]]
    assert days == sorted(days, reverse=True)
    # How many there are doesn't need to be counted again in each page
    assert [page["count"] for page in pages] == [130, None, None]
    assert [page["total"] for page in pages] == ["1300.00", None, None]
    # Of another size, and as the app that is open now still asks
    assert ids(await pages_of(office.admin, path, limit=7)) == ids(pages)
    old = [
        (await office.admin.get(path, params={"offset": seen})).json()
        for seen in (0, 50, 100)
    ]
    assert ids(old) == ids(pages)
    assert [page["count"] for page in old] == [130] * 3


async def test_the_last_page_can_be_full(office):
    await fill(office, 50)
    [page] = await pages_of(office.admin, f"{office.url}/expenses")
    assert len(page["items"]) == 50


async def test_what_changes_meanwhile_repeats_and_skips_nothing(office):
    await fill(office)
    path = f"{office.url}/expenses"
    before = ids(await pages_of(office.admin, path))
    first = (await office.admin.get(path)).json()
    # The last one that was seen goes away, and new ones come at the top
    deleted = await office.admin.delete(f"{path}/{before[49]}")
    assert deleted.status_code == 204
    for _ in range(3):
        new = {"category": "fuel", "date": "2026-12-31", "amount": 5}
        made = await office.admin.post(path, json=new)
        assert made.status_code == 201
    then = (await office.admin.get(path, params={"after": first["next"]})).json()
    assert ids([then]) == before[50:100]


async def test_filters_go_on_in_the_next_pages(office):
    await fill(office)
    query = {"start": "2026-12-29", "end": "2026-12-30", "limit": 15}
    pages = await pages_of(office.admin, f"{office.url}/expenses", **query)
    assert len(set(ids(pages))) == 40
    assert pages[0]["count"] == 40


async def test_services_and_history(office):
    made = [(await office.service(protocol=str(n)))["id"] for n in range(5)]
    services = await pages_of(office.admin, f"{office.url}/services", limit=2)
    assert ids(services) == made[::-1]
    history = await pages_of(
        office.admin, f"{office.url}/history", limit=2, module="services"
    )
    seen = [item["target_id"] for page in history for item in page["items"]]
    assert seen == made[::-1]
    assert [page["count"] for page in history] == [5, None, None]


async def test_conversations(office):
    async with tenant(UUID(office.id)) as db:
        await db.execute(
            text(
                "INSERT INTO chats (id, company_id, person_id, title, updated_at)"
                " SELECT gen_random_uuid(), :company, :person, n::text,"
                " now() - n / 3 * interval '1 hour' FROM generate_series(1, 35) n"
            ),
            {"company": office.id, "person": office.people["admin"]["id"]},
        )
    path = f"{office.url}/chats"
    pages = await pages_of(office.admin, path)
    assert [len(page["items"]) for page in pages] == [30, 5]
    assert len(set(ids(pages))) == 35
    assert ids(await pages_of(office.admin, path, limit=4)) == ids(pages)
    after = pages[0]["next"]
    staff = await office.staff.get(path, params={"after": after})
    assert staff.json()["items"] == []


async def test_nobody_sees_more_by_going_on(office, make_office):
    await fill(office, 60)
    mine = (await office.admin.get(f"{office.url}/expenses")).json()["next"]
    staff = await office.staff.get(f"{office.url}/expenses", params={"after": mine})
    assert staff.json()["items"] == []
    other = await make_office()
    seen = await other.admin.get(f"{other.url}/expenses", params={"after": mine})
    assert seen.json()["items"] == []


@pytest.mark.parametrize(
    "after",
    [
        "x",
        "AAAA",
        "a" * 201,
        "a=b",
        cursor.make("2026-12-01"),
        cursor.make("2026-12-01", "2026-12-01T00:00:00Z", "1"),
        cursor.make("0001-01-01", "0001-01-01T00:00:00+14:00", UUID(int=1)),
        cursor.make("2026-12-01", "9999-12-31T23:59:59-14:00", UUID(int=1)),
        cursor.make("2026-12-01' OR 1=1", "2026-12-01T00:00:00Z", UUID(int=1)),
    ],
)
async def test_wrong_places_are_refused(office, after):
    for name in ("services", "expenses", "history"):
        answer = await office.admin.get(f"{office.url}/{name}", params={"after": after})
        assert answer.status_code == 422, name


async def test_limits_are_refused(office):
    for limit in (0, 101, -1):
        path = f"{office.url}/expenses?limit={limit}"
        assert (await office.admin.get(path)).status_code == 422
