import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import Integer, cast, func, select, text

from ..database import DatabaseSession
from ..models import Account, ProxyList, Settings, ShippingProfile, Task
from ..schemas import BulkTaskCreate, TaskCreate, TaskRead, TaskResume, TaskResumed
from ..services.handoff_service import HandoffConflict, HandoffManager, TaskNotFound
from ..services.identity_service import (
    generate_bulk_identities,
    generate_catchall_identities,
    generate_password,
)

router = APIRouter(tags=["tasks"])


@router.post("/tasks", response_model=list[TaskRead], status_code=status.HTTP_201_CREATED)
async def create_tasks(payload: TaskCreate, session: DatabaseSession) -> list[Task]:
    # Serialize task code assignment and check for existing emails in the same transaction.
    await session.execute(text("BEGIN IMMEDIATE"))
    if payload.proxy_list_id is not None and await session.get(ProxyList, payload.proxy_list_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Proxy list not found")
    if payload.shipping_profile_id is not None:
        if await session.get(ShippingProfile, payload.shipping_profile_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Shipping profile not found")

    try:
        if isinstance(payload, BulkTaskCreate):
            identities = await asyncio.to_thread(generate_bulk_identities, payload.emails)
        else:
            existing_emails = (await session.scalars(select(Task.email).union(select(Account.email)))).all()
            identities = await asyncio.to_thread(
                generate_catchall_identities, payload.pattern, payload.task_count, existing_emails
            )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None

    max_retries = payload.max_retries
    if max_retries is None:
        max_retries = await session.scalar(select(Settings.default_retries))
    if max_retries is None:
        max_retries = 3

    latest_number = await session.scalar(
        select(func.max(cast(func.substr(Task.task_code, 5), Integer)))
        .where(Task.task_code.like("TSK-%"))
    )
    first_number = max(1000, latest_number or 0) + 1
    static_password = payload.password.get_secret_value() if payload.password is not None else None
    tasks = [
        Task(
            task_code=f"TSK-{number}",
            email=identity.email,
            password=static_password if static_password is not None else generate_password(),
            first_name=identity.first_name,
            last_name=identity.last_name,
            dob_year=identity.dob.year,
            dob_month=identity.dob.month,
            dob_day=identity.dob.day,
            proxy_list_id=payload.proxy_list_id,
            shipping_profile_id=payload.shipping_profile_id,
            max_retries=max_retries,
        )
        for number, identity in enumerate(identities, start=first_number)
    ]
    session.add_all(tasks)
    await session.commit()
    return tasks


async def get_handoff_manager(request: Request) -> HandoffManager:
    return request.app.state.handoff_manager


@router.post("/api/tasks/{task_id}/resume")
async def resume_task(
    task_id: int,
    manager: Annotated[HandoffManager, Depends(get_handoff_manager)],
    payload: TaskResume | None = None,
) -> TaskResumed:
    code = payload.manual_otp.get_secret_value() if payload and payload.manual_otp is not None else None
    try:
        await manager.resume(task_id, manual_otp=code)
    except TaskNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Task not found") from None
    except HandoffConflict as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error)) from None
    return TaskResumed(task_id=task_id)
