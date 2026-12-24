import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from bot.bot.self_chat import service
from shared.config import config
from shared.self_chat import self_chat_role

logger = logging.getLogger(__name__)

router = Router(name="self-chat")
# These commands clear the shared conversation and move it to another chat.
router.message.filter(F.from_user.id.in_(config.admin_telegram_ids))


@router.message(Command("selfchat", "selfchat_stop", "selfchat_reset"))
async def self_chat_command(message: Message, session: AsyncSession) -> None:
    if setting := service.missing_setting():
        await message.answer(f"Self-chat не настроен: нужна настройка {setting}")
        return
    command = message.text.split()[0].split("@")[0]
    try:
        if command == "/selfchat_stop":
            await service.stop(session, message.chat.id)
            text = "Self-chat остановлен"
        elif await service.start(session, message.chat.id, fresh=command == "/selfchat_reset"):
            first = self_chat_role() == "male"
            text = "Self-chat запущен. " + (
                "Пишу первое сообщение..." if first else "Жду сообщение от парня..."
            )
        else:
            text = "Self-chat уже запущен!"
    except (SQLAlchemyError, OSError):
        logger.exception("Self-chat was not changed")
        text = "Не получилось: база второго бота недоступна"
    await message.answer(text)
