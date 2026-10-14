import asyncio
from ast import literal_eval
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pandas as pd
import streamlit as st
from sqlalchemy import create_engine, distinct, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from shared.config import config
from shared.models import (
    MediaType,
    Message,
    PersonaState,
    Quest,
    QuestStatus,
    Task,
    TaskStatus,
    User,
    UserPreference,
    UserQuest,
)
from shared.persona import DEFAULT_PERSONA_PROFILE
from shared.sqlite_pragmas import configure_sqlite_pragmas_for_engine
from shared.storage.factory import create_storage


class View(StrEnum):
    USERS = "users"
    SESSIONS = "sessions"
    MESSAGES = "messages"


STATE_ATTRIBUTES = {
    "password": "",
    "view": View.USERS,
}

VIEW_SPECIFIC_ATTRIBUTES = {
    View.USERS: [],
    View.SESSIONS: ["user_id"],
    View.MESSAGES: ["user_id", "session_date"],
}

REFERENCE_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def initialize_session_state_from_query_params():
    for param in STATE_ATTRIBUTES:
        st.session_state[f"_{param}"] = st.query_params.get(param, STATE_ATTRIBUTES[param])

    view = st.session_state.get("_view", View.USERS)
    for param in VIEW_SPECIFIC_ATTRIBUTES.get(view, []):
        value = st.query_params.get(param)
        if value:
            try:
                st.session_state[f"_init_{param}"] = literal_eval(value)
            except (ValueError, SyntaxError):
                st.session_state[f"_init_{param}"] = value


def update_query_params():
    st.query_params.clear()

    for attr in STATE_ATTRIBUTES:
        session_key = f"_{attr}"
        if session_key in st.session_state:
            value = st.session_state.get(session_key)
            if value:
                st.query_params[attr] = value

    view = st.session_state.get("_view")
    if view is not None:
        for attr in VIEW_SPECIFIC_ATTRIBUTES.get(view, []):
            value = st.session_state.get(f"_{attr}")
            if value is not None:
                st.query_params[attr] = str(value)


def _project_root() -> Path:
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
            database = _project_root() / database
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


def _now_ts() -> int:
    return int(datetime.now(tz=UTC).timestamp())


def _load_user_preferences(session: Session, user_id: int) -> dict[str, str]:
    rows = session.query(UserPreference).filter(UserPreference.user_id == user_id).all()
    return {str(row.key): str(row.value) for row in rows}


def _upsert_user_preferences(
    session: Session,
    user_id: int,
    updates: dict[str, str],
) -> None:
    now_ts = _now_ts()
    for key, value in updates.items():
        pref = (
            session.query(UserPreference)
            .filter(UserPreference.user_id == user_id)
            .filter(UserPreference.key == key)
            .first()
        )
        if pref:
            pref.value = value
            pref.updated_at_ts = now_ts
        else:
            session.add(
                UserPreference(
                    user_id=user_id,
                    key=key,
                    value=value,
                    updated_at_ts=now_ts,
                )
            )
    session.commit()


def _reference_photos_dir_for_user(user_id: int) -> Path:
    return _project_root() / "var" / "reference_photos" / f"user_{user_id}"


def _relative_to_root(path: Path) -> str:
    try:
        return str(path.relative_to(_project_root()))
    except ValueError:
        return str(path)


def _format_timestamp(ts: int | None) -> str:
    if not ts:
        return "—"
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def _format_date(ts: int | None) -> str:
    if not ts:
        return "—"
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return dt.strftime("%Y-%m-%d")


def _session_date_expr(session: Session, created_at_ts: Any) -> Any:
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


def _get_media_data_uri(media_file_key: str, mime_type: str | None) -> str | None:
    import base64

    data = _load_media_bytes(media_file_key)
    if not data:
        return None
    mime = mime_type or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(data).decode('utf-8')}"


