"""Ask for it (connectors phase 2 spec P18): any signed-in user asks for a
connector GOAT does not offer yet. The row keeps who asked and the
organization they are in now (none for a user in no organization); the GOAT
team reads the rows in the database. Nothing here logs the note."""

from typing import cast
from uuid import UUID

from fastapi import APIRouter, Body, Depends, status
from pydantic import UUID4
from sqlalchemy import select

from core.db.models.connection import ConnectorRequest
from core.db.models.user import User
from core.db.session import AsyncSession
from core.deps.auth import auth_z
from core.endpoints.deps import get_db, get_user_id
from core.schemas.connector_request import (
    ConnectorRequestCreate,
    ConnectorRequestRead,
)

router = APIRouter()


@router.post(
    "",
    summary="Ask for a connector",
    response_model=ConnectorRequestRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(auth_z)],
)
async def create_connector_request(
    *,
    async_session: AsyncSession = Depends(get_db),
    user_id: UUID4 = Depends(get_user_id),
    request_in: ConnectorRequestCreate = Body(...),
) -> ConnectorRequestRead:
    """Signed in is enough. The organization stored is the caller's own,
    whatever the body says."""
    organization_id: UUID | None = (
        await async_session.execute(
            select(User.organization_id).where(User.id == user_id)
        )
    ).scalar_one_or_none()
    row = ConnectorRequest(
        connector=request_in.connector,
        text=request_in.text,
        user_id=user_id,
        organization_id=organization_id,
    )
    async_session.add(row)
    await async_session.commit()
    await async_session.refresh(row)
    return ConnectorRequestRead(id=cast(UUID, row.id))
