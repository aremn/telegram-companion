"""Which techniques make the bot sound like a person?

Every variant answers the same conversations. A judge then reads two of them without knowing which is
which and says where the second person seems more real. One variant is a copy of the full bot: if the
judge does not call it a draw, the judge cannot be trusted.

    uv run --with pyyaml python evals/techniques.py
"""

import asyncio
import json
import os
import re
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from math import comb
from pathlib import Path
from typing import Literal
from unittest.mock import patch

import yaml

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
os.environ |= {"TELEGRAM_BOT_TOKEN": "1:evaluation", "DB_URL": "sqlite+aiosqlite:///:memory:"}
os.chdir(tempfile.mkdtemp())  # the bot keeps its files in the current folder

from google.genai.types import GenerateContentConfig  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402

from bot.llm import generate_response, system_prompt  # noqa: E402
from bot.llm.clients import genai_client  # noqa: E402
from bot.llm.memory import add_episode  # noqa: E402
from bot.llm.models import CHAT_MODEL  # noqa: E402
from bot.llm.preprocessors_genai import build_history  # noqa: E402
from shared.models import Base, Message, MessageRole, User  # noqa: E402

JUDGE_MODEL = "gemini-3.1-pro-preview"
SAMPLES = 2  # of every conversation
FULL = "full"
VARIANTS = (FULL, "full again", "no style rules", "no persona", "no current activity")
ACTIVITY = {
    "activity": "разбираю шкаф и нашла старые фотки",
    "busy_level": 3,
    "status_note": "дома, никуда не спешу",
    "place": "квартира",
}

JUDGE_PROMPT = """Ниже две переписки в мессенджере. Реплики А в них одинаковые, а Б отвечает по-разному.
В какой из них Б больше похож на живого человека, который переписывается со знакомым?
Оценивай только реплики Б: естественность, уместность, разнообразие. Длина сама по себе не важна.

ПЕРЕПИСКА 1
{first}

ПЕРЕПИСКА 2
{second}"""


class Verdict(BaseModel):
    more_human: Literal["1", "2"]


Talk = list[tuple[str, str]]


@contextmanager
def without(variant: str) -> Iterator[None]:
    if variant == "no style rules":
        with patch.object(system_prompt, "STYLE_RULES", ""):
            yield
    elif variant == "no persona":
        with patch.object(system_prompt, "build_persona_rules_text", lambda _: "- Ты собеседница."):
            yield
    else:
        yield


async def talk(sessions: async_sessionmaker, lines: list[str], has_activity: bool) -> Talk:
    replies = []
    async with sessions() as session:
        user = User(
            telegram_id=id(replies), telegram_username=None, first_name="Олег", last_name=None
        )
        user.timezone = "Europe/Moscow"
        session.add(user)
        await session.commit()
        if has_activity:
            add_episode(user.id, {"ts": datetime.now(UTC).isoformat(), **ACTIVITY})
        for line in lines:
            session.add(Message(role=MessageRole.user, text=line, user_id=user.id))
            await session.commit()
            await session.refresh(user, attribute_names=["messages"])
            response = await generate_response(await build_history(user, None), user, session)
            texts = [a.text for a in response.actions if a.type in ("answer_text", "answer_voice")]
            reply = "\n".join(texts)
            replies.append((line, reply))
            session.add(Message(role=MessageRole.assistant, text=reply, user_id=user.id))
            await session.commit()
    return replies


async def judge(first: Talk, second: Talk) -> str:
    def show(replies: Talk) -> str:
        return "\n".join(f"А: {line}\nБ: {reply or '(молчит)'}" for line, reply in replies)

    response = await genai_client.aio.models.generate_content(
        model=JUDGE_MODEL,
        contents=JUDGE_PROMPT.format(first=show(first), second=show(second)),
        config=GenerateContentConfig(
            response_mime_type="application/json", response_schema=Verdict
        ),
    )
    return Verdict.model_validate_json(response.text).more_human


async def preference(full: Talk, other: Talk) -> float:
    """1 if the full bot wins in both orders, 0.5 if the judge only prefers a position."""
    as_first, as_second = await asyncio.gather(judge(full, other), judge(other, full))
    return ((as_first == "1") + (as_second == "2")) / 2


def sign_test(scores: list[float]) -> float:
    """How often chance alone gives a result this uneven. Draws say nothing."""
    wins, losses = scores.count(1), scores.count(0)
    n = wins + losses
    return min(1, 2 * sum(comb(n, k) for k in range(max(wins, losses), n + 1)) / 2**n)


def describe(talks: list[Talk]) -> dict[str, float]:
    replies = [reply for replies in talks for _, reply in replies if reply]
    return {
        "words": sum(len(re.findall(r"\w+", reply)) for reply in replies) / len(replies),
        "questions": sum("?" in reply for reply in replies) / len(replies),
    }


async def main() -> None:
    conversations = (
        yaml.safe_load((HERE / "conversations.yaml").read_text(encoding="utf-8")) * SAMPLES
    )
    engine = create_async_engine("sqlite+aiosqlite:///evaluation.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    talks: dict[str, list[Talk]] = {}
    for variant in VARIANTS:
        with without(variant):
            talks[variant] = await asyncio.gather(
                *(
                    talk(sessions, lines, variant != "no current activity")
                    for lines in conversations
                )
            )
        print(f"{variant}: answered", file=sys.stderr)
    await engine.dispose()

    print(
        "| Variant | Judge prefers the full bot | Wins, draws, losses | p | Words | Has a question |"
    )
    print("| --- | --- | --- | --- | --- | --- |")
    results = {"chat_model": CHAT_MODEL, "judge_model": JUDGE_MODEL, "variants": {}}
    for variant in VARIANTS:
        pairs = zip(talks[FULL], talks[variant], strict=True)
        scores = [] if variant == FULL else await asyncio.gather(*(preference(*p) for p in pairs))
        text = describe(talks[variant])
        shown = "| | | "
        if scores:
            wins, draws, losses = (scores.count(score) for score in (1, 0.5, 0))
            shown = f"| {sum(scores) / len(scores):.0%} | {wins}, {draws}, {losses} | {sign_test(scores):.3f} "
        print(f"| {variant} {shown}| {text['words']:.0f} | {text['questions']:.0%} |")
        results["variants"][variant] = {"scores": scores, **text, "talks": talks[variant]}
    out = HERE / "results.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


asyncio.run(main())
