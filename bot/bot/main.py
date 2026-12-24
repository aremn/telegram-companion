import asyncio
import logging
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot.handlers import router as handlers_router
from bot.bot.middlewares.db import DbSessionMiddleware
from bot.bot.persona_worker import start_persona_worker
from bot.bot.self_chat.worker import start_self_chat_worker
from bot.bot.task_worker import start_task_worker
from bot.bot.worker import process_generation_tasks
from bot.llm.models import check_models
from shared.config import config
from shared.db import async_engine_kwargs
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.storage import create_storage


def _project_root() -> Path:
    current_path = Path(__file__).resolve().parent
    for path in (current_path, *current_path.parents):
        candidate = path / "pyproject.toml"
        if candidate.exists():
            return path
    raise FileNotFoundError("Project root with 'pyproject.toml' not found.")


def _prepare_paths() -> str:
    db_url = config.database_url

    project_root = _project_root()

    media_dir = Path(config.media_dir)
    if not media_dir.is_absolute():
        media_dir = project_root / media_dir
        config.media_dir = str(media_dir)
    media_dir.mkdir(parents=True, exist_ok=True)

    return db_url


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await check_models()

    database_url = _prepare_paths()
    engine = create_async_engine(database_url, **async_engine_kwargs(database_url))
    configure_sqlite_pragmas_for_engine(engine.sync_engine)

    session_pool = async_sessionmaker(engine, expire_on_commit=False)
    storage = create_storage()

    bot = Bot(
        token=config.active_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN_V2),
    )
    dispatcher = Dispatcher()

    dispatcher.update.outer_middleware(
        DbSessionMiddleware(session_pool=session_pool, storage=storage)
    )
    dispatcher.include_router(handlers_router)

    commands = [
        BotCommand(command="start", description="Start talking with companion"),
        BotCommand(
            command="clear_memory",
            description="Clear stored conversation context",
        ),
        BotCommand(
            command="achievements",
            description="Show achievements",
        ),
        BotCommand(
            command="selfchat",
            description="Start self-chat mode in this chat",
        ),
        BotCommand(
            command="selfchat_stop",
            description="Stop self-chat in this chat",
        ),
        BotCommand(
            command="selfchat_reset",
            description="Reset self-chat state and start again",
        ),
    ]

    await bot.set_my_commands(commands)
    await bot.set_my_commands(commands, scope=BotCommandScopeAllPrivateChats())
    await bot.set_my_commands(commands, scope=BotCommandScopeAllGroupChats())

    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("Started polling")

    worker_task = asyncio.create_task(process_generation_tasks(bot, session_pool, storage))
    task_worker_task = start_task_worker(bot, session_pool, storage, check_interval=30)
    persona_worker_task = start_persona_worker(session_pool, check_interval_minutes=20)
    self_chat_task = start_self_chat_worker(bot, session_pool, storage, check_interval=4)

    try:
        await dispatcher.start_polling(bot)
    finally:
        worker_task.cancel()
        task_worker_task.cancel()
        persona_worker_task.cancel()
        self_chat_task.cancel()
        try:
            await worker_task
            await task_worker_task
            await persona_worker_task
            await self_chat_task
        except asyncio.CancelledError:
            logging.info("Worker tasks cancelled.")


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
