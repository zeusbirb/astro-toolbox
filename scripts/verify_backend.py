"""Run with python -m scripts.verify_backend from the project root."""

import asyncio
import socket
from pathlib import Path
from tempfile import TemporaryDirectory

import aiosqlite
import httpx
import uvicorn

from backend.main import create_app


async def verify_settings(client: httpx.AsyncClient, database_path: Path) -> None:
    assert (await client.get("/settings")).status_code == 404
    payload = {
        "imap_host": "imap.example.test",
        "imap_port": 993,
        "email": "astro@example.test",
        "app_password": "sample-password",
        "captcha_provider": "example",
        "captcha_api_key": "sample-key",
    }
    responses = await asyncio.gather(
        client.post("/settings", json=payload), client.post("/settings", json=payload)
    )
    assert sorted(response.status_code for response in responses) == [201, 409]
    settings = (await client.get("/settings")).raise_for_status().json()
    assert settings["max_workers"] == 1
    assert settings["default_retries"] == 3
    assert settings["proxy_cooldown_mins"] == 45
    assert "app_password" not in settings and "captcha_api_key" not in settings

    response = await client.patch("/settings", json={"max_workers": 4, "captcha_api_key": None})
    updated = response.raise_for_status().json()
    assert updated == {**settings, "max_workers": 4}
    assert (await client.patch("/settings", json={"max_workers": 0})).status_code == 422
    async with aiosqlite.connect(database_path) as database:
        async with database.execute("SELECT app_password, captcha_api_key FROM settings") as cursor:
            assert await cursor.fetchone() == ("sample-password", None)
    assert (await client.delete("/settings")).status_code == 204
    assert (await client.get("/settings")).status_code == 404


async def verify_shipping_profiles(client: httpx.AsyncClient) -> None:
    assert (await client.get("/shipping-profiles")).raise_for_status().json() == []
    payload = {"name": "Home", "postal_code": "012345", "is_default": True}
    invalid = await client.post("/shipping-profiles", json={**payload, "postal_code": "12345"})
    assert invalid.status_code == 422
    response = await client.post("/shipping-profiles", json=payload)
    assert response.status_code == 201, response.text
    profile = response.json()
    assert profile["postal_code"] == "012345" and profile["is_default"] is True
    url = f"/shipping-profiles/{profile['id']}"
    assert (await client.get(url)).raise_for_status().json() == profile
    assert (await client.get("/shipping-profiles")).raise_for_status().json() == [profile]

    replacement = {"name": "Office", "postal_code": "654321", "use_dynamic_name": True}
    updated = (await client.put(url, json=replacement)).raise_for_status().json()
    assert updated == {**profile, **replacement, "is_default": False}
    assert (await client.delete(url)).status_code == 204
    assert (await client.get(url)).status_code == 404
    assert (await client.get("/shipping-profiles")).raise_for_status().json() == []


async def verify_schema(database_path: Path) -> None:
    async with aiosqlite.connect(database_path) as database:
        async with database.execute("SELECT name FROM sqlite_master WHERE type = 'table'") as cursor:
            tables = {name for (name,) in await cursor.fetchall()}
        assert tables == {
            "settings", "proxy_lists", "proxies", "shipping_profiles", "tasks", "accounts"
        }

        await database.execute("INSERT INTO proxy_lists (id, name) VALUES (1, 'Full'), (2, 'Other')")
        await database.execute("""
            WITH RECURSIVE sequence(n) AS (
                VALUES (1) UNION ALL SELECT n + 1 FROM sequence WHERE n < 10000
            )
            INSERT INTO proxies (id, proxy_list_id, raw_string, protocol, host, port)
            SELECT n, 1, 'proxy.example.test:8080', 'http', 'proxy.example.test', 8080 FROM sequence
            """)
        await database.execute("""
            INSERT INTO proxies (id, proxy_list_id, raw_string, protocol, host, port)
            VALUES (10001, 2, 'proxy.example.test:1080', 'socks5', 'proxy.example.test', 1080)
            """)
        for statement in (
            """INSERT INTO proxies (proxy_list_id, raw_string, protocol, host, port)
               VALUES (1, 'proxy.example.test:8080', 'http', 'proxy.example.test', 8080)""",
            "UPDATE proxies SET proxy_list_id = 1 WHERE id = 10001",
        ):
            try:
                await database.execute(statement)
            except aiosqlite.IntegrityError as error:
                assert "Proxy list capacity is 10000" in str(error)
            else:
                raise AssertionError("SQLite accepted more than 10,000 proxies in one list")


async def main() -> None:
    with TemporaryDirectory() as temporary_dir, socket.socket() as listener:
        database_path = Path(temporary_dir) / "verification.db"
        app = create_app(f"sqlite+aiosqlite:///{database_path.as_posix()}")
        listener.bind(("127.0.0.1", 0))
        base_url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, lifespan="on"))
        server_task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if server_task.done():
                        await server_task
                        raise RuntimeError("Uvicorn exited during startup")
                    await asyncio.sleep(0.02)

            async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
                assert (await client.get("/health")).raise_for_status().json() == {"status": "ok"}
                openapi = (await client.get("/openapi.json")).raise_for_status().json()
                assert openapi["info"]["title"] == "Astro Toolbox"
                print("Uvicorn startup and health check passed")
                await verify_settings(client, database_path)
                await verify_shipping_profiles(client)
                print("Settings and shipping profile CRUD passed")
            await verify_schema(database_path)
            print("SQLite table creation and proxy capacity passed")
        finally:
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=10)


if __name__ == "__main__":
    asyncio.run(main())
