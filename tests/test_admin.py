from pathlib import Path

import pytest
import streamlit as st
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from admin.app.data import save_user_preferences
from admin.app.user_page import save_photo
from shared.config import config
from shared.models import Base, Message, MessageRole, User, UserPreference

APP = Path(__file__).parent.parent / "admin/app/streamlit_app.py"


@pytest.fixture
def app(tmp_path, monkeypatch):
    st.cache_resource.clear()  # or the app keeps the database of the previous test
    path = (tmp_path / "admin.db").as_posix()
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        user = User(telegram_id=1, telegram_username=None, first_name="Ann", last_name=None)
        session.add(user)
        session.flush()
        session.add(Message(role=MessageRole.user, text="Hello", user_id=user.id))
        for day, text in ((1, "First day"), (1, "Later that day"), (2, "Second day")):
            message = Message(role=MessageRole.user, text=text, user_id=user.id)
            message.created_at_ts = day * 86400 + len(text)
            session.add(message)
    engine.dispose()
    monkeypatch.setattr(config, "database_url", f"sqlite+aiosqlite:///{path}")
    monkeypatch.setattr(config, "admin_password", "pass&123")
    return AppTest.from_file(str(APP), default_timeout=30)


def test_password_opens_the_panel_and_stays_out_of_the_address(app):
    app.run()
    assert not app.dataframe
    app.text_input(key="_password").input("wrong").run()
    assert app.error[0].value == "Invalid password"
    app.text_input(key="_password").input("pass&123").run()
    assert not app.exception
    assert app.dataframe[0].value["name"].tolist() == ["Ann"]
    assert "pass" not in str(app.query_params)


def test_link_opens_the_messages_of_one_user(app):
    app.query_params["view"] = "messages"
    app.query_params["user_id"] = "1"
    app.run()
    app.text_input(key="_password").input("pass&123").run()
    assert not app.exception
    assert app.selectbox(key="_user_id").value == 1


def open_view(app, view, **params):
    for key, value in {"view": view, **params}.items():
        app.query_params[key] = value
    app.run()
    return app.text_input(key="_password").input("pass&123").run()


def saved_preferences():
    engine = create_engine(config.database_url.replace("+aiosqlite", ""))
    with Session(engine) as session:
        values = {p.key: p.value for p in session.query(UserPreference)}
    engine.dispose()
    return values


@pytest.mark.parametrize("params", [{}, {"user_id": "1"}])
def test_each_day_is_shown_with_its_first_message(app, params):
    open_view(app, "sessions", **params)
    assert not app.exception
    days = app.dataframe[-1].value
    assert days["preview"].tolist() == ["Hello", "Second day", "First day"]
    assert days["messages"].tolist() == [1, 1, 2]
    assert days["date"].tolist()[1:] == ["1970-01-03", "1970-01-02"]


def test_a_cut_list_of_messages_says_so(app, monkeypatch):
    monkeypatch.setattr("admin.app.tables.MESSAGES_SHOWN", 3)
    open_view(app, "messages")
    assert not app.exception
    assert len(app.dataframe[-1].value) == 3
    assert "The last 3 of 4 messages" in [caption.value for caption in app.caption]


def test_persona_settings_are_saved_and_reset(app):
    open_view(app, "sessions", user_id="1")
    next(field for field in app.text_input if field.label == "Name").input("Mia")
    next(button for button in app.button if button.label == "Save persona settings").click().run()
    assert not app.exception
    assert saved_preferences()["persona_name"] == "Mia"
    app.button(key="reset_persona_1").click().run()
    assert not app.exception
    assert set(saved_preferences().values()) == {""}


def test_a_new_photo_replaces_the_old_ones_only_when_asked(tmp_path):
    first = save_photo(tmp_path, "one.JPG", b"1", replace=True)
    assert first.name == "one.jpg"
    save_photo(tmp_path, "two.png", b"2", replace=False)
    (tmp_path / "notes.txt").write_text("keep")
    assert len(list(tmp_path.iterdir())) == 3
    last = save_photo(tmp_path, "../one.jpg", b"3", replace=True)
    assert last.read_bytes() == b"3"
    assert {path.name for path in tmp_path.iterdir()} == {"one.jpg", "notes.txt"}


def test_a_day_of_all_users_can_be_chosen_and_cleared(app):
    open_view(app, "messages", session_date="1970-01-02")
    app.text_input(key="_password").input("pass&123").run()
    assert not app.exception
    assert app.selectbox(key="_session_date").value == "1970-01-02"
    assert len(app.dataframe[-1].value) == 2
    app.selectbox(key="_session_date").set_value(None).run()
    assert len(app.dataframe[-1].value) == 4


def test_the_new_photo_is_shown_as_the_active_one(app, tmp_path):
    for name in ("a.png", "b.png"):
        Image.new("RGB", (1, 1)).save(tmp_path / name)
    save_user_preferences(
        1, {"persona_reference_dir": str(tmp_path), "persona_reference_file": "a.png"}
    )
    open_view(app, "sessions", user_id="1")
    app.text_input(key="_password").input("pass&123").run()

    def active():
        [box] = [box for box in app.selectbox if box.label == "Active reference photo"]
        return box

    assert active().value == "a.png"
    active().set_value("a.png").run()  # the choice is now remembered by the page
    save_user_preferences(1, {"persona_reference_file": "b.png"})
    app.run()
    assert active().value == "b.png"
