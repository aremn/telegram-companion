"""Which page is open, for which user and day. The address keeps it, so a page can be linked."""

from enum import StrEnum
from typing import Any

import streamlit as st

from admin.app.data import db_session_scope, display_name, session_date_expr
from shared.models import Message, User


class View(StrEnum):
    USERS = "users"
    SESSIONS = "sessions"
    MESSAGES = "messages"


STATE_ATTRIBUTES = {
    "view": View.USERS,
}

VIEW_SPECIFIC_ATTRIBUTES = {
    View.USERS: [],
    View.SESSIONS: ["user_id"],
    View.MESSAGES: ["user_id", "session_date"],
}


def initialize_session_state_from_query_params():
    for param in STATE_ATTRIBUTES:
        st.session_state[f"_{param}"] = st.query_params.get(param, STATE_ATTRIBUTES[param])

    view = st.session_state.get("_view", View.USERS)
    for param in VIEW_SPECIFIC_ATTRIBUTES.get(view, []):
        value = st.query_params.get(param)
        if value:
            st.session_state[f"_{param}"] = int(value) if param == "user_id" else value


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


def open_selected(table: str, targets: list[dict[str, Any]], view: View) -> None:
    rows = st.session_state[table].selection.rows
    if rows:
        st.session_state.update(targets[rows[0]])
        st.session_state["_view"] = view


def sidebar_filters():
    view = st.session_state.get("_view", View.USERS)
    attributes = VIEW_SPECIFIC_ATTRIBUTES.get(view, [])

    if "user_id" in attributes:
        with db_session_scope() as session:
            users = session.query(User).order_by(User.created_at_ts.desc()).all()
            user_ids = [user.id for user in users]
            user_displays = {}
            for user in users:
                display = display_name(user)
                if user.telegram_username:
                    display += f" (@{user.telegram_username})"
                user_displays[user.id] = display

        if st.session_state.get("_user_id") not in user_ids:
            st.session_state["_user_id"] = None
        st.selectbox(
            "User",
            user_ids,
            key="_user_id",
            index=None,
            format_func=lambda x: user_displays.get(x, str(x)),
        )

    if "session_date" in attributes and st.session_state.get("_user_id") is not None:
        user_id = st.session_state.get("_user_id")
        with db_session_scope() as session:
            date_expr = session_date_expr(session, Message.created_at_ts)
            dates = (
                session.query(date_expr)
                .filter(Message.user_id == user_id)
                .distinct()
                .order_by(date_expr.desc())
                .all()
            )
            date_options = [d[0] for d in dates if d[0]]

        if st.session_state.get("_session_date") not in date_options:
            st.session_state["_session_date"] = None
        st.selectbox(
            "Session Date",
            date_options,
            key="_session_date",
            index=None,
        )
