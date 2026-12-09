import asyncio
import ssl
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address
from time import perf_counter
from typing import Literal

import httpx
from sqlalchemy import ColumnElement, bindparam, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..models import MAX_PROXIES_PER_LIST, Proxy, ProxyList
from ..schemas import ProxyImportResult, ProxyTestResult

PROXY_TEST_CONCURRENCY = 50
PROXY_TEST_TIMEOUT = 10


class ProxyListNotFound(LookupError):
    pass


class ProxyListCapacityExceeded(Exception):
    pass


@dataclass(frozen=True)
class ProxyAddress:
    protocol: str
    host: str
    port: int
    username: str | None
    password: str | None


@dataclass(frozen=True)
class ProbeResult:
    status: Literal["active", "dead"]
    latency_ms: int | None = None
    is_sg: bool = False


def _parse_proxy(line: str, protocol: str) -> ProxyAddress:
    if line.startswith("["):
        host, separator, remainder = line[1:].partition("]:")
    else:
        host, separator, remainder = line.partition(":")

    if not separator or "%" in host:
        raise ValueError("expected an IP address followed by a port")
    try:
        address = ip_address(host)
    except ValueError:
        raise ValueError("expected an IPv4 address or a bracketed IPv6 address") from None
    if line.startswith("[") != (address.version == 6):
        raise ValueError("only IPv6 addresses use brackets")

    port_text, *credentials = remainder.split(":", 2)
    digits = port_text.lstrip("0")
    if not port_text.isascii() or not port_text.isdecimal() or not 1 <= len(digits) <= 5:
        raise ValueError("port must be an integer from 1 to 65535")
    port = int(digits)
    if port > 65535:
        raise ValueError("port must be an integer from 1 to 65535")
    if credentials:
        if len(credentials) != 2 or not all(credentials):
            raise ValueError("credentials must include both username and password")
        if protocol == "socks5" and any(len(value.encode("utf-8")) > 255 for value in credentials):
            raise ValueError("SOCKS5 credentials must each fit in 255 bytes")
        username, password = credentials
    else:
        username = password = None
    return ProxyAddress(protocol, str(address), port, username, password)


def _parse_lines(lines: str, protocol: str) -> list[tuple[ProxyAddress, str]]:
    if protocol not in {"http", "socks5"}:
        raise ValueError("protocol must be http or socks5")
    input_lines = lines.splitlines()
    if len(input_lines) > MAX_PROXIES_PER_LIST:
        raise ValueError(f"Import at most {MAX_PROXIES_PER_LIST:,} lines at a time")

    parsed = []
    for line_number, line in enumerate(input_lines, start=1):
        line = line.strip()
        if line:
            try:
                parsed.append((_parse_proxy(line, protocol), line))
            except ValueError as error:
                raise ValueError(f"Line {line_number}: {error}") from None
    return parsed


def _utc_now() -> datetime:
    # SQLite stores these timestamps without an offset.
    return datetime.now(UTC).replace(tzinfo=None)


def _outside_cooldown(now: datetime) -> ColumnElement[bool]:
    return or_(Proxy.status != "cooldown", Proxy.cooldown_until <= now)


async def _require_list(session: AsyncSession, proxy_list_id: int) -> None:
    if await session.get(ProxyList, proxy_list_id) is None:
        raise ProxyListNotFound


