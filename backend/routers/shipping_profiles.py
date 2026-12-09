from fastapi import APIRouter, HTTPException, Response, status
from sqlalchemy import delete, select, update

from ..database import DatabaseSession
from ..models import ShippingProfile
from ..schemas import ShippingProfileRead, ShippingProfileWrite

router = APIRouter(prefix="/shipping-profiles", tags=["shipping profiles"])


@router.post("", response_model=ShippingProfileRead, status_code=status.HTTP_201_CREATED)
async def create_profile(payload: ShippingProfileWrite, session: DatabaseSession) -> ShippingProfile:
    profile = ShippingProfile(**payload.model_dump())
    session.add(profile)
    await session.commit()
    return profile


@router.get("", response_model=list[ShippingProfileRead])
async def list_profiles(session: DatabaseSession) -> list[ShippingProfile]:
    profiles = await session.scalars(select(ShippingProfile).order_by(ShippingProfile.id))
    return list(profiles)


@router.get("/{profile_id}", response_model=ShippingProfileRead)
async def get_profile(profile_id: int, session: DatabaseSession) -> ShippingProfile:
    profile = await session.get(ShippingProfile, profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Shipping profile not found")
    return profile


@router.put("/{profile_id}", response_model=ShippingProfileRead)
async def replace_profile(
    profile_id: int, payload: ShippingProfileWrite, session: DatabaseSession
) -> ShippingProfile:
    statement = (
        update(ShippingProfile)
        .where(ShippingProfile.id == profile_id)
        .values(**payload.model_dump())
        .returning(ShippingProfile)
    )
    profile = await session.scalar(statement)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Shipping profile not found")
    await session.commit()
    return profile


@router.delete("/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(profile_id: int, session: DatabaseSession) -> Response:
    statement = delete(ShippingProfile).where(ShippingProfile.id == profile_id)
    if await session.scalar(statement.returning(ShippingProfile.id)) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Shipping profile not found")
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
