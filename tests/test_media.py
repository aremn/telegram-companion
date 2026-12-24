"""Files in the requests to Gemini."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from google.genai import types

from bot.llm import images
from bot.llm.images import generate_photo
from bot.llm.preprocessors_genai import build_messages
from bot.llm.reference_photos import get_reference_photo_paths, reference_photo_parts
from shared.models import MediaType, Message, MessageRole

NOW = datetime.now(UTC)


@pytest.fixture
def media(tmp_path):
    (tmp_path / "voice").write_bytes(b"sound")

    async def read(key):
        return (tmp_path / key).read_bytes()

    return SimpleNamespace(read=read)


def voice(key="voice", at=NOW):
    message = Message(user_id=1, role=MessageRole.user, text=None, message_telegram_id=1)
    message.media_type, message.media_file_key = MediaType.voice, key
    message.mime_type, message.created_at_ts = "audio/ogg", int(at.timestamp())
    return message


async def test_a_voice_message_is_sent_with_its_own_type(media):
    [content] = await build_messages([voice()], media)
    sound = content.parts[0].inline_data
    assert (sound.data, sound.mime_type) == (b"sound", "audio/ogg")


async def test_every_photo_of_an_album_keeps_its_id_and_caption(media):
    album = [voice(), voice()]
    for number, message in enumerate(album):
        message.media_group_id, message.message_telegram_id = "album", number
        message.text = f"caption {number}"
    contents = await build_messages(album, media)
    assert ["id=0" in contents[0].parts[1].text, "caption 1" in contents[1].parts[1].text] == [1, 1]
    assert all(content.parts[0].inline_data for content in contents)


async def test_old_and_missing_files_are_only_mentioned(media):
    old, missing = await build_messages([voice(at=NOW - timedelta(hours=2)), voice("no")], media)
    assert "stale file" in old.parts[0].text
    assert missing.parts[0].text == "<missing file>"


def test_reference_photos_are_read_from_the_folder(tmp_path):
    for name in ("b.png", "a.JPG", "notes.txt"):
        (tmp_path / name).write_bytes(name.encode())
    parts = reference_photo_parts(get_reference_photo_paths(str(tmp_path)))
    assert [(p.inline_data.data, p.inline_data.mime_type) for p in parts] == [
        (b"a.JPG", "image/jpeg"),
        (b"b.png", "image/png"),
    ]
    assert get_reference_photo_paths(str(tmp_path / "missing")) == []


async def test_a_photo_shows_the_same_person_and_drafts_are_skipped(monkeypatch):
    sent = []

    async def generate_content(*, model, contents, config):
        sent.extend(contents)
        draft = types.Part.from_bytes(data=b"draft", mime_type="image/png")
        draft.thought = True
        final = types.Part.from_bytes(data=b"final", mime_type="image/png")
        content = types.Content(role="model", parts=[draft, final])
        return types.GenerateContentResponse(candidates=[types.Candidate(content=content)])

    models = SimpleNamespace(generate_content=generate_content)
    monkeypatch.setattr(images, "genai_client", SimpleNamespace(aio=SimpleNamespace(models=models)))
    face = types.Part.from_bytes(data=b"face", mime_type="image/png")
    assert await generate_photo(1, "in a park", [face], [], "3:4") == b"final"
    assert sent[0].parts[0] == face
    assert "in a park" in sent[-1].parts[0].text
