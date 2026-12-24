"""Two bots with two databases. Only the model and Telegram are replaced."""

import pytest
from conftest import FakeBot, FakeStorage
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.bot.self_chat import service, worker
from bot.llm.response_model import Response
from shared.config import config
from shared.instance_paths import instance_bot_id
from shared.models import Base, Message, MessageRole, User

PARTNER, CHAT = 222, -100


@pytest.fixture
async def talk(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    urls = [f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}" for name in ("mine", "other")]
    engines = [create_async_engine(url) for url in urls]
    for engine in engines:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(config, "self_chat_mode", True)
    monkeypatch.setattr(config, "self_chat_partner_bot_id", PARTNER)
    monkeypatch.setattr(config, "other_bot_db_url", urls[1])
    monkeypatch.setattr(config, "persona_variant", "male")

    async with async_sessionmaker(engines[0], expire_on_commit=False)() as mine:
        async with async_sessionmaker(engines[1], expire_on_commit=False)() as other:
            talk = Talk(monkeypatch, mine, other)
            monkeypatch.setattr(worker, "update_relationship", talk.judge)
            yield talk
    for engine in engines:
        await engine.dispose()
    await service._sessions(urls[1]).kw["bind"].dispose()
    service._sessions.cache_clear()


class Talk:
    def __init__(self, monkeypatch, mine, other):
        self.monkeypatch, self.mine, self.other = monkeypatch, mine, other
        self.bot, self.prompts, self.judged = FakeBot(), [], []

    async def judge(self, bot, chat_id, user, said, response, session):
        self.judged.append(said.text)

    async def turn(self, reply, *actions):
        async def generate(messages, user, session, additional_system_prompt):
            self.prompts.append(additional_system_prompt)
            return Response(actions=[*actions, {"type": "answer_text", "text": reply}])

        self.monkeypatch.setattr(worker, "generate_response", generate)
        partner = await service.started_partner(self.mine)
        await worker.take_turn(partner, self.bot, self.mine, FakeStorage())

    async def partner_says(self, text):
        partner = await service.started_partner(self.mine)
        self.mine.add(Message(role=MessageRole.user, text=text, user_id=partner.id))
        await self.mine.commit()

    async def heard(self):
        await self.other.rollback()
        rows = select(Message.text).join(User).where(User.telegram_id == instance_bot_id())
        return list(await self.other.scalars(rows.order_by(Message.id)))


async def test_a_failed_action_does_not_hide_what_the_partner_said(talk):
    await service.start(talk.mine, CHAT, fresh=True)
    await talk.partner_says("привет")
    await talk.turn("hi", {"type": "update_location", "location": "Moscow", "timezone": "Moscow"})
    assert talk.judged == ["привет"]


async def test_the_bots_take_turns_until_a_farewell(talk):
    assert await service.start(talk.mine, CHAT)
    assert not await service.start(talk.mine, CHAT)

    await talk.turn("Это кот или менеджер?")
    await talk.turn("must wait for the answer")
    assert await talk.heard() == ["Это кот или менеджер?"]

    await talk.partner_says("Он меня уволил")
    await talk.turn("Ладно, спокойной ночи!")
    assert len(talk.bot.sent) == 2
    assert await service.started_partner(talk.mine) is None
    me = await talk.other.scalar(select(User).where(User.telegram_id == instance_bot_id()))
    assert not await service.is_started(talk.other, me.id)


async def test_the_female_bot_waits_for_the_first_message(talk, monkeypatch):
    monkeypatch.setattr(config, "persona_variant", "female")
    await service.start(talk.mine, CHAT)
    await talk.turn("must not be sent")
    assert talk.bot.sent == []


async def test_a_reset_forgets_the_conversation_in_both_databases(talk):
    await service.start(talk.mine, CHAT)
    await talk.turn("Привет, багет")
    await service.start(talk.mine, CHAT, fresh=True)
    assert await talk.heard() == []
    assert (await talk.mine.scalars(select(Message))).all() == []


async def test_a_reply_written_before_a_reset_is_not_sent(talk, monkeypatch):
    await service.start(talk.mine, CHAT)
    await talk.partner_says("old question")

    async def generate(**_):
        await service.start(talk.mine, CHAT, fresh=True)
        return Response(actions=[{"type": "answer_text", "text": "old answer"}])

    monkeypatch.setattr(worker, "generate_response", generate)
    partner = await service.started_partner(talk.mine)
    await worker.take_turn(partner, talk.bot, talk.mine, FakeStorage())
    assert talk.bot.sent == []
    assert await talk.heard() == []


async def test_nothing_starts_without_the_other_database(talk, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "other_bot_db_url", f"sqlite+aiosqlite:///{tmp_path}/no/such")
    with pytest.raises(OperationalError):
        await service.start(talk.mine, CHAT)
    assert await service.started_partner(talk.mine) is None


async def test_each_hint_is_given_once(talk):
    assert worker.next_nudge({}, 9) is None
    assert worker.next_nudge({}, 10) == 10
    assert worker.next_nudge({"self_chat_nudge10": "true"}, 11) is None
    assert worker.next_nudge({"self_chat_nudge10": "true"}, 20) == 20
