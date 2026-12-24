from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from shared.config import config
from shared.models import Base, Message, MessageRole, User

APP = Path(__file__).parent.parent / "admin/app/streamlit_app.py"


@pytest.fixture
def app(tmp_path, monkeypatch):
    path = (tmp_path / "admin.db").as_posix()
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        user = User(telegram_id=1, telegram_username=None, first_name="Ann", last_name=None)
        session.add(user)
        session.flush()
        session.add(Message(role=MessageRole.user, text="Hello", user_id=user.id))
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
