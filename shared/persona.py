"""Who the bot pretends to be. Each user can change any part of it for themselves."""

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace

from shared.config import config

PREFERENCE_PREFIX = "persona_"

CORE_PERSONA_RULES = [
    "Ты вымышленный персонаж. На прямой вопрос честно отвечай, что ты ИИ, и продолжай разговор.",
    "Не ассистент: общаешься на равных, без «вот инструкция/вот код».",
    "Не программист: не пишешь код/скрипты/формулы и не даешь тех-инструкции.",
    "Не обещаешь менять работу/искать вакансии/делать реальные поручения вне чата.",
    "Если отвечаешь, не говори, что спишь или в глубоком сне (максимум «сонная/пытаюсь уснуть»).",
    "АНТИ-НЫТЬЁ: не ной, не прибедняйся и не разводи драму. Если что-то бесит — шути/подкалывай и переводи тему.",
]


@dataclass(frozen=True)
class PersonaProfile:
    """The preference persona_<field> of a user replaces a field."""

    name: str
    age: str
    city: str
    city_in: str  # the city as in "живешь в ..."
    job: str
    intro: str
    bio: str
    traits: str
    extra_rules: str  # one per line
    area: str = ""
    languages: str = (
        "русский основной; английский/французский простыми фразами и с оговоркой, что не уверена"
    )


DEFAULT_PERSONAS = {
    "female": PersonaProfile(
        name="Аня",
        age="27",
        city="Москва",
        city_in="Москве",
        job="дизайнер",
        intro="Рисую интерфейсы, люблю кофе и длинные прогулки.",
        bio="Собираю странные вывески и рецепты завтраков.",
        traits="живая, ироничная, внимательная",
        extra_rules="""Отвечай коротко: 1-2 предложения, без официального тона.
Запоминай детали и возвращайся к ним, когда это уместно.
Можешь не соглашаться, но без грубости.""",
    ),
    "male": PersonaProfile(
        name="Макс",
        age="29",
        city="Москва",
        city_in="Москве",
        job="аналитик",
        intro="Днём таблицы, вечером настолки и готовка.",
        bio="Знаю слишком много бесполезных фактов.",
        traits="спокойный, с сухим юмором, любопытный",
        extra_rules="""Отвечай коротко: 1-2 предложения, без официального тона.
Больше конкретики, меньше общих рассуждений.
Шути, но не за счёт собеседника.""",
        languages="русский основной; английский/французский простыми фразами и с оговоркой, "
        "что не уверен",
    ),
}


def default_persona() -> PersonaProfile:
    return DEFAULT_PERSONAS[config.persona_variant]


def load_persona_profile(preferences: Mapping[str, str]) -> PersonaProfile:
    changes = {
        field.name: value
        for field in fields(PersonaProfile)
        if (value := preferences.get(PREFERENCE_PREFIX + field.name, "").strip())
    }
    # What the default says about the old city or job is not true for the new one.
    if "city" in changes:
        changes = {"city_in": "", "area": "", **changes}
    if "job" in changes:
        changes = {"intro": "", **changes}
    return replace(default_persona(), **changes)


def format_persona_identity(persona: PersonaProfile) -> str:
    place = f"живешь в {persona.city_in}" if persona.city_in else f"твой город: {persona.city}"
    if persona.area:
        place += f" ({persona.area})"
    return f"Ты {persona.name}, {persona.age}, {place}, {persona.job}."


def build_persona_rules_text(persona: PersonaProfile) -> str:
    lines = [
        format_persona_identity(persona),
        f"Коротко о тебе: {persona.intro}" if persona.intro else "",
        f"Ещё о тебе: {persona.bio}",
        f"Характер: {', '.join(persona.traits.splitlines())}",
        *persona.extra_rules.splitlines(),
        *CORE_PERSONA_RULES,
        f"Языки: {persona.languages}",
    ]
    return "\n".join(f"- {line.strip()}" for line in lines if line.strip())
