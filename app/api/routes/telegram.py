from typing import Annotated

from fastapi import APIRouter, Depends, status
from sqlalchemy import text, update
from telegram import Bot
from telegram.error import TelegramError

from app.api.deps import get_current_manager
from app.api.errors import ApiError, ErrorCodes
from app.core.config import settings
from app.db.models import Manager
from app.db.session import SessionLocal

router = APIRouter(tags=["telegram"])


@router.get("/me/telegram-capture")
async def capture_telegram_chat(
    manager: Annotated[Manager, Depends(get_current_manager)],
) -> dict[str, int]:
    """
    Capture the authenticated manager's Telegram chat_id.

    Calls Telegram getUpdates, filters updates whose message text
    contains the manager's email (case-insensitive), selects the most
    recent match, and persists chat_id on the manager's row.

    Args:
        manager: Authenticated manager from JWT (dependency).

    Returns:
        dict with the captured telegram_chat_id.

    Raises:
        ApiError: 503 if Telegram bot token is not configured.
        ApiError: 502 if Telegram API call fails.
        ApiError: 404 if no message containing the manager email is found.
    """
    if not settings.TELEGRAM_BOT_TOKEN:
        raise ApiError(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code=ErrorCodes.SERVICE_UNAVAILABLE,
            message="Telegram bot is not configured",
        )

    try:
        async with Bot(token=settings.TELEGRAM_BOT_TOKEN) as bot:
            updates = await bot.get_updates(allowed_updates=["message"])
    except TelegramError as exc:
        raise ApiError(
            status_code=status.HTTP_502_BAD_GATEWAY,
            code=ErrorCodes.EXTERNAL_API_ERROR,
            message="Unable to retrieve Telegram updates",
        ) from exc

    matching_chats = []
    for update_item in updates:
        message = update_item.message
        if (
            message is not None
            and message.text is not None
            and manager.email.casefold() in message.text.casefold()
        ):
            matching_chats.append((update_item.update_id, message.chat.id))

    if not matching_chats:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=ErrorCodes.NOT_FOUND,
            message="No Telegram message containing the manager email was found",
        )

    _, chat_id = max(matching_chats, key=lambda item: item[0])

    async with SessionLocal() as session:
        await session.execute(text(f"SET LOCAL app.manager_id = {manager.id}"))
        await session.execute(
            update(Manager)
            .where(Manager.id == manager.id)
            .values(telegram_chat_id=chat_id)
        )
        await session.commit()

    return {"telegram_chat_id": chat_id}
