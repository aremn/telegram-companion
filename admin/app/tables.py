"""Lists of users, sessions and messages."""

from datetime import UTC, datetime
from functools import partial

import pandas as pd
import streamlit as st
from sqlalchemy import distinct, func

from admin.app.data import db_session_scope, display_name, media_data_uri, session_date_expr
from admin.app.navigation import View, open_selected
from admin.app.user_page import show_user
from shared.models import MediaType, Message, PersonaState, User

MESSAGES_SHOWN = 200


def users_view():
    st.title("Users")

    with db_session_scope() as session:
        date_expr = session_date_expr(session, Message.created_at_ts)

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
                func.count(distinct(date_expr)).label("total_sessions"),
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
                "id": user_stats.id,
                "telegram_id": user_stats.telegram_id,
                "name": display_name(user_stats),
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
        key="users_table",
        selection_mode="single-row",
        on_select=partial(
            open_selected,
            "users_table",
            [{"_user_id": row["id"]} for row in users_data],
            View.SESSIONS,
        ),
    )


def sessions_view():
    st.title("Sessions")

    user_id = st.session_state.get("_user_id")

    if user_id is not None:
        show_user(user_id)

    with db_session_scope() as session:
        date_expr = session_date_expr(session, Message.created_at_ts)
        query = (
            session.query(
                date_expr.label("session_date"),
                func.count(Message.id).label("message_count"),
                func.min(Message.created_at_ts).label("first_message_ts"),
                func.max(Message.created_at_ts).label("last_message_ts"),
            )
            .group_by(date_expr)
            .order_by(date_expr.desc())
        )

        if user_id is not None:
            query = query.filter(Message.user_id == user_id)

        sessions = query.all()

        ranked = session.query(
            date_expr.label("session_date"),
            Message.text,
            Message.media_type,
            Message.media_file_key,
            Message.mime_type,
            func.row_number()
            .over(partition_by=date_expr, order_by=(Message.created_at_ts, Message.id))
            .label("position"),
        )
        if user_id is not None:
            ranked = ranked.filter(Message.user_id == user_id)
        ranked = ranked.subquery()
        first_messages = {
            row.session_date: row for row in session.query(ranked).filter(ranked.c.position == 1)
        }

    if not sessions:
        st.info("No sessions found.")
        return

    sessions_data = []
    for s in sessions:
        preview_text = "—"
        preview_image = None

        first_msg = first_messages.get(s.session_date)
        if first_msg:
            if first_msg.text:
                preview_text = (
                    first_msg.text[:100] + "..." if len(first_msg.text) > 100 else first_msg.text
                )
            if first_msg.media_file_key and first_msg.media_type == MediaType.photo:
                preview_image = media_data_uri(first_msg.media_file_key, first_msg.mime_type)

        sessions_data.append(
            {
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

    targets = [{"_user_id": user_id or 0, "_session_date": row["date"]} for row in sessions_data]
    st.dataframe(
        sessions_data,
        column_config={
            "date": st.column_config.TextColumn("Date", width="small"),
            "messages": st.column_config.NumberColumn("Messages", width=80),
            "started": st.column_config.DatetimeColumn("Started", format="HH:mm:ss"),
            "ended": st.column_config.DatetimeColumn("Ended", format="HH:mm:ss"),
            "preview": st.column_config.TextColumn("First Message", width="large"),
            "image": st.column_config.ImageColumn("Image", width="small"),
        },
        hide_index=True,
        use_container_width=True,
        key="sessions_table",
        selection_mode="single-row",
        on_select=partial(open_selected, "sessions_table", targets, View.MESSAGES),
    )


def messages_view():
    st.title("Messages")

    user_id = st.session_state.get("_user_id")
    session_date = st.session_state.get("_session_date")

    if user_id is not None:
        show_user(user_id)

    with db_session_scope() as session:
        date_expr = session_date_expr(session, Message.created_at_ts)
        query = session.query(Message).order_by(Message.created_at_ts.desc())

        if user_id is not None and user_id != 0:
            query = query.filter(Message.user_id == user_id)

        if session_date is not None:
            clean_date = session_date.strip("'\"")
            query = query.filter(date_expr == clean_date)

        total = query.count()
        messages = query.limit(MESSAGES_SHOWN).all()

    if not messages:
        st.info("No messages found.")
        return
    if total > len(messages):
        st.caption(f"The last {len(messages)} of {total} messages")

    include_user_column = user_id is None or user_id == 0

    messages_data = []
    for msg in messages:
        role_value = msg.role.value if hasattr(msg.role, "value") else str(msg.role)

        image_value = None
        if msg.media_file_key and msg.media_type == MediaType.photo:
            image_value = media_data_uri(msg.media_file_key, msg.mime_type)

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
            row["user"] = msg.user_id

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
        column_config["user"] = st.column_config.NumberColumn("User ID", width=80)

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
