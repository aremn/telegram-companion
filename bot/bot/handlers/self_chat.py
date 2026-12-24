from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession
from telegramify_markdown import markdownify

from bot.bot.self_chat.service import reset_self_chat, start_self_chat, stop_self_chat
from shared.config import config

logger = logging.getLogger(__name__)

router = Router(name="self-chat")
# These commands clear the shared conversation and move it to another chat.
router.message.filter(F.from_user.id.in_(config.admin_telegram_ids))


@router.message(Command("selfchat"))
async def selfchat_command(message: Message, session: AsyncSession):
    if not config.self_chat_mode:
        await message.answer(markdownify("self-chat режим выключен"))
        return
    if not message.from_user:
        return
    if not config.self_chat_partner_bot_id:
        await message.answer(markdownify("SELF_CHAT_PARTNER_BOT_ID не настроен"))
        return

    result = await start_self_chat(session, chat_id=message.chat.id)
    if result == "already_started":
        await message.answer(markdownify("Self-chat уже запущен!"))
        return

    role = result
    if role == "male":
        await message.answer(markdownify("Self-chat запущен. Пишу первое сообщение..."))
    else:
        await message.answer(markdownify("Self-chat запущен. Жду сообщение от парня..."))


@router.message(Command("selfchat_stop"))
async def selfchat_stop_command(message: Message, session: AsyncSession):
    if not message.from_user:
        return
    if not config.self_chat_partner_bot_id:
        await message.answer(markdownify("SELF_CHAT_PARTNER_BOT_ID не настроен"))
        return

    await stop_self_chat(session, chat_id=message.chat.id)
    await message.answer(markdownify("Self-chat остановлен"))


@router.message(Command("selfchat_reset"))
async def selfchat_reset_command(message: Message, session: AsyncSession):
    if not message.from_user:
        return
    if not config.self_chat_mode:
        await message.answer(markdownify("self-chat режим выключен"))
        return
    if not config.self_chat_partner_bot_id:
        await message.answer(markdownify("SELF_CHAT_PARTNER_BOT_ID не настроен"))
        return

    role = await reset_self_chat(session, chat_id=message.chat.id)
    if role == "male":
        await message.answer(markdownify("Self-chat сброшен. Пишу первое сообщение..."))
    else:
        await message.answer(markdownify("Self-chat сброшен. Жду сообщение от парня..."))
