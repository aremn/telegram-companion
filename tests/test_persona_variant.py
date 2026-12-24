"""The male persona must be male everywhere, not only in its description."""

import base64
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bot.bot.handlers import message as handlers
from bot.llm import video, voice
from shared.config import config
from shared.models import UserMute
from shared.user_state import set_user_preference


@pytest.fixture(autouse=True)
def male(monkeypatch):
    monkeypatch.setattr(config, "persona_variant", "male")


async def test_the_greeting_introduces_the_persona_of_the_user(chat, monkeypatch):
    monkeypatch.setattr(handlers, "get_reference_photo_paths", lambda: [])
    said = []

    async def answer(text):
        said.append(text)

    message = SimpleNamespace(from_user=SimpleNamespace(id=chat.user.telegram_id), answer=answer)
    await handlers.start_command(message, chat.session, SimpleNamespace(args=None))
    await set_user_preference(chat.session, chat.user.id, "persona_name", "Олег")
    await handlers.start_command(message, chat.session, SimpleNamespace(args=None))
    assert [text.split(",")[0] for text in said] == ["Макс", "Олег"]


async def test_the_voice_is_male(monkeypatch):
    asked = []

    async def generate_content(*, model, contents, config):
        asked.append(config.speech_config.voice_config.prebuilt_voice_config.voice_name)
        part = SimpleNamespace(inline_data=SimpleNamespace(data=bytes(4800)))
        return SimpleNamespace(prompt_feedback=None, candidates=[], parts=[part])

    models = SimpleNamespace(generate_content=generate_content)
    monkeypatch.setattr(voice, "genai_client", SimpleNamespace(aio=SimpleNamespace(models=models)))
    await voice.generate_voice("привет", "calm")
    assert asked == ["charon"]


async def test_the_video_shows_a_man(monkeypatch):
    asked = []

    async def create(*, input, **_):
        asked.append(input[-1]["text"])
        return SimpleNamespace(output_video=SimpleNamespace(data=base64.b64encode(b"v")))

    interactions = SimpleNamespace(create=create)
    client = SimpleNamespace(aio=SimpleNamespace(interactions=interactions))
    monkeypatch.setattr(video, "genai_client", client)
    await video.generate_reference_video("waves", [], speech="привет")
    words = asked[0].lower().replace(",", " ").split()
    assert "man" in words
    assert not {"woman", "she", "her"} & set(words)


async def test_a_block_of_any_length_fits_into_the_database(chat):
    await chat.run({"type": "cooldown", "duration_minutes": 10**18})
    until = await chat.session.scalar(select(UserMute.muted_until_ts))
    assert datetime.now(UTC).timestamp() < until < 2**63
