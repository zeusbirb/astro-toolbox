from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import delete, update
from sqlalchemy.dialects.sqlite import insert

from ..database import DatabaseSession
from ..models import Settings
from ..schemas import SettingsRead, SettingsWrite

router = APIRouter(prefix="/settings", tags=["settings"])
SETTINGS_ID = 1


def settings_values(payload: SettingsWrite, *, exclude_unset: bool = False) -> dict:
    values = payload.model_dump(exclude_unset=exclude_unset)
    for field in ("app_password", "captcha_api_key"):
        secret = values.get(field)
        if secret is not None:
            values[field] = secret.get_secret_value()
    return values


@router.post("", response_model=SettingsRead, status_code=status.HTTP_201_CREATED)
async def create_settings(payload: SettingsWrite, session: DatabaseSession) -> Settings:
    statement = (
        insert(Settings)
        .values(id=SETTINGS_ID, **settings_values(payload))
        .on_conflict_do_nothing(index_elements=[Settings.id])
        .returning(Settings)
    )
    settings = await session.scalar(statement)
    if settings is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Settings already exist")
    await session.commit()
    return settings


@router.get("", response_model=SettingsRead)
async def get_settings(session: DatabaseSession) -> Settings:
    settings = await session.get(Settings, SETTINGS_ID)
    if settings is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Settings have not been created")
    return settings


@router.patch("", response_model=SettingsRead)
async def update_settings(payload: SettingsWrite, session: DatabaseSession) -> Settings:
    values = settings_values(payload, exclude_unset=True)
    if not values:
        return await get_settings(session)

    statement = update(Settings).where(Settings.id == SETTINGS_ID).values(**values)
    settings = await session.scalar(statement.returning(Settings))
    if settings is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Settings have not been created")
    await session.commit()
    return settings


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_settings(session: DatabaseSession) -> Response:
    statement = delete(Settings).where(Settings.id == SETTINGS_ID).returning(Settings.id)
    if await session.scalar(statement) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Settings have not been created")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
