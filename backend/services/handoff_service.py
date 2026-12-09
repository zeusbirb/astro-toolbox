import asyncio
from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..models import Task

ManualHandoffStatus = Literal["running", "needs_manual_action"]


class TaskNotFound(LookupError):
    pass


class HandoffConflict(Exception):
    pass


@dataclass
class _Handoff:
    event: asyncio.Event = field(default_factory=asyncio.Event)
    manual_otp: str | None = field(default=None, repr=False)


class HandoffManager:
    """Pause task coroutines and resume them from an operator request in the same process."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._handoffs: dict[int, _Handoff] = {}
        self._lock = asyncio.Lock()

    async def pause(self, task_id: int) -> str | None:
        handoff = _Handoff()
        try:
            async with self._lock:
                if task_id in self._handoffs:
                    raise HandoffConflict("The task already has a manual handoff")
                await self._transition(task_id, "running", "needs_manual_action")
                self._handoffs[task_id] = handoff

            await handoff.event.wait()
            return handoff.manual_otp
        finally:
            async with self._lock:
                if self._handoffs.get(task_id) is handoff:
                    del self._handoffs[task_id]
                    if not handoff.event.is_set():
                        await self._cancel_pause(task_id)

    async def resume(self, task_id: int, *, manual_otp: str | None = None) -> None:
        async with self._lock:
            handoff = self._handoffs.get(task_id)
            if handoff is None or handoff.event.is_set():
                async with self._sessions() as session:
                    await self._require_task(session, task_id)
                raise HandoffConflict("The task has no active manual handoff")

            await self._transition(task_id, "needs_manual_action", "running")
            handoff.manual_otp = manual_otp
            handoff.event.set()

    async def _transition(
        self, task_id: int, previous: ManualHandoffStatus, current: ManualHandoffStatus
    ) -> None:
        async with self._sessions.begin() as session:
            changed_id = await session.scalar(
                update(Task)
                .where(Task.id == task_id, Task.status == previous)
                .values(status=current)
                .returning(Task.id)
            )
            if changed_id is None:
                await self._require_task(session, task_id)
                raise HandoffConflict(f"The task must be {previous} to change to {current}")

    async def _cancel_pause(self, task_id: int) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(Task)
                .where(Task.id == task_id, Task.status == "needs_manual_action")
                .values(status="failed", error_message="Manual verification was interrupted")
            )

    @staticmethod
    async def _require_task(session: AsyncSession, task_id: int) -> None:
        if await session.scalar(select(Task.id).where(Task.id == task_id)) is None:
            raise TaskNotFound
