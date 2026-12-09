"""Run with python -m scripts.verify_proxies from the project root."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from sqlalchemy import select, update

from backend.main import create_app
from backend.models import Proxy


async def create_list(client: httpx.AsyncClient, name: str) -> int:
    response = await client.post("/proxy-lists", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def verify_import(client: httpx.AsyncClient) -> None:
    proxy_list_id = await create_list(client, "Bulk import")
    url = f"/proxy-lists/{proxy_list_id}/import"
    payload = {"protocol": "http", "lines": "198.18.0.0:8080\n198.18.0.0:08080"}
    responses = await asyncio.gather(client.post(url, json=payload), client.post(url, json=payload))
    assert sorted(response.raise_for_status().json()["imported"] for response in responses) == [0, 1]
    assert sorted(response.json()["duplicates"] for response in responses) == [1, 2]

    bad = {"protocol": "http", "lines": "198.18.0.1:8080\n198.18.0.2:65536:user:secret"}
    response = await client.post(url, json=bad)
    assert response.status_code == 422 and "Line 2" in response.json()["detail"]
    assert "secret" not in response.text

    lines = "\n".join(f"198.18.{i // 256}.{i % 256}:8080" for i in range(10_000))
    response = await client.post(url, json={"protocol": "http", "lines": lines})
    assert response.raise_for_status().json() == {"imported": 9999, "duplicates": 1}
    response = await client.post(url, json={"protocol": "http", "lines": "198.19.0.1:8080"})
    assert response.status_code == 409
    response = await client.post(url, json={"protocol": "http", "lines": lines + "\n198.19.0.1:8080"})
    assert response.status_code == 422


async def verify_allocation(client: httpx.AsyncClient, app) -> None:
    proxy_list_id = await create_list(client, "Allocation")
    response = await client.post(
        f"/proxy-lists/{proxy_list_id}/import",
        json={"protocol": "http", "lines": "192.0.2.1:8080"},
    )
    response.raise_for_status()
    service = app.state.proxy_service
    proxy = await service.get_available_proxy(proxy_list_id)
    assert proxy is not None and proxy.status == "active"
    assert await service.flag_proxy_cooldown(proxy.id, 45)
    assert await service.get_available_proxy(proxy_list_id) is None
    assert not await service.flag_proxy_cooldown(-1, 30)
    for minutes in (29, 61):
        try:
            await service.flag_proxy_cooldown(proxy.id, minutes)
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted a cooldown outside 30 to 60 minutes")

    now = datetime.now(UTC).replace(tzinfo=None)
    async with app.state.session_factory.begin() as session:
        cooling = await session.get(Proxy, proxy.id)
        assert now + timedelta(minutes=44) <= cooling.cooldown_until <= now + timedelta(minutes=45)
        cooling.cooldown_until = now - timedelta(seconds=1)
    released = await service.get_available_proxy(proxy_list_id)
    assert released.id == proxy.id and released.status == "active" and released.cooldown_until is None


async def verify_testing(client: httpx.AsyncClient, app) -> None:
    proxy_list_id = await create_list(client, "Health checks")
    url = f"/proxy-lists/{proxy_list_id}"
    lines = "\n".join(f"198.51.100.{i}:8080" for i in range(1, 55))
    for protocol, entries in (("http", lines), ("socks5", "[2001:db8::1]:1080:u@a:p:ss@")):
        (await client.post(f"{url}/import", json={"protocol": protocol, "lines": entries})).raise_for_status()

    async with app.state.session_factory.begin() as session:
        await session.execute(
            update(Proxy).where(Proxy.host == "198.51.100.4").values(status="dead", latency_ms=99)
        )
        rows = await session.execute(select(Proxy.host, Proxy.id).where(Proxy.proxy_list_id == proxy_list_id))
        ids = dict(rows.all())
    service = app.state.proxy_service
    assert await service.flag_proxy_cooldown(ids["198.51.100.6"], 60)

    concurrent = peak = 0
    real_client = httpx.AsyncClient

    def mock_client(*, proxy, verify, trust_env, timeout):
        assert trust_env is False
        host = proxy.url.host
        if host == "2001:db8::1":
            assert proxy.url.scheme == "socks5" and proxy.auth == ("u@a", "p:ss@")
        else:
            assert proxy.url.scheme == "http"

        async def respond(request: httpx.Request) -> httpx.Response:
            nonlocal concurrent, peak
            assert request.url == "https://ipinfo.io/json"
            concurrent += 1
            peak = max(peak, concurrent)
            try:
                await asyncio.sleep(0.03)
                if host == "198.51.100.3":
                    raise httpx.ConnectTimeout("Proxy timed out", request=request)
                if host == "198.51.100.4":
                    return httpx.Response(429)
                if host == "198.51.100.5":
                    assert await service.flag_proxy_cooldown(ids[host], 30)
                country = "US" if host == "198.51.100.2" else "SG"
                return httpx.Response(200, json={"ip": "203.0.113.75", "country": country})
            finally:
                concurrent -= 1

        return real_client(transport=httpx.MockTransport(respond), verify=verify, timeout=timeout)

    # Opening the client verifies that the actual SOCKS transport is installed.
    async with real_client(proxy="socks5://[2001:db8::1]:1080"):
        pass

    with patch("backend.services.proxy_service.httpx.AsyncClient", side_effect=mock_client):
        result = (await client.post(f"{url}/test")).raise_for_status().json()
    assert peak == 50, peak
    assert result == {
        "tested": 54, "active": 52, "dead": 1, "singapore": 51, "inconclusive": 1, "updated": 52
    }, result
    assert (await client.post("/proxy-lists/-1/test")).status_code == 404

    async with app.state.session_factory() as session:
        rows = await session.scalars(select(Proxy).where(Proxy.proxy_list_id == proxy_list_id))
        proxies = {proxy.host: proxy for proxy in rows}
        assert proxies["198.51.100.1"].is_sg and proxies["198.51.100.1"].latency_ms > 0
        assert proxies["198.51.100.2"].status == "active" and not proxies["198.51.100.2"].is_sg
        assert proxies["198.51.100.3"].status == "dead" and proxies["198.51.100.3"].latency_ms is None
        assert proxies["198.51.100.4"].status == "dead" and proxies["198.51.100.4"].latency_ms == 99
        assert proxies["198.51.100.5"].status == proxies["198.51.100.6"].status == "cooldown"
        assert proxies["2001:db8::1"].is_sg


async def main() -> None:
    with TemporaryDirectory() as directory, patch.dict("os.environ", {"ASTRO_IPINFO_TOKEN": ""}):
        database_path = Path(directory) / "proxies.db"
        app = create_app(f"sqlite+aiosqlite:///{database_path.as_posix()}")
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await verify_import(client)
                print("Bulk import, deduplication, and capacity passed")
                await verify_allocation(client, app)
                print("Allocation and cooldown expiry passed")
                await verify_testing(client, app)
                print("HTTP and SOCKS5 proxy testing, Singapore detection, and 50-probe limit passed")


if __name__ == "__main__":
    asyncio.run(main())