class ProxyService:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], ipinfo_token: str | None = None
    ) -> None:
        self._sessions = sessions
        self._test_slots = asyncio.Semaphore(PROXY_TEST_CONCURRENCY)
        if ipinfo_token:
            self._geolocation_url = "https://api.ipinfo.io/lite/me"
            self._headers = {"Authorization": f"Bearer {ipinfo_token}"}
            self._country_key = "country_code"
        else:
            self._geolocation_url = "https://ipinfo.io/json"
            self._headers = {}
            self._country_key = "country"

    async def import_proxies(
        self, proxy_list_id: int, protocol: str, lines: str
    ) -> ProxyImportResult:
        parsed = await asyncio.to_thread(_parse_lines, lines, protocol)
        async with self._sessions.begin() as session:
            # Take the SQLite write lock before reading to serialize duplicate imports.
            await session.execute(text("BEGIN IMMEDIATE"))
            await _require_list(session, proxy_list_id)
            result = await session.execute(
                select(Proxy.protocol, Proxy.host, Proxy.port, Proxy.username, Proxy.password)
                .where(Proxy.proxy_list_id == proxy_list_id)
            )
            existing = result.all()
            seen = {ProxyAddress(*row) for row in existing}

            new_proxies = []
            for address, raw_string in parsed:
                if address not in seen:
                    new_proxies.append({
                        **asdict(address), "proxy_list_id": proxy_list_id, "raw_string": raw_string
                    })
                    seen.add(address)

            if len(existing) + len(new_proxies) > MAX_PROXIES_PER_LIST:
                raise ProxyListCapacityExceeded
            if new_proxies:
                await session.execute(insert(Proxy), new_proxies)

        return ProxyImportResult(imported=len(new_proxies), duplicates=len(parsed) - len(new_proxies))

    async def _probe(self, proxy: Proxy, tls_context: ssl.SSLContext) -> ProbeResult | None:
        host = f"[{proxy.host}]" if ":" in proxy.host else proxy.host
        auth = None
        if proxy.username is not None and proxy.password is not None:
            auth = (proxy.username, proxy.password)

        async with self._test_slots:
            try:
                upstream = httpx.Proxy(f"{proxy.protocol}://{host}:{proxy.port}", auth=auth)
                async with httpx.AsyncClient(
                    proxy=upstream, verify=tls_context, trust_env=False, timeout=PROXY_TEST_TIMEOUT
                ) as client:
                    started = perf_counter()
                    async with asyncio.timeout(PROXY_TEST_TIMEOUT):
                        response = await client.get(self._geolocation_url, headers=self._headers)
                    latency_ms = round((perf_counter() - started) * 1000)
            except (httpx.RequestError, httpx.InvalidURL, TimeoutError, OverflowError):
                return ProbeResult(status="dead")

        if not response.is_success:
            return None
        try:
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("ip"), str):
                return None
            ip_address(data["ip"])
        except ValueError:
            return None
        country = data.get(self._country_key)
        if not isinstance(country, str) or len(country) != 2:
            return None
        if not country.isascii() or not country.isalpha():
            return None
        return ProbeResult(status="active", latency_ms=latency_ms, is_sg=country.upper() == "SG")

    async def test_proxy_list(self, proxy_list_id: int) -> ProxyTestResult:
        async with self._sessions() as session:
            await _require_list(session, proxy_list_id)
            proxies = (await session.scalars(
                select(Proxy).where(Proxy.proxy_list_id == proxy_list_id, _outside_cooldown(_utc_now()))
            )).all()

        updates = []
        if proxies:
            tls_context = await asyncio.to_thread(ssl.create_default_context)
            results = await asyncio.gather(*(self._probe(proxy, tls_context) for proxy in proxies))
            updates = [
                {"proxy_id": proxy.id, **asdict(result)}
                for proxy, result in zip(proxies, results, strict=True)
                if result is not None
            ]

        updated = 0
        if updates:
            statement = (
                Proxy.__table__.update()
                .where(
                    Proxy.id == bindparam("proxy_id"),
                    Proxy.proxy_list_id == proxy_list_id,
                    _outside_cooldown(_utc_now()),
                )
                .values(cooldown_until=None)
            )
            async with self._sessions.begin() as session:
                result = await session.execute(statement, updates)
                updated = result.rowcount

        return ProxyTestResult(
            tested=len(proxies),
            active=sum(item["status"] == "active" for item in updates),
            dead=sum(item["status"] == "dead" for item in updates),
            singapore=sum(item["is_sg"] for item in updates),
            inconclusive=len(proxies) - len(updates),
            updated=updated,
        )

    async def get_available_proxy(self, proxy_list_id: int) -> Proxy | None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(Proxy)
                .where(
                    Proxy.proxy_list_id == proxy_list_id,
                    Proxy.status == "cooldown",
                    Proxy.cooldown_until <= _utc_now(),
                )
                .values(status="active", cooldown_until=None)
            )
            return await session.scalar(
                select(Proxy)
                .where(Proxy.proxy_list_id == proxy_list_id, Proxy.status == "active")
                .order_by(func.random())
                .limit(1)
            )

    async def flag_proxy_cooldown(self, proxy_id: int, minutes: int) -> bool:
        if not 30 <= minutes <= 60:
            raise ValueError("Cooldown must be between 30 and 60 minutes")
        async with self._sessions.begin() as session:
            updated_id = await session.scalar(
                update(Proxy)
                .where(Proxy.id == proxy_id)
                .values(status="cooldown", cooldown_until=_utc_now() + timedelta(minutes=minutes))
                .returning(Proxy.id)
            )
            return updated_id is not None
