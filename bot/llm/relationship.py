from google.genai import types as genai_types
from pydantic import BaseModel, Field

from bot.llm.clients import genai_client
from bot.llm.gemini import raise_if_blocked
from bot.llm.models import ANALYSIS_MODEL
from shared.models import PersonaState, Quest


class RelationshipDelta(BaseModel):
    reasoning: str = Field(description="Brief explanation of the changes, in Russian.")
    closeness_delta: int = Field(ge=-5, le=5)
    trust_delta: int = Field(ge=-5, le=5)
    affection_delta: int = Field(ge=-5, le=5)


class QuestCompletion(BaseModel):
    quest_key: str
    evidence: str = Field(description="Evidence from the conversation, in Russian.")


class QuestAnalysis(BaseModel):
    completed_quests: list[QuestCompletion]


async def analyze_quest_completion(dialogue: str, quests: list[Quest]) -> list[QuestCompletion]:
    quests_description = "\n".join(
        f"- {quest.quest_key}: {quest.title} | Триггер: {quest.trigger_hints}" for quest in quests
    )
    prompt = f"""Проанализируй диалог и определи, какие квесты были выполнены.

ДОСТУПНЫЕ КВЕСТЫ:
{quests_description}

КОНТЕКСТ ДИАЛОГА (последние сообщения):
{dialogue}

Верни ТОЛЬКО те квесты, которые ТОЧНО были выполнены в этом диалоге (основываясь на триггере).
Для каждого приведи доказательство: конкретную цитату или описание из диалога.
Не добавляй квесты если нет явных доказательств.

Если ни один квест не выполнен, верни пустой список completed_quests."""
    return (await _ask(prompt, QuestAnalysis)).completed_quests


async def analyze_relationship_change(
    message: str, reply: str, state: PersonaState, persona_name: str
) -> RelationshipDelta:
    prompt = f"""Ты анализируешь изменение отношений между персонажем по имени {persona_name} и пользователем после обмена сообщениями.

Текущие показатели отношений:
- Близость (closeness): {state.closeness}/100
- Доверие (trust): {state.trust}/100  
- Симпатия (affection): {state.affection}/100

Последнее сообщение пользователя:
"{message}"

Ответ {persona_name}:
"{reply}"

Оцени, как этот обмен сообщениями влияет на отношения.
Изменения должны быть маленькими (-5 до +5). Большинство сообщений = 0.
+1 ставь только если есть явный личный вклад, +2 редко. +3..+5 только при сильных, заметных событиях.
Короткие или формальные реплики обычно дают 0.
Когда меняется closeness:
+: личные разговоры, шутки, общие интересы, откровенность
-: формальность, холодность, игнорирование

Когда меняется trust:
+: честность, надёжность, выполнение обещаний, поддержка
-: ложь, непостоянство, игнорирование просьб

Когда меняется affection:
+: комплименты, забота, благодарность, тёплые сообщения
-: грубость, оскорбления, неприятные темы"""
    return await _ask(prompt, RelationshipDelta)


async def _ask[T: BaseModel](prompt: str, schema: type[T]) -> T:
    response = await genai_client.aio.models.generate_content(
        model=ANALYSIS_MODEL,
        contents=prompt,
        config=genai_types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=schema, temperature=0.2
        ),
    )
    raise_if_blocked(response)
    return schema.model_validate_json(response.text or "")
