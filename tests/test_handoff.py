import asyncio
from contextlib import suppress

import aiosqlite
import httpx
import pytest
from sqlalchemy import select, update

from backend.main import create_app
from backend.models import Task


async def task_status(app, task_id: int) -> str:
    async with app.state.session_factory() as session:
        return await session.scalar(select(Task.status).where(Task.id == task_id))


async def wait_until_paused(app, task_id: int) -> None:
    async with asyncio.timeout(3):
        while await task_status(app, task_id) != "needs_manual_action":
            await asyncio.sleep(0.01)


async def verify_handoff(app, client: httpx.AsyncClient, task_id: int, code: str | None) -> None:
    manager = app.state.handoff_manager
    url = f"/api/tasks/{task_id}/resume"
    waiter = asyncio.create_task(manager.pause(task_id))
    try:
        await wait_until_paused(app, task_id)
        assert not waiter.done()
        if code is None:
            response = await client.post(url)
        else:
            response = await client.post(url, json={"manual_otp": code})
        assert response.status_code == 200, response.text
        assert response.json() == {"task_id": task_id, "status": "running"}
        assert await asyncio.wait_for(waiter, timeout=3) == code
        assert await task_status(app, task_id) == "running"
        assert (await client.post(url)).status_code == 409
    finally:
        if not waiter.done():
            waiter.cancel()
            with suppress(asyncio.CancelledError):
                await waiter


@pytest.mark.parametrize("code", [None, "012345"])
def test_manual_handoff(tmp_path, code):
    async def scenario():
        app = create_app(f"sqlite+aiosqlite:///{(tmp_path / 'handoff.db').as_posix()}")
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                created = await client.post(
                    "/tasks", json={"mode": "bulk", "emails": ["operator@example.test"]}
                )
                task_id = created.raise_for_status().json()[0]["id"]
                assert (await client.post(f"/api/tasks/{task_id}/resume")).status_code == 409
                assert (await client.post("/api/tasks/999/resume")).status_code == 404
                async with app.state.session_factory.begin() as session:
                    await session.execute(
                        update(Task).where(Task.id == task_id).values(status="running")
                    )

                await verify_handoff(app, client, task_id, code)
                cancelled = asyncio.create_task(app.state.handoff_manager.pause(task_id))
                try:
                    await wait_until_paused(app, task_id)
                finally:
                    cancelled.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await cancelled
                assert await task_status(app, task_id) == "failed"

    asyncio.run(scenario())


def test_existing_database_is_upgraded(tmp_path):
    async def scenario():
        database_path = tmp_path / "legacy.db"
        async with aiosqlite.connect(database_path) as connection:
            await connection.executescript("""
                CREATE TABLE settings (
                    id INTEGER NOT NULL PRIMARY KEY CHECK (id = 1),
                    imap_host VARCHAR, imap_port INTEGER, email VARCHAR, app_password VARCHAR,
                    captcha_provider VARCHAR, captcha_api_key VARCHAR,
                    max_workers INTEGER NOT NULL DEFAULT 1, default_retries INTEGER NOT NULL DEFAULT 3,
                    proxy_cooldown_mins INTEGER NOT NULL DEFAULT 45
                );
                CREATE TABLE tasks (
                    id INTEGER NOT NULL PRIMARY KEY, task_code VARCHAR NOT NULL UNIQUE,
                    email VARCHAR NOT NULL, password VARCHAR NOT NULL, first_name VARCHAR NOT NULL,
                    last_name VARCHAR NOT NULL, dob_year INTEGER NOT NULL, dob_month INTEGER NOT NULL,
                    dob_day INTEGER NOT NULL, proxy_list_id INTEGER REFERENCES proxy_lists(id) ON DELETE SET NULL,
                    shipping_profile_id INTEGER REFERENCES shipping_profiles(id) ON DELETE SET NULL,
                    max_retries INTEGER NOT NULL DEFAULT 3, retry_count INTEGER NOT NULL DEFAULT 0,
                    status VARCHAR NOT NULL DEFAULT 'pending',
                    error_message TEXT, assigned_proxy_id INTEGER REFERENCES proxies(id) ON DELETE SET NULL,
                    CONSTRAINT task_status CHECK (status IN ('pending', 'running', 'completed', 'failed'))
                );
                CREATE INDEX tasks_legacy_email ON tasks(email);
                INSERT INTO settings (id, max_workers) VALUES (1, 4);
                INSERT INTO tasks (
                    id, task_code, email, password, first_name, last_name, dob_year, dob_month, dob_day, status
                ) VALUES (17, 'TSK-1017', 'legacy@example.test', 'example', 'Jia', 'Tan', 1990, 1, 1, 'running');
            """)

        app = create_app(f"sqlite+aiosqlite:///{database_path.as_posix()}")
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                settings = (await client.get("/settings")).raise_for_status().json()
                assert settings["max_workers"] == 4
                assert settings["verification_mode"] == "auto_fallback"
                for mode in ("manual", "auto"):
                    response = await client.patch("/settings", json={"verification_mode": mode})
                    assert response.raise_for_status().json()["verification_mode"] == mode
                assert (await client.patch("/settings", json={"verification_mode": "invalid"})).status_code == 422
                await verify_handoff(app, client, 17, "654321")

        # Another startup should leave the migrated rows and index in place.
        async with app.router.lifespan_context(app):
            async with app.state.session_factory() as session:
                task = await session.get(Task, 17)
                assert (task.email, task.task_code, task.status) == (
                    "legacy@example.test", "TSK-1017", "running"
                )
        async with aiosqlite.connect(database_path) as connection:
            async with connection.execute("PRAGMA index_list(tasks)") as cursor:
                assert "tasks_legacy_email" in {row[1] for row in await cursor.fetchall()}

    asyncio.run(scenario())
