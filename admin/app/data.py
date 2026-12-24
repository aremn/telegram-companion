"""Database, preferences and media for the admin pages."""

import asyncio
import base64
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import streamlit as st
from sqlalchemy import create_engine, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from shared.config import config
from shared.models import User, UserPreference
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.storage.factory import create_storage


def project_root() -> Path:
    current = Path(__file__).resolve().parent
    for path in (current, *current.parents):
        if (path / "pyproject.toml").exists():
            return path
    raise FileNotFoundError("Could not locate project root (missing pyproject.toml).")


def _resolved_database_url() -> tuple[str, dict[str, Any]]:
    url = make_url(config.database_url)
    connect_args: dict[str, Any] = {}

    if url.get_backend_name().startswith("sqlite"):
        database = Path(url.database or "companion.db")
        if not database.is_absolute():
            database = project_root() / database
        connect_args["check_same_thread"] = False
        driver = url.get_backend_name().split("+")[0]
        url = url.set(drivername=driver, database=str(database))
    elif url.get_backend_name() == "postgresql" and url.get_driver_name() == "asyncpg":
        url = url.set(drivername="postgresql+psycopg")

    return url.render_as_string(hide_password=False), connect_args


@st.cache_resource
def get_engine():
    database_url, connect_args = _resolved_database_url()
    engine = create_engine(database_url, future=True, connect_args=connect_args)
    configure_sqlite_pragmas_for_engine(engine)
    return engine


@st.cache_resource
def get_session_factory():
    engine = get_engine()
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@st.cache_resource
def get_storage():
    return create_storage()


@contextmanager
def db_session_scope() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def load_user_preferences(session: Session, user_id: int) -> dict[str, str]:
    rows = session.query(UserPreference).filter(UserPreference.user_id == user_id).all()
    return {str(row.key): str(row.value) for row in rows}


def save_user_preferences(user_id: int, updates: dict[str, str]) -> None:
    now_ts = int(datetime.now(tz=UTC).timestamp())
    with db_session_scope() as session:
        saved = {
            row.key: row
            for row in session.query(UserPreference).filter(
                UserPreference.user_id == user_id, UserPreference.key.in_(updates)
            )
        }
        for key, value in updates.items():
            if key in saved:
                saved[key].value = value
                saved[key].updated_at_ts = now_ts
            else:
                session.add(
                    UserPreference(user_id=user_id, key=key, value=value, updated_at_ts=now_ts)
                )
        session.commit()


def display_name(user: User) -> str:
    return f"{user.first_name or ''} {user.last_name or ''}".strip() or str(user.telegram_id)


def format_timestamp(ts: int | None) -> str:
    if not ts:
        return "—"
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def session_date_expr(session: Session, created_at_ts: Any) -> Any:
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    if dialect_name == "postgresql":
        return func.to_char(func.timezone("utc", func.to_timestamp(created_at_ts)), "YYYY-MM-DD")
    return func.date(created_at_ts, "unixepoch")


def _load_media_bytes(key: str) -> bytes | None:
    storage = get_storage()
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(storage.read(key))
    except FileNotFoundError:
        return None
    finally:
        asyncio.set_event_loop(None)
        loop.close()


def media_data_uri(media_file_key: str, mime_type: str | None) -> str | None:
    data = _load_media_bytes(media_file_key)
    if not data:
        return None
    mime = mime_type or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(data).decode('utf-8')}"
