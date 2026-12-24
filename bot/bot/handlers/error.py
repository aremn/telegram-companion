import logging

from aiogram import Router
from aiogram.filters.exception import ExceptionTypeFilter
from aiogram.types import ErrorEvent

from bot.bot.lexicon import Lexicon
from bot.llm import ContentFilterError

logger = logging.getLogger(__name__)
router = Router()


@router.errors(ExceptionTypeFilter(ContentFilterError))
async def content_filter_error_handler(event: ErrorEvent):
    logger.warning(f"ContentFilterError caught in error handler: {event.exception}")
    if event.update.message:
        await event.update.message.answer(Lexicon.CONTENT_FILTER_ERROR_MESSAGE)


@router.errors()
async def unknown_error_handler(event: ErrorEvent):
    logger.exception(f"Unhandled exception caught in error handler: {event.exception}")
    if event.update.message:
        await event.update.message.answer(Lexicon.UNKNOWN_ERROR_MESSAGE)
