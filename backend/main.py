import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from dotenv import dotenv_values
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker

from .database import DEFAULT_DATABASE_URL, make_engine
from .models import Base
from .routers import proxies, settings, shipping_profiles, tasks
from .services.proxy_service import ProxyService


def create_app(database_url: str | None = None) -> FastAPI:
    if database_url is None:
        database_url = os.getenv("ASTRO_DATABASE_URL", DEFAULT_DATABASE_URL)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(database_url)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            app.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
            ipinfo_token = os.getenv("ASTRO_IPINFO_TOKEN")
            if ipinfo_token is None:
                local_config = await asyncio.to_thread(dotenv_values, ".env", interpolate=False)
                ipinfo_token = local_config.get("ASTRO_IPINFO_TOKEN")
            app.state.proxy_service = ProxyService(app.state.session_factory, ipinfo_token=ipinfo_token)
            yield
        finally:
            await engine.dispose()

    app = FastAPI(title="Astro Toolbox", version="0.1.0", lifespan=lifespan)
    app.include_router(settings.router)
    app.include_router(shipping_profiles.router)
    app.include_router(proxies.router)
    app.include_router(tasks.router)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
