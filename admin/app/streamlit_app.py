"""The admin panel. Run it with `uv run companion-admin`."""

import hmac

import streamlit as st
from sqlalchemy import func

from admin.app.data import db_session_scope, format_timestamp
from admin.app.navigation import (
    View,
    initialize_session_state_from_query_params,
    sidebar_filters,
    update_query_params,
)
from admin.app.tables import messages_view, sessions_view, users_view
from shared.config import config
from shared.models import Message, User


def main():
    st.set_page_config(
        page_title="companion Admin",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    with st.sidebar:
        st.title("companion Admin")

        st.text_input("Password", key="_password", type="password")
        if not config.admin_password:
            st.error("Set ADMIN_PASSWORD before starting the admin panel")
            return
        password = st.session_state.get("_password")
        if not password:
            st.warning("Enter password to continue")
            return
        if not hmac.compare_digest(password.encode(), config.admin_password.encode()):
            st.error("Invalid password")
            return

        # Only now: a widget shows a value from the state only if it was set in the run that first
        # draws the widget, and the widgets below are not drawn before the login.
        if "first_load" not in st.session_state:
            initialize_session_state_from_query_params()
            st.session_state["first_load"] = True
        update_query_params()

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
        st.caption(f"Last activity: {format_timestamp(last_message_ts)}")

    match st.session_state.get("_view", View.USERS):
        case View.USERS:
            users_view()
        case View.SESSIONS:
            sessions_view()
        case View.MESSAGES:
            messages_view()


if __name__ == "__main__":
    main()