def users_view():
    st.title("Users")

    password = st.session_state.get("_password", "")

    with db_session_scope() as session:
        session_date_expr = _session_date_expr(session, Message.created_at_ts)

        users_query = (
            session.query(
                User.id,
                User.telegram_id,
                User.telegram_username,
                User.first_name,
                User.last_name,
                User.metrika_id,
                User.created_at_ts,
                func.count(Message.id).label("total_messages"),
                func.count(distinct(session_date_expr)).label("total_sessions"),
            )
            .outerjoin(Message, Message.user_id == User.id)
            .group_by(User.id)
            .order_by(User.created_at_ts.desc())
            .all()
        )

        persona_states = {ps.user_id: ps for ps in session.query(PersonaState).all()}

    if not users_query:
        st.warning("No users found.")
        return

    users_data = []
    for user_stats in users_query:
        display_name = f"{user_stats.first_name or ''} {user_stats.last_name or ''}".strip()
        if not display_name:
            display_name = str(user_stats.telegram_id)

        username_display = (
            f"@{user_stats.telegram_username}" if user_stats.telegram_username else "—"
        )

        persona = persona_states.get(user_stats.id)
        relationship = "—"
        mood = "—"
        if persona:
            relationship = persona.relationship_stage.value
            mood = persona.current_mood.value

        users_data.append(
            {
                "link": f"/?password={password}&view={View.SESSIONS}&user_id={user_stats.id}",
                "id": user_stats.id,
                "telegram_id": user_stats.telegram_id,
                "name": display_name,
                "username": username_display,
                "metrika_id": user_stats.metrika_id or "—",
                "relationship": relationship,
                "mood": mood,
                "sessions": user_stats.total_sessions,
                "messages": user_stats.total_messages,
                "created_at": datetime.fromtimestamp(user_stats.created_at_ts, tz=UTC),
            }
        )

    st.dataframe(
        users_data,
        column_config={
            "link": st.column_config.LinkColumn("->", width="small", display_text="Open"),
            "id": st.column_config.NumberColumn("ID", width=60),
            "telegram_id": st.column_config.NumberColumn("Telegram ID", width=120),
            "name": st.column_config.TextColumn("Name", width="medium"),
            "username": st.column_config.TextColumn("Username", width="small"),
            "metrika_id": st.column_config.TextColumn("Metrika", width="small"),
            "relationship": st.column_config.TextColumn("Relationship", width="small"),
            "mood": st.column_config.TextColumn("Mood", width="small"),
            "sessions": st.column_config.NumberColumn("Sessions", width=80),
            "messages": st.column_config.NumberColumn("Messages", width=80),
            "created_at": st.column_config.DatetimeColumn("Created", format="YYYY-MM-DD HH:mm"),
        },
        hide_index=True,
        use_container_width=True,
    )


def sessions_view():
    st.title("Sessions")

    user_id = st.session_state.get("_user_id")
    password = st.session_state.get("_password", "")

    if user_id is not None:
        show_user_info(user_id)

    with db_session_scope() as session:
        session_date_expr = _session_date_expr(session, Message.created_at_ts)
        query = (
            session.query(
                session_date_expr.label("session_date"),
                func.count(Message.id).label("message_count"),
                func.min(Message.created_at_ts).label("first_message_ts"),
                func.max(Message.created_at_ts).label("last_message_ts"),
            )
            .group_by(session_date_expr)
            .order_by(session_date_expr.desc())
        )

        if user_id is not None:
            query = query.filter(Message.user_id == user_id)

        sessions = query.all()

        first_messages = {}
        if sessions:
            for s in sessions:
                first_msg_query = session.query(
                    Message.text, Message.media_type, Message.media_file_key, Message.mime_type
                ).filter(session_date_expr == s.session_date)
                if user_id is not None:
                    first_msg_query = first_msg_query.filter(Message.user_id == user_id)
                first_msg = first_msg_query.order_by(Message.created_at_ts.asc()).first()
                if first_msg:
                    first_messages[s.session_date] = first_msg

    if not sessions:
        st.info("No sessions found.")
        return

    sessions_data = []
    for s in sessions:
        target_user_id = user_id or 0

        preview_text = "—"
        preview_image = None

        first_msg = first_messages.get(s.session_date)
        if first_msg:
            if first_msg.text:
                preview_text = (
                    first_msg.text[:100] + "..." if len(first_msg.text) > 100 else first_msg.text
                )
            if first_msg.media_file_key and first_msg.media_type == MediaType.photo:
                preview_image = _get_media_data_uri(first_msg.media_file_key, first_msg.mime_type)

        sessions_data.append(
            {
                "link": f"/?password={password}&view={View.MESSAGES}&user_id={target_user_id}&session_date='{s.session_date}'",
                "date": s.session_date,
                "messages": s.message_count,
                "started": datetime.fromtimestamp(s.first_message_ts, tz=UTC)
                if s.first_message_ts
                else None,
                "ended": datetime.fromtimestamp(s.last_message_ts, tz=UTC)
                if s.last_message_ts
                else None,
                "preview": preview_text,
                "image": preview_image,
            }
        )

    st.dataframe(
        sessions_data,
        column_config={
            "link": st.column_config.LinkColumn("->", width="small", display_text="Open"),
            "date": st.column_config.TextColumn("Date", width="small"),
            "messages": st.column_config.NumberColumn("Messages", width=80),
            "started": st.column_config.DatetimeColumn("Started", format="HH:mm:ss"),
            "ended": st.column_config.DatetimeColumn("Ended", format="HH:mm:ss"),
            "preview": st.column_config.TextColumn("First Message", width="large"),
            "image": st.column_config.ImageColumn("Image", width="small"),
        },
        hide_index=True,
        use_container_width=True,
    )


