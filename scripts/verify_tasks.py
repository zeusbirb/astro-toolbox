"""Run with python -m scripts.verify_tasks from the project root."""

import asyncio
import re
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from sqlalchemy import func, select

from backend.main import create_app
from backend.models import Account, Task
from backend.services.identity_service import (
    FIRST_NAMES,
    LAST_NAMES,
    generate_catchall_identities,
    generate_dob,
    generate_sg_phone,
)


def verify_generators() -> None:
    assert len(set(FIRST_NAMES)) > 100 and len(set(LAST_NAMES)) > 100
    assert all(re.fullmatch(r"\+65[89][0-9]{7}", generate_sg_phone()) for _ in range(100))
    assert generate_dob(today=date(2006, 1, 1)) == date(1985, 1, 1)
    for _ in range(100):
        dob = generate_dob(today=date(2025, 6, 1))
        assert date(1985, 1, 1) <= dob <= date(2004, 6, 1)
    identity, = generate_catchall_identities("%X%.%XX%.%XXXX%@example.test", 1, [])
    assert re.fullmatch(r"[a-z0-9]\.[a-z0-9]{2}\.[a-z0-9]{4}@example\.test", identity.email)


async def verify_routes(client: httpx.AsyncClient, app) -> None:
    profile = (await client.post("/shipping-profiles", json={
        "name": "Dynamic name", "use_dynamic_name": True, "postal_code": "012345",
    })).raise_for_status().json()
    proxy_list = (await client.post("/proxy-lists", json={"name": "Example"})).raise_for_status().json()
    (await client.post("/settings", json={"default_retries": 7})).raise_for_status()

    static_password = "Shared-Example!"
    addresses = ["bulk@example.test", "bulk@example.test", "reserved0@example.test"]
    bulk = await client.post("/tasks", json={
        "mode": "bulk", "emails": addresses, "password": static_password,
        "shipping_profile_id": profile["id"], "proxy_list_id": proxy_list["id"],
    })
    assert bulk.status_code == 201, bulk.text
    bulk_rows = bulk.json()
    assert [task["email"] for task in bulk_rows] == addresses
    assert [task["task_code"] for task in bulk_rows] == ["TSK-1001", "TSK-1002", "TSK-1003"]
    for task in bulk_rows:
        assert task["first_name"] in FIRST_NAMES and task["last_name"] in LAST_NAMES
        assert task["shipping_profile_id"] == profile["id"] and task["proxy_list_id"] == proxy_list["id"]
        assert task["max_retries"] == 7 and task["status"] == "pending"
        assert "password" not in task

    catchall = await client.post("/tasks", json={
        "mode": "catchall", "pattern": "%first%.%last%%XXX%@example.test", "task_count": 700,
        "shipping_profile_id": profile["id"], "max_retries": 0,
    })
    assert catchall.status_code == 201, catchall.text
    catchall_rows = catchall.json()
    assert len(catchall_rows) == len({task["email"] for task in catchall_rows}) == 700
    for task in catchall_rows:
        first = "".join(task["first_name"].lower().split())
        last = "".join(task["last_name"].lower().split())
        assert re.fullmatch(rf"{first}\.{last}[a-z0-9]{{3}}@example\.test", task["email"])
        assert task["shipping_profile_id"] == profile["id"] and task["max_retries"] == 0
        dob = date(task["dob_year"], task["dob_month"], task["dob_day"])
        assert date(1985, 1, 1) <= dob <= date(2004, 12, 31)

    async with app.state.session_factory.begin() as session:
        session.add(Account(
            email="reserved1@example.test", password="example", dob=date(1990, 1, 1),
            full_name="Example Account", cookies_json=[],
        ))
    limited = {"mode": "catchall", "pattern": "reserved%X%@example.test", "task_count": 17}
    responses = await asyncio.gather(client.post("/tasks", json=limited), client.post("/tasks", json=limited))
    assert all(response.status_code == 201 for response in responses), [r.status_code for r in responses]
    limited_rows = [row for response in responses for row in response.json()]
    emails = {row["email"] for row in limited_rows}
    assert len(emails) == 34 and emails.isdisjoint({"reserved0@example.test", "reserved1@example.test"})
    assert len({task["task_code"] for task in limited_rows}) == 34

    invalid_requests = (
        ({**limited, "task_count": 1}, 422),
        ({**limited, "pattern": "bad%unknown%@example.test"}, 422),
        ({"mode": "bulk", "emails": ["valid@example.test", "invalid"]}, 422),
        ({"mode": "bulk", "emails": ["test@example.test"], "shipping_profile_id": 999}, 404),
    )
    for payload, status in invalid_requests:
        assert (await client.post("/tasks", json=payload)).status_code == status

    async with app.state.session_factory() as session:
        rows = list(await session.scalars(select(Task).order_by(Task.id)))
        assert len(rows) == len(bulk_rows) + len(catchall_rows) + len(limited_rows)
        assert all(row.password == static_password for row in rows[:len(bulk_rows)])
        passwords = [task.password for task in rows[len(bulk_rows):]]
        assert len(passwords) == len(set(passwords))
        for password in passwords:
            assert len(password) == 20
            assert all(re.search(group, password) for group in (r"[a-z]", r"[A-Z]", r"[0-9]", r"[!@#$%^&*]"))
        for response in bulk_rows + catchall_rows + limited_rows:
            stored = rows[response["id"] - 1]
            assert (stored.first_name, stored.last_name, stored.email) == (
                response["first_name"], response["last_name"], response["email"],
            )


async def verify_batch_limit(client: httpx.AsyncClient, app) -> None:
    count_tasks = select(func.count()).select_from(Task)
    async with app.state.session_factory() as session:
        before = await session.scalar(count_tasks)

    emails = [f"batch{i}@example.test" for i in range(1_001)]
    bulk = {"mode": "bulk", "emails": emails[:1_000]}
    catchall = {"mode": "catchall", "pattern": "batch-%XXXX%@example.test", "task_count": 1_000}
    for accepted, rejected in (
        (bulk, {**bulk, "emails": emails}),
        (catchall, {**catchall, "task_count": 1_001}),
    ):
        response = await client.post("/tasks", json=accepted)
        assert response.status_code == 201 and len(response.json()) == 1_000
        response = await client.post("/tasks", json=rejected)
        assert response.status_code == 422

    async with app.state.session_factory() as session:
        assert await session.scalar(count_tasks) == before + 2_000


async def main() -> None:
    verify_generators()
    print("Name pools, Singapore phone format, DOB cutoff, and variable-length tokens passed")
    with TemporaryDirectory() as directory:
        database_path = Path(directory) / "tasks.db"
        app = create_app(f"sqlite+aiosqlite:///{database_path.as_posix()}")
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                await verify_routes(client, app)
                print("Bulk and 700-task catch-all creation, password modes, and concurrent uniqueness passed")
                await verify_batch_limit(client, app)
    print("Both modes accepted 1,000 tasks and rejected 1,001 without inserting rows")


if __name__ == "__main__":
    asyncio.run(main())
