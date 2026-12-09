# Astro Toolbox — Agent Rules
- Stack: Python 3.11+, FastAPI, SQLAlchemy (async + aiosqlite), Pydantic v2, Camoufox[geoip], Playwright.
- Always use async/await; never block the FastAPI event loop.
- After writing code, run `pytest` or a quick verification script to prove it works before finishing.
- Keep changes strictly scoped to the current prompt. Do not refactor unrelated files.
