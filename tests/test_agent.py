"""The model may look something up before its reply. Only Gemini is replaced here."""

import json
from types import SimpleNamespace

import pytest
from google.genai import types
from google.genai.errors import ServerError
from pydantic import ValidationError

from bot.llm import lookups, response
from bot.llm.lookups import Step
from bot.llm.preprocessors_genai import HISTORY_LIMIT, build_history
from bot.llm.response import MAX_LOOKUP_STEPS, generate_response
from bot.llm.response_model import Response
from shared.models import Message, MessageRole

ANSWER = {"actions": [{"type": "answer_text", "text": "Барсик"}]}


def lookup(**fields):
    return {"step": {"lookups": [fields]}}


@pytest.fixture
def gemini(monkeypatch):
    """Returns the given answers one by one and keeps what was sent."""

    def start(*answers):
        requests, replies = [], iter(answers)

        async def generate_content(*, model, contents, config):
            requests.append(SimpleNamespace(contents=list(contents), config=config))
            part = types.Part(text=json.dumps(next(replies)), thought_signature=b"reasoning")
            content = types.Content(role="model", parts=[part])
            return types.GenerateContentResponse(candidates=[types.Candidate(content=content)])

        models = SimpleNamespace(generate_content=generate_content)
        monkeypatch.setattr(
            response, "genai_client", SimpleNamespace(aio=SimpleNamespace(models=models))
        )
        return requests

    return start


@pytest.fixture
async def user(chat):
    old = [(MessageRole.user, "Мой кот Барсик"), (MessageRole.assistant, "кот? мило")]
    recent = [(MessageRole.user, "кот спит")] * HISTORY_LIMIT
    for number, (role, text) in enumerate(old + recent, start=1):
        chat.session.add(
            Message(user_id=chat.user.id, role=role, text=text, message_telegram_id=number)
        )
    chat.user.timezone = "Europe/Prague"
    await chat.session.flush()
    await chat.session.refresh(chat.user, attribute_names=["messages"])
    return chat.user


async def test_older_messages_are_found_and_returned_with_the_models_turn(chat, user, gemini):
    requests = gemini(lookup(type="message_search", query="КОТ", role="user"), {"step": ANSWER})
    history = await build_history(user, None)

    reply = await generate_response(history, user, chat.session)

    assert len(history) == HISTORY_LIMIT
    assert reply.actions[0].text == "Барсик"
    turn, results = requests[1].contents[-2:]
    assert turn.parts[0].thought_signature == b"reasoning"
    [found] = json.loads(results.parts[0].text)["lookup_results"]
    assert [message["text"] for message in found["result"]] == ["Мой кот Барсик"]


async def test_rules_and_user_context_are_known_before_the_first_step(chat, user, gemini):
    requests = gemini({"step": ANSWER})
    await generate_response([], user, chat.session, additional_system_prompt="EXTRA")
    prompt = requests[0].config.system_instruction
    assert "Europe/Prague" in prompt
    assert "Если пользователь пишет коротко — отвечай коротко." in prompt
    assert prompt.endswith("EXTRA")


async def test_after_several_lookups_the_model_can_only_reply(chat, user, gemini):
    searches = [lookup(type="message_search", query="кот")] * MAX_LOOKUP_STEPS
    requests = gemini(*searches, ANSWER)
    await generate_response([], user, chat.session)
    schemas = [request.config.response_schema for request in requests]
    assert schemas == [Step] * MAX_LOOKUP_STEPS + [Response]


@pytest.mark.parametrize(
    "error", [ServerError(503, {"error": {"message": "secret detail"}}), TimeoutError("secret")]
)
async def test_a_failed_search_is_reported_without_details(chat, user, gemini, monkeypatch, error):
    async def unavailable(query):
        raise error

    monkeypatch.setattr(lookups, "search_web", unavailable)
    requests = gemini(lookup(type="google_search", query="погода"), {"step": ANSWER})
    await generate_response([], user, chat.session)
    sent = requests[1].contents[-1].parts[0].text
    assert "not available now" in sent
    assert "secret" not in sent


async def test_unknown_lookup_is_rejected(chat, user, gemini):
    gemini(lookup(type="run_shell", query="ls"))
    with pytest.raises(ValidationError):
        await generate_response([], user, chat.session)


async def test_a_reply_may_schedule_a_message(chat, user, gemini):
    task = {"type": "schedule_task", "scheduled_at": "2030-01-01T09:00:00+01:00", "prompt": "врач"}
    gemini({"step": {"actions": [task]}})
    reply = await generate_response([], user, chat.session)
    assert reply.actions[0].scheduled_at.hour == 9
