from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from ..database import DatabaseSession
from ..models import MAX_PROXIES_PER_LIST, ProxyList
from ..schemas import (
    ProxyImportResult,
    ProxyImportWrite,
    ProxyListRead,
    ProxyListWrite,
    ProxyTestResult,
)
from ..services.proxy_service import ProxyListCapacityExceeded, ProxyListNotFound, ProxyService

router = APIRouter(prefix="/proxy-lists", tags=["proxy lists"])


async def get_proxy_service(request: Request) -> ProxyService:
    return request.app.state.proxy_service


ProxyManager = Annotated[ProxyService, Depends(get_proxy_service)]


@router.post("", response_model=ProxyListRead, status_code=status.HTTP_201_CREATED)
async def create_proxy_list(payload: ProxyListWrite, session: DatabaseSession) -> ProxyList:
    proxy_list = ProxyList(name=payload.name)
    session.add(proxy_list)
    await session.commit()
    return proxy_list


@router.post("/{proxy_list_id}/import")
async def import_proxies(
    proxy_list_id: int, payload: ProxyImportWrite, service: ProxyManager
) -> ProxyImportResult:
    try:
        return await service.import_proxies(proxy_list_id, payload.protocol, payload.lines)
    except ProxyListNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Proxy list not found") from None
    except ProxyListCapacityExceeded:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Each proxy list supports at most {MAX_PROXIES_PER_LIST:,} proxies",
        ) from None
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None


@router.post("/{proxy_list_id}/test")
async def test_proxy_list(proxy_list_id: int, service: ProxyManager) -> ProxyTestResult:
    try:
        return await service.test_proxy_list(proxy_list_id)
    except ProxyListNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Proxy list not found") from None