def messages_view():
    st.title("Messages")

    user_id = st.session_state.get("_user_id")
    session_date = st.session_state.get("_session_date")
    password = st.session_state.get("_password", "")

    if user_id is not None:
        show_user_info(user_id)

    with db_session_scope() as session:
        session_date_expr = _session_date_expr(session, Message.created_at_ts)
        query = session.query(Message).order_by(Message.created_at_ts.desc())

        if user_id is not None and user_id != 0:
            query = query.filter(Message.user_id == user_id)

        if session_date is not None:
            clean_date = session_date.strip("'\"")
            query = query.filter(session_date_expr == clean_date)

        messages = query.limit(200).all()

    if not messages:
        st.info("No messages found.")
        return

    include_user_column = user_id is None or user_id == 0

    messages_data = []
    for msg in messages:
        role_value = msg.role.value if hasattr(msg.role, "value") else str(msg.role)

        image_value = None
        if msg.media_file_key and msg.media_type == MediaType.photo:
            image_value = _get_media_data_uri(msg.media_file_key, msg.mime_type)

        row = {
            "id": msg.id,
            "tg_id": msg.message_telegram_id,
            "created_at": datetime.fromtimestamp(msg.created_at_ts, tz=UTC),
            "role": role_value,
            "text": msg.text or "",
            "media_type": msg.media_type.value if msg.media_type else "—",
            "image": image_value,
        }

        if include_user_column and msg.user_id:
            display_text = f"user_{msg.user_id}"
            row["user"] = (
                f"/?password={password}&view={View.SESSIONS}&user_id={msg.user_id}&display={quote(display_text, safe='@-_')}"
            )

        messages_data.append(row)

    df = pd.DataFrame(messages_data)

    column_config = {
        "id": st.column_config.NumberColumn("ID", width=60),
        "tg_id": st.column_config.NumberColumn("TG ID", width=100),
        "created_at": st.column_config.DatetimeColumn("Time", format="YYYY-MM-DD HH:mm:ss"),
        "role": st.column_config.TextColumn("Role", width="small"),
        "text": st.column_config.TextColumn("Text", width="large"),
        "media_type": st.column_config.TextColumn("Media", width="small"),
        "image": st.column_config.ImageColumn("Image", width="small"),
    }

    if include_user_column:
        column_config["user"] = st.column_config.LinkColumn(
            "User",
            width="small",
            display_text=r"user_id=(\d+)",
        )

    highlight_bg = "rgba(61, 157, 243, 0.16)"

    def _highlight_user_rows(row):
        if row.role == "user":
            return [f"background-color: {highlight_bg}" for _ in row]
        return ["" for _ in row]

    df_styled = df.style.apply(_highlight_user_rows, axis=1)

    st.dataframe(
        df_styled,
        column_config=column_config,
        hide_index=True,
        use_container_width=True,
    )


