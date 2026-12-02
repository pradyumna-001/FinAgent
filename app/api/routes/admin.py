from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import get_admin_manager
from app.db.models import Manager
from app.db.session import SessionLocal
from app.schemas.pipeline import AdminCreateManagerRequest, AdminCreateManagerResponse

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/managers", response_model=AdminCreateManagerResponse)
async def create_manager(
    payload: AdminCreateManagerRequest,
    admin: Annotated[Manager, Depends(get_admin_manager)],
) -> JSONResponse:
    """
    Create a new manager account.

    Validates admin privileges, creates a Manager row with the provided
    name, email, and password_hash, and stores it using the admin bypass
    role to override RLS manager-isolation.

    Args:
        payload: AdminCreateManagerRequest with name, email, and password_hash.
        admin: Authenticated admin manager from JWT (dependency).

    Returns:
        JSONResponse with id, name, email, is_admin, and telegram_chat_id.

    Raises:
        HTTPException: 403 if the caller is not an admin.
    """
    async with SessionLocal() as session:
        await session.execute(text("SET ROLE finagent_app_admin"))

        try:
            manager = Manager(
                name=payload.name,
                email=payload.email,
                password_hash=payload.password_hash,
                is_admin=False,
                telegram_chat_id=None
            )

            session.add(manager)
            await session.flush()

            await session.execute(text("RESET ROLE"))
        except Exception:
            await session.execute(text("RESET ROLE"))
            raise

        response = AdminCreateManagerResponse(
            id=manager.id,
            name=manager.name,
            email=manager.email,
            is_admin=manager.is_admin,
            telegram_chat_id=manager.telegram_chat_id
        )

        return JSONResponse(
            content=response.model_dump(mode="json"),
            status_code=status.HTTP_201_CREATED
        )

