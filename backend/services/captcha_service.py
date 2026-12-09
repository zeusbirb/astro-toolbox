import asyncio
import base64
import random
from typing import Literal, Optional

import httpx

VerificationMode = Literal["auto", "manual", "auto_fallback"]

CAPSOLVER_API_BASE = "https://api.capsolver.com"

# Common TikTok CAPTCHA modal and slider selectors
CAPTCHA_MODAL_SELECTORS = [
    "#captcha-verify-container-main-page",
    ".captcha_verify_container",
    "div[class*='captcha_verify']",
]
SLIDER_HANDLE_SELECTORS = [
    ".secsdk-captcha-drag-icon",
    "div[class*='captcha-drag-icon']",
    "#secsdk-captcha-drag-wrapper .secsdk-captcha-drag-icon",
]
CAPTCHA_IMG_SELECTORS = [
    "#captcha-verify-image",
    "img[class*='captcha_verify_img_slide']",
    ".captcha_verify_img--wrapper",
]


async def _find_first_visible(page, selectors: list[str], timeout_ms: int = 2000):
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if await loc.is_visible(timeout=timeout_ms):
                return loc
        except Exception:
            continue
    return None


async def _drag_slider_humanlike(page, slider_locator, distance_px: float) -> None:
    box = await slider_locator.bounding_box()
    if not box:
        raise RuntimeError("Could not read slider bounding box")

    start_x = box["x"] + box["width"] / 2
    start_y = box["y"] + box["height"] / 2

    await page.mouse.move(start_x, start_y)
    await page.mouse.down()

    steps = random.randint(18, 28)
    for i in range(1, steps + 1):
        progress = i / steps
        # Ease-out curve with slight vertical jitter
        eased = 1 - (1 - progress) ** 3
        cur_x = start_x + (distance_px * eased)
        cur_y = start_y + random.uniform(-1.5, 1.5)
        await page.mouse.move(cur_x, cur_y)
        await asyncio.sleep(random.uniform(0.012, 0.03))

    await asyncio.sleep(random.uniform(0.08, 0.18))
    await page.mouse.up()


async def _capsolver_request(
    api_key: str,
    task_payload: dict,
    timeout_sec: int = 45,
) -> Optional[dict]:
    async with httpx.AsyncClient(timeout=20.0) as client:
        create_resp = await client.post(
            f"{CAPSOLVER_API_BASE}/createTask",
            json={"clientKey": api_key, "task": task_payload},
        )
        create_data = create_resp.json()
        if create_data.get("errorId", 0) != 0:
            raise RuntimeError(
                f"CapSolver createTask error: {create_data.get('errorDescription')}"
            )

        # Some CapSolver vision tasks return the solution immediately
        if create_data.get("status") == "ready":
            return create_data.get("solution")

        task_id = create_data.get("taskId")
        if not task_id:
            return None

        elapsed = 0
        while elapsed < timeout_sec:
            await asyncio.sleep(2)
            elapsed += 2
            res_resp = await client.post(
                f"{CAPSOLVER_API_BASE}/getTaskResult",
                json={"clientKey": api_key, "taskId": task_id},
            )
            res_data = res_resp.json()
            if res_data.get("errorId", 0) != 0:
                raise RuntimeError(
                    f"CapSolver getTaskResult error: {res_data.get('errorDescription')}"
                )
            if res_data.get("status") == "ready":
                return res_data.get("solution")

    return None


async def _solve_with_capsolver(page, api_key: str) -> bool:
    modal = await _find_first_visible(page, CAPTCHA_MODAL_SELECTORS, timeout_ms=2500)
    if not modal:
        # No CAPTCHA present
        return True

    slider = await _find_first_visible(page, SLIDER_HANDLE_SELECTORS, timeout_ms=1500)
    img_el = await _find_first_visible(page, CAPTCHA_IMG_SELECTORS, timeout_ms=1500)
    if not slider or not img_el:
        # Non-slider challenge (e.g. 3D object) — hand off to manual takeover
        return False

    img_bytes = await img_el.screenshot(type="png")
    img_b64 = base64.b64encode(img_bytes).decode("utf-8")

    solution = await _capsolver_request(
        api_key=api_key,
        task_payload={
            "type": "VisionEngine",
            "module": "slider_1",
            "image": img_b64,
        },
    )
    if not solution:
        return False

    distance = solution.get("distance") or solution.get("x")
    if distance is None:
        return False

    await _drag_slider_humanlike(page, slider, float(distance))
    await asyncio.sleep(2.0)

    # Confirm the CAPTCHA modal actually closed
    still_open = await _find_first_visible(page, CAPTCHA_MODAL_SELECTORS, timeout_ms=1500)
    return still_open is None


async def solve_tiktok_captcha(
    page,
    provider: str,
    api_key: str,
    mode: VerificationMode = "auto_fallback",
) -> bool:
    """
    Attempts to solve a TikTok CAPTCHA via the configured provider.
    Returns True if solved (or no CAPTCHA present), False if manual takeover is required.
    """
    if mode == "manual" or not api_key:
        return False

    try:
        provider_name = provider.strip().lower()

        if provider_name == "sadcaptcha":
            from tiktok_captcha_solver import make_async_playwright_solver_client

            solver = make_async_playwright_solver_client(page, api_key)
            await solver.solve_captcha_if_present()
            return True

        if provider_name == "capsolver":
            return await _solve_with_capsolver(page, api_key)

        return False
    except Exception:
        if mode == "auto_fallback":
            return False
        raise