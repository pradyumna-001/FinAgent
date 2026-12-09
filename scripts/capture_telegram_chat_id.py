import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import text
from telegram import Bot, Update

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import settings
from app.db.session import SessionLocal


def _latest_matching_chat_id(updates: Sequence[Update], email: str) -> int | None:
    matches: list[tuple[int, int]] = []
    for update in updates:
        message = update.message
        if (
            message is not None
            and message.text is not None
            and email.casefold() in message.text.casefold()
        ):
            matches.append((update.update_id, message.chat.id))

    if not matches:
        return None

    return max(matches, key=lambda match: match[0])[1]


async def capture_telegram_chat_id(email: str) -> int:
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")

    async with Bot(token=settings.TELEGRAM_BOT_TOKEN) as bot:
        updates = await bot.get_updates(allowed_updates=["message"])

    chat_id = _latest_matching_chat_id(updates, email)
    if chat_id is None:
        raise RuntimeError(f"No Telegram message containing {email!r} was found")

    async with SessionLocal() as session:
        await session.execute(text("SET ROLE finagent_app_admin"))
        result = await session.execute(
            text(
                "UPDATE managers "
                "SET telegram_chat_id = :chat_id "
                "WHERE email = :email"
            ),
            {"chat_id": chat_id, "email": email},
        )
        if result.rowcount == 0:
            raise RuntimeError(f"No manager found with email {email!r}")

        await session.execute(text("RESET ROLE"))
        await session.commit()

    return chat_id


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Capture a manager's Telegram chat ID from pending bot updates"
    )
    parser.add_argument("--email", required=True, help="Manager email to match")
    args = parser.parse_args()

    chat_id = asyncio.run(capture_telegram_chat_id(args.email))
    print(f"Captured Telegram chat ID {chat_id} for {args.email}.")


if __name__ == "__main__":
    main()
