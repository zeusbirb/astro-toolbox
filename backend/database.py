from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import MetaData, event, inspect, select
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.schema import CreateColumn

from .models import Base, Proxy, ProxyList, Settings, ShippingProfile, Task

DEFAULT_DATABASE_URL = "sqlite+aiosqlite:///./astro_toolbox.db"


def make_engine(database_url: str) -> AsyncEngine:
    engine = create_async_engine(database_url)

    @event.listens_for(engine.sync_engine, "connect")
    def enable_foreign_keys(connection, _connection_record) -> None:
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()

    return engine


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.session_factory() as session:
        yield session


DatabaseSession = Annotated[AsyncSession, Depends(get_session)]


async def initialize_database(engine: AsyncEngine) -> None:
    async with engine.connect() as connection:
        # SQLite only changes foreign-key enforcement outside a database transaction.
        await connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
            await connection.run_sync(Base.metadata.create_all)
            await connection.run_sync(_upgrade_verification_schema)
            await connection.commit()
        finally:
            await connection.rollback()
            await connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def _upgrade_verification_schema(connection: Connection) -> None:
    schema = inspect(connection)
    if all(column["name"] != "verification_mode" for column in schema.get_columns("settings")):
        column = CreateColumn(Settings.__table__.c.verification_mode)
        connection.exec_driver_sql(
            f"ALTER TABLE settings ADD COLUMN {column.compile(dialect=connection.dialect)}"
        )

    if any(
        "needs_manual_action" in check["sqltext"]
        for check in schema.get_check_constraints("tasks")
    ):
        return

    # The previous task CHECK constraint requires a table rebuild to add a status.
    task_table = Task.__table__
    metadata = MetaData()
    for parent in (ProxyList, Proxy, ShippingProfile):
        parent.__table__.to_metadata(metadata)
    upgraded_tasks = task_table.to_metadata(metadata, name="tasks_verification_upgrade")

    schema_objects = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_schema WHERE tbl_name = 'tasks' "
        "AND type IN ('index', 'trigger') AND sql IS NOT NULL"
    ).scalars().all()
    columns = list(task_table.c.keys())
    if {column["name"] for column in schema.get_columns("tasks")} != set(columns):
        raise RuntimeError("The tasks table has unexpected columns. Task data was preserved.")

    upgraded_tasks.create(connection)
    connection.execute(upgraded_tasks.insert().from_select(columns, select(task_table)))
    task_table.drop(connection)
    connection.exec_driver_sql("ALTER TABLE tasks_verification_upgrade RENAME TO tasks")
    for statement in schema_objects:
        connection.exec_driver_sql(statement)
    if connection.exec_driver_sql("PRAGMA foreign_key_check").first() is not None:
        raise RuntimeError("The task upgrade detected invalid foreign keys.")