def show_user_info(user_id: int):
    with db_session_scope() as session:
        user = session.get(User, user_id)
        if not user:
            return

        persona = session.query(PersonaState).filter(PersonaState.user_id == user_id).first()
        preferences = _load_user_preferences(session, user_id)

        user_quests = (
            session.query(UserQuest, Quest)
            .join(Quest, UserQuest.quest_id == Quest.id)
            .filter(UserQuest.user_id == user_id)
            .order_by(Quest.priority.desc())
            .all()
        )

        user_quest_ids = [uq.quest_id for uq, _ in user_quests]
        available_quests = (
            session.query(Quest)
            .filter(Quest.id.notin_(user_quest_ids) if user_quest_ids else True)
            .order_by(Quest.priority.desc())
            .all()
        )

        pending_tasks = (
            session.query(func.count(Task.id))
            .filter(Task.user_id == user_id, Task.status == TaskStatus.pending)
            .scalar()
        )

        message_count = (
            session.query(func.count(Message.id)).filter(Message.user_id == user_id).scalar()
        )

    with st.container():
        st.markdown("---")
        col1, col2 = st.columns([1, 1])

        with col1:
            display_name = f"{user.first_name or ''} {user.last_name or ''}".strip()
            if not display_name:
                display_name = f"User {user.telegram_id}"
            st.subheader(display_name)

            if user.telegram_username:
                st.write(f"**Username:** @{user.telegram_username}")
            st.write(f"**Telegram ID:** {user.telegram_id}")
            st.write(f"**User ID:** {user.id}")
            if user.metrika_id:
                st.write(f"**Metrika:** {user.metrika_id}")
            st.write(f"**Created:** {_format_timestamp(user.created_at_ts)}")
            st.write(f"**Messages:** {message_count}")
            st.write(f"**Pending tasks:** {pending_tasks or 0}")
            if user.location:
                st.write(f"**Location:** {user.location}")
            if user.timezone:
                st.write(f"**Timezone:** {user.timezone}")

        with col2:
            st.subheader("Persona State")
            if persona:
                st.write(f"**Relationship:** {persona.relationship_stage.value}")
                st.write(f"**Mood:** {persona.current_mood.value}")
                if persona.mood_reason:
                    st.write(f"**Mood reason:** {persona.mood_reason}")
                st.write(f"**Energy:** {persona.energy_level}/10")
                st.progress(persona.closeness / 100, text=f"Closeness: {persona.closeness}%")
                st.progress(persona.trust / 100, text=f"Trust: {persona.trust}%")
                st.progress(persona.affection / 100, text=f"Affection: {persona.affection}%")
            else:
                st.info("No persona state yet")

        st.subheader("Persona Settings")
        default_profile = DEFAULT_PERSONA_PROFILE
        with st.form(key=f"persona_settings_{user_id}"):
            name = st.text_input(
                "Name",
                value=preferences.get("persona_name", ""),
                placeholder=default_profile["name"],
            )
            age = st.text_input(
                "Age",
                value=preferences.get("persona_age", ""),
                placeholder=str(default_profile["age"]),
            )
            city = st.text_input(
                "City (nominative)",
                value=preferences.get("persona_city", ""),
                placeholder=default_profile["city"],
            )
            city_in = st.text_input(
                "City (locative)",
                value=preferences.get("persona_city_in", ""),
                placeholder=default_profile["city_in"],
                help="Например: Москве, Париже. Будет использовано как «живёшь в ...»",
            )
            area = st.text_input(
                "Area / district",
                value=preferences.get("persona_area", ""),
                placeholder=default_profile["area"],
            )
            occupation = st.text_input(
                "Occupation",
                value=preferences.get("persona_job", ""),
                placeholder=default_profile["occupation"],
            )
            intro = st.text_area(
                "Intro (short bio line)",
                value=preferences.get("persona_intro", ""),
                placeholder=default_profile["intro"],
            )
            bio = st.text_area(
                "Bio / Description",
                value=preferences.get("persona_bio", ""),
            )
            traits = st.text_area(
                "Traits (comma or newline separated)",
                value=preferences.get("persona_traits", ""),
            )
            languages = st.text_input(
                "Languages",
                value=preferences.get("persona_languages", ""),
                placeholder=default_profile["languages"],
            )
            extra_rules = st.text_area(
                "Extra persona rules (one per line)",
                value=preferences.get("persona_extra_rules", ""),
            )
            save_persona = st.form_submit_button("Save persona settings")

        if save_persona:
            updates = {
                "persona_name": name,
                "persona_age": age,
                "persona_city": city,
                "persona_city_in": city_in,
                "persona_area": area,
                "persona_job": occupation,
                "persona_intro": intro,
                "persona_bio": bio,
                "persona_traits": traits,
                "persona_languages": languages,
                "persona_extra_rules": extra_rules,
            }
            with db_session_scope() as session:
                _upsert_user_preferences(session, user_id, updates)
            st.success("Persona settings saved.")
            st.rerun()

        if st.button("Reset persona settings to defaults", key=f"reset_persona_{user_id}"):
            reset_updates = {
                "persona_name": "",
                "persona_age": "",
                "persona_city": "",
                "persona_city_in": "",
                "persona_area": "",
                "persona_job": "",
                "persona_intro": "",
                "persona_bio": "",
                "persona_traits": "",
                "persona_languages": "",
                "persona_extra_rules": "",
            }
            with db_session_scope() as session:
                _upsert_user_preferences(session, user_id, reset_updates)
            st.success("Persona settings reset to defaults.")
            st.rerun()

        st.subheader("Reference Photo")
        reference_dir_pref = preferences.get("persona_reference_dir", "").strip()
        reference_file_pref = preferences.get("persona_reference_file", "").strip()
        default_reference_dir = _reference_photos_dir_for_user(user_id)
        if reference_dir_pref:
            reference_dir = Path(reference_dir_pref)
            if not reference_dir.is_absolute():
                reference_dir = _project_root() / reference_dir
        else:
            reference_dir = default_reference_dir

        st.caption(f"Directory: {_relative_to_root(reference_dir)}")
        reference_dir.mkdir(parents=True, exist_ok=True)
        reference_files = sorted(
            [
                path
                for path in reference_dir.iterdir()
                if path.is_file() and path.suffix.lower() in REFERENCE_PHOTO_EXTENSIONS
            ],
            key=lambda p: p.name.lower(),
        )

        if reference_files:
            names = [path.name for path in reference_files]
            selected_index = 0
            if reference_file_pref in names:
                selected_index = names.index(reference_file_pref)
            selected_name = st.selectbox(
                "Active reference photo",
                names,
                index=selected_index,
                key=f"reference_select_{user_id}",
            )
            selected_path = reference_dir / selected_name
            if selected_path.exists():
                st.image(str(selected_path), width=240)

            if st.button("Use selected reference photo", key=f"use_ref_{user_id}"):
                updates = {
                    "persona_reference_dir": _relative_to_root(reference_dir),
                    "persona_reference_file": selected_name,
                }
                with db_session_scope() as session:
                    _upsert_user_preferences(session, user_id, updates)
                st.success("Reference photo selection saved.")
                st.rerun()
        else:
            st.info("No reference photos uploaded yet.")

        uploaded = st.file_uploader(
            "Upload reference photo",
            type=["jpg", "jpeg", "png", "webp"],
            key=f"reference_upload_{user_id}",
        )
        replace_existing = st.checkbox(
            "Replace existing photos",
            value=True,
            key=f"reference_replace_{user_id}",
        )
        if st.button("Save uploaded photo", key=f"reference_save_{user_id}"):
            if uploaded is None:
                st.warning("Upload a photo first.")
            else:
                target_dir = reference_dir
                target_dir.mkdir(parents=True, exist_ok=True)
                if replace_existing:
                    for path in target_dir.iterdir():
                        if path.is_file() and path.suffix.lower() in REFERENCE_PHOTO_EXTENSIONS:
                            path.unlink(missing_ok=True)

                suffix = Path(uploaded.name).suffix.lower() or ".jpg"
                safe_stem = Path(uploaded.name).stem or "reference"
                if replace_existing:
                    filename = f"{safe_stem}{suffix}"
                else:
                    timestamp = datetime.now(tz=UTC).strftime("%Y%m%d_%H%M%S")
                    filename = f"{safe_stem}_{timestamp}{suffix}"

                target_path = target_dir / filename
                target_path.write_bytes(uploaded.getbuffer())

                updates = {
                    "persona_reference_dir": _relative_to_root(target_dir),
                    "persona_reference_file": filename,
                }
                with db_session_scope() as session:
                    _upsert_user_preferences(session, user_id, updates)
                st.success("Reference photo uploaded.")
                st.rerun()

        st.subheader("Quests")

        if user_quests:
            quests_data = []
            for uq, quest in user_quests:
                status_icon = {
                    QuestStatus.locked: "LOCKED",
                    QuestStatus.available: "AVAILABLE",
                    QuestStatus.in_progress: "IN PROGRESS",
                    QuestStatus.completed: "COMPLETED",
                }.get(uq.status, str(uq.status))

                quests_data.append(
                    {
                        "status": status_icon,
                        "title": quest.title,
                        "category": quest.category.value,
                        "achievement": quest.achievement_name,
                        "required_stage": quest.required_stage.value,
                        "rewards": f"+{quest.closeness_reward}c / +{quest.trust_reward}t / +{quest.affection_reward}a",
                        "completed_at": _format_timestamp(uq.completed_at_ts)
                        if uq.completed_at_ts
                        else "-",
                    }
                )

            st.dataframe(
                quests_data,
                column_config={
                    "status": st.column_config.TextColumn("Status", width="small"),
                    "title": st.column_config.TextColumn("Title", width="medium"),
                    "category": st.column_config.TextColumn("Category", width="small"),
                    "achievement": st.column_config.TextColumn("Achievement", width="medium"),
                    "required_stage": st.column_config.TextColumn("Required Stage", width="small"),
                    "rewards": st.column_config.TextColumn("Rewards", width="small"),
                    "completed_at": st.column_config.TextColumn("Completed", width="small"),
                },
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.info("No quests assigned yet")

        if available_quests:
            with st.expander(f"Available quests not started ({len(available_quests)})"):
                available_data = []
                for quest in available_quests:
                    available_data.append(
                        {
                            "title": quest.title,
                            "category": quest.category.value,
                            "required_stage": quest.required_stage.value,
                            "rewards": f"+{quest.closeness_reward}c / +{quest.trust_reward}t / +{quest.affection_reward}a",
                        }
                    )
                st.dataframe(available_data, hide_index=True, use_container_width=True)

        st.markdown("---")


def sidebar_filters():
    view = st.session_state.get("_view", View.USERS)
    attributes = VIEW_SPECIFIC_ATTRIBUTES.get(view, [])

    if "user_id" in attributes:
        with db_session_scope() as session:
            users = session.query(User).order_by(User.created_at_ts.desc()).all()
            user_ids = [user.id for user in users]
            user_displays = {}
            for user in users:
                display = f"{user.first_name or ''} {user.last_name or ''}".strip()
                if user.telegram_username:
                    display += f" (@{user.telegram_username})"
                elif not display:
                    display = str(user.telegram_id)
                user_displays[user.id] = display

        init_user_id = st.session_state.pop("_init_user_id", None)
        current_user_id = st.session_state.get("_user_id", init_user_id)
        current_index = None
        if current_user_id in user_ids:
            current_index = user_ids.index(current_user_id)

        st.selectbox(
            "User",
            user_ids,
            key="_user_id",
            index=current_index,
            format_func=lambda x: user_displays.get(x, str(x)),
        )

    if "session_date" in attributes and st.session_state.get("_user_id") is not None:
        user_id = st.session_state.get("_user_id")
        with db_session_scope() as session:
            session_date_expr = _session_date_expr(session, Message.created_at_ts)
            dates = (
                session.query(session_date_expr)
                .filter(Message.user_id == user_id)
                .distinct()
                .order_by(session_date_expr.desc())
                .all()
            )
            date_options = [d[0] for d in dates if d[0]]

        init_session_date = st.session_state.pop("_init_session_date", None)
        current_date = st.session_state.get("_session_date", init_session_date)
        if current_date:
            current_date = str(current_date).strip("'\"")
        current_index = None
        if current_date in date_options:
            current_index = date_options.index(current_date)

        st.selectbox(
            "Session Date",
            date_options,
            key="_session_date",
            index=current_index,
        )


def main():
    st.set_page_config(
        page_title="companion Admin",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    if "first_load" not in st.session_state:
        initialize_session_state_from_query_params()
        st.session_state["first_load"] = True

    update_query_params()

    with st.sidebar:
        st.title("companion Admin")

        st.text_input("Password", key="_password", type="password")
        if not config.admin_password:
            st.error("Set ADMIN_PASSWORD before starting the admin panel")
            return
        if config.admin_password:
            if not st.session_state.get("_password"):
                st.warning("Enter password to continue")
                return
            if st.session_state.get("_password") != config.admin_password:
                st.error("Invalid password")
                return

        st.divider()

        st.selectbox(
            "View",
            list(View),
            key="_view",
            format_func=lambda v: {
                View.USERS: "Users",
                View.SESSIONS: "Sessions",
                View.MESSAGES: "Messages",
            }.get(v, v),
        )

        sidebar_filters()

        st.divider()

        with db_session_scope() as session:
            total_users = session.query(func.count(User.id)).scalar() or 0
            total_messages = session.query(func.count(Message.id)).scalar() or 0
            last_message_ts = session.query(func.max(Message.created_at_ts)).scalar()

        st.metric("Total Users", total_users)
        st.metric("Total Messages", total_messages)
        st.caption(f"Last activity: {_format_timestamp(last_message_ts)}")

    match st.session_state.get("_view", View.USERS):
        case View.USERS:
            users_view()
        case View.SESSIONS:
            sessions_view()
        case View.MESSAGES:
            messages_view()


if __name__ == "__main__":
    main()
