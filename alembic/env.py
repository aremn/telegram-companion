import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import context
from shared.config import config as app_config
from shared.db import async_engine_kwargs
from shared.models import Base

config = context.config
config.set_main_option("sqlalchemy.url", app_config.database_url)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


async def run_async_migrations() -> None:
    engine = create_async_engine(
        app_config.database_url,
        **async_engine_kwargs(app_config.database_url),
        poolclass=pool.NullPool,
    )

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    await engine.dispose()
    print("All tables created successfully from models!")


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


run_migrations_online()
