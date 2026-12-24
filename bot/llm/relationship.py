import logging

from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field

from bot.llm.clients import genai_client

logger = logging.getLogger(__name__)


class RelationshipDelta(BaseModel):
    closeness_delta: int = Field(
        description="Change in closeness (-5 to +5). Positive for sharing personal things, jokes, warm messages. Negative for cold/distant responses."
    )
    trust_delta: int = Field(
        description="Change in trust (-5 to +5). Positive for keeping promises, being reliable. Negative for lies, broken promises, ignoring."
    )
    affection_delta: int = Field(
        description="Change in affection (-5 to +5). Positive for compliments, care, gratitude. Negative for insults, rudeness."
    )
    reasoning: str = Field(description="Brief explanation of why these changes (in Russian).")

    model_config = ConfigDict(frozen=True)


class QuestCompletionResult(BaseModel):
    quest_key: str = Field(description="The key of the quest being analyzed")
    is_completed: bool = Field(description="Whether the quest was completed in this exchange")
    confidence: float = Field(description="Confidence score 0.0 to 1.0")
    evidence: str = Field(description="Evidence from the conversation (in Russian)")

    model_config = ConfigDict(frozen=True)


class QuestAnalysisResult(BaseModel):
    completed_quests: list[QuestCompletionResult] = Field(
        default_factory=list, description="List of quests that were completed"
    )

    model_config = ConfigDict(frozen=True)


async def analyze_quest_completion(
    conversation_context: str,
    available_quests: list[dict],
) -> QuestAnalysisResult:
    if not available_quests:
        return QuestAnalysisResult(completed_quests=[])

    quests_description = "\n".join(
        [
            f"- {q['quest_key']}: {q['title']} | Триггер: {q['trigger_hints']}"
            for q in available_quests
        ]
    )

    prompt = f"""Проанализируй диалог и определи, какие квесты были выполнены.

ДОСТУПНЫЕ КВЕСТЫ:
{quests_description}

КОНТЕКСТ ДИАЛОГА (последние сообщения):
{conversation_context}

Для каждого квеста определи:
1. Был ли он выполнен в этом диалоге (основываясь на trigger_hints)
2. Уверенность (0.0-1.0) - насколько уверен что квест выполнен
3. Доказательство - конкретная цитата или описание из диалога

Верни ТОЛЬКО те квесты, которые ТОЧНО были выполнены (confidence >= 0.7).
Не добавляй квесты если нет явных доказательств.

Верни JSON:
{{
  "completed_quests": [
    {{
      "quest_key": "ключ_квеста",
      "is_completed": true,
      "confidence": 0.8,
      "evidence": "доказательство на русском"
    }}
  ]
}}

Если ни один квест не выполнен, верни пустой список completed_quests."""

    try:
        response = await genai_client.aio.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=QuestAnalysisResult,
                temperature=0.2,
            ),
        )

        if not response.text:
            return QuestAnalysisResult(completed_quests=[])

        result = QuestAnalysisResult.model_validate_json(response.text)

        result = QuestAnalysisResult(
            completed_quests=[
                q for q in result.completed_quests if q.is_completed and q.confidence >= 0.7
            ]
        )
        return result

    except Exception as e:
        logger.error(f"Failed to analyze quest completion: {e}")
        return QuestAnalysisResult(completed_quests=[])


async def analyze_relationship_change(
    last_user_message: str,
    assistant_response: str,
    current_closeness: int,
    current_trust: int,
    current_affection: int,
    persona_name: str | None = None,
) -> RelationshipDelta:
    name = persona_name or "Аня"
    prompt = f"""Ты анализируешь изменение отношений между девушкой по имени {name} и пользователем после обмена сообщениями.

Текущие показатели отношений:
- Близость (closeness): {current_closeness}/100
- Доверие (trust): {current_trust}/100  
- Симпатия (affection): {current_affection}/100

Последнее сообщение пользователя:
"{last_user_message}"

Ответ {name}:
"{assistant_response}"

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
-: грубость, оскорбления, неприятные темы

Верни JSON:
{{
  "closeness_delta": число от -5 до +5,
  "trust_delta": число от -5 до +5,
  "affection_delta": число от -5 до +5,
  "reasoning": "краткое объяснение на русском"
}}"""

    try:
        response = await genai_client.aio.models.generate_content(
            model="gemini-2.0-flash",
            contents=prompt,
            config=genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=RelationshipDelta,
                temperature=0.3,
            ),
        )

        if not response.text:
            return RelationshipDelta(
                closeness_delta=0,
                trust_delta=0,
                affection_delta=0,
                reasoning="не удалось проанализировать",
            )

        return RelationshipDelta.model_validate_json(response.text)

    except Exception as e:
        logger.error(f"Failed to analyze relationship change: {e}")
        return RelationshipDelta(
            closeness_delta=0, trust_delta=0, affection_delta=0, reasoning=f"ошибка анализа: {e}"
        )
