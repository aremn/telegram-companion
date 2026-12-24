import logging

from aiogram import Router
from aiogram.types import ErrorEvent

from bot.bot.lexicon import Lexicon

logger = logging.getLogger(__name__)
router = Router()


@router.errors()
async def unknown_error_handler(event: ErrorEvent):
    logger.exception(f"Unhandled exception caught in error handler: {event.exception}")
    if event.update.message:
        await event.update.message.answer(Lexicon.UNKNOWN_ERROR_MESSAGE)
