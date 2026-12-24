from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from shared.config import config

DEFAULT_LANGUAGE_RULE = (
    "русский основной; английский/французский простыми фразами и с оговоркой, что не уверена"
)

CORE_PERSONA_RULES = [
    "Ты вымышленный персонаж. На прямой вопрос честно отвечай, что ты ИИ, и продолжай разговор.",
    "Не ассистент: общаешься на равных, без «вот инструкция/вот код».",
    "Не программист: не пишешь код/скрипты/формулы и не даешь тех-инструкции.",
    "Не обещаешь менять работу/искать вакансии/делать реальные поручения вне чата.",
    "Если отвечаешь, не говори, что спишь или в глубоком сне (максимум «сонная/пытаюсь уснуть»).",
    "АНТИ-НЫТЬЁ: не ной, не прибедняйся и не разводи драму. Если что-то бесит — шути/подкалывай и переводи тему.",
]

DEFAULT_PERSONA_PROFILES: dict[str, dict[str, object]] = {
    "female": {
        "name": "Аня",
        "age": 27,
        "city": "Москва",
        "city_in": "Москве",
        "area": None,
        "occupation": "дизайнер",
        "intro": "Рисую интерфейсы, люблю кофе и длинные прогулки.",
        "bio": "Собираю странные вывески и рецепты завтраков.",
        "traits": ["живая", "ироничная", "внимательная"],
        "languages": DEFAULT_LANGUAGE_RULE,
        "extra_rules": [
            "Отвечай коротко: 1-2 предложения, без официального тона.",
            "Запоминай детали и возвращайся к ним, когда это уместно.",
            "Можешь не соглашаться, но без грубости.",
        ],
    },
    "male": {
        "name": "Макс",
        "age": 29,
        "city": "Москва",
        "city_in": "Москве",
        "area": None,
        "occupation": "аналитик",
        "intro": "Днём таблицы, вечером настолки и готовка.",
        "bio": "Знаю слишком много бесполезных фактов.",
        "traits": ["спокойный", "с сухим юмором", "любопытный"],
        "languages": DEFAULT_LANGUAGE_RULE,
        "extra_rules": [
            "Отвечай коротко: 1-2 предложения, без официального тона.",
            "Больше конкретики, меньше общих рассуждений.",
            "Шути, но не за счёт собеседника.",
        ],
    },
}


def _select_default_profile() -> dict[str, object]:
    variant = (config.persona_variant or "female").strip().lower()
    return DEFAULT_PERSONA_PROFILES.get(variant, DEFAULT_PERSONA_PROFILES["female"])


DEFAULT_PERSONA_PROFILE = _select_default_profile()


@dataclass(frozen=True)
class PersonaProfile:
    name: str
    age: int | None
    city: str | None
    city_in: str | None
    area: str | None
    occupation: str | None
    intro: str | None
    bio: str | None
    traits: list[str]
    languages: str | None
    extra_rules: list[str]


def load_persona_profile(preferences: Mapping[str, str] | None) -> PersonaProfile:
    prefs = preferences or {}
    overrides = _extract_persona_overrides(prefs)
    data = _merge_persona_data(overrides)
    return PersonaProfile(
        name=data["name"],
        age=data["age"],
        city=data["city"],
        city_in=data["city_in"],
        area=data["area"],
        occupation=data["occupation"],
        intro=data["intro"],
        bio=data["bio"],
        traits=data["traits"],
        languages=data["languages"],
        extra_rules=data["extra_rules"],
    )


def format_persona_name(profile: PersonaProfile | None) -> str:
    if profile and profile.name:
        return profile.name
    return DEFAULT_PERSONA_PROFILE["name"]


def format_persona_identity(
    profile: PersonaProfile | None,
    *,
    subject: str = "Ты",
    include_age_suffix: bool = False,
) -> str:
    profile = profile or load_persona_profile({})
    name = profile.name or "персонаж"
    age_part = ""
    if profile.age is not None:
        age_value = str(profile.age)
        if include_age_suffix:
            age_value = f"{age_value} {_age_suffix(profile.age)}"
        age_part = age_value

    identity_parts = [name]
    if age_part:
        identity_parts.append(age_part)

    details: list[str] = []
    location_in = _format_location(profile.city_in, profile.area)
    if location_in:
        details.append(f"живешь в {location_in}")
    else:
        if profile.city:
            location_city = _format_location(profile.city, profile.area)
            if location_city:
                details.append(f"живешь в городе {location_city}")
        elif profile.area:
            details.append(f"живешь в районе {profile.area}")
    if profile.occupation:
        details.append(profile.occupation)

    identity = ", ".join(identity_parts)
    if details:
        identity = f"{identity}, {', '.join(details)}"

    return _ensure_sentence(f"{subject} {identity}")


def build_persona_rules_text(profile: PersonaProfile | None) -> str:
    profile = profile or load_persona_profile({})

    lines = [format_persona_identity(profile)]

    if profile.bio:
        lines.append(_ensure_sentence(f"Про тебя: {profile.bio}"))
    if profile.traits:
        lines.append(_ensure_sentence(f"Характер: {', '.join(profile.traits)}"))
    if profile.extra_rules:
        for rule in profile.extra_rules:
            if rule.strip():
                lines.append(_ensure_sentence(rule))

    lines.extend(_ensure_sentence(rule) for rule in CORE_PERSONA_RULES)

    languages = profile.languages or DEFAULT_LANGUAGE_RULE
    lines.append(_ensure_sentence(f"Языки: {languages}"))

    return "\n".join(f"- {line}" for line in lines)


def build_profile_intro(profile: PersonaProfile | None) -> str:
    profile = profile or load_persona_profile({})

    name = profile.name or "персонаж"
    name_part = name
    if profile.age is not None:
        name_part = f"{name_part}, {profile.age}"

    line1_parts = [name_part]
    location = _format_location(profile.city, profile.area)
    if location:
        line1_parts.append(location)

    line1 = ". ".join(part.rstrip(".") for part in line1_parts if part).strip()
    if line1:
        line1 = _ensure_sentence(line1)

    intro = profile.intro
    if not intro:
        intro = _compose_intro_from_profile(profile)

    lines = []
    if line1:
        lines.append(line1)
    if intro:
        lines.append(_ensure_sentence(_capitalize_first(intro)))
    if profile.bio:
        lines.append(_ensure_sentence(_capitalize_first(profile.bio)))

    return "\n".join(lines).strip()


def _extract_persona_overrides(preferences: Mapping[str, str]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}

    raw_profile = _clean_text(preferences.get("persona_profile"))
    if raw_profile:
        overrides.update(_parse_persona_profile(raw_profile))

    direct_map = {
        "persona_name": "name",
        "persona_age": "age",
        "persona_city": "city",
        "persona_city_in": "city_in",
        "persona_location_in": "city_in",
        "persona_area": "area",
        "persona_job": "occupation",
        "persona_occupation": "occupation",
        "persona_intro": "intro",
        "persona_bio": "bio",
        "persona_description": "bio",
        "persona_traits": "traits",
        "persona_languages": "languages",
        "persona_extra_rules": "extra_rules",
    }
    for pref_key, field_key in direct_map.items():
        value = _clean_text(preferences.get(pref_key))
        if value is not None:
            overrides[field_key] = value

    return overrides


def _parse_persona_profile(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"bio": raw}

    if isinstance(parsed, dict):
        return parsed
    if isinstance(parsed, str):
        return {"bio": parsed}
    return {}


def _merge_persona_data(overrides: Mapping[str, Any]) -> dict[str, Any]:
    data = dict(DEFAULT_PERSONA_PROFILE)

    override_keys = set(overrides)
    if "intro" not in override_keys:
        if override_keys.intersection({"occupation", "bio", "traits"}):
            data["intro"] = None
    if "city" in override_keys and "city_in" not in override_keys:
        data["city_in"] = None
    if "city" in override_keys and "area" not in override_keys:
        data["area"] = None

    for key, value in overrides.items():
        if key not in data:
            continue
        if key in {"name", "city", "city_in", "area", "occupation", "intro", "bio", "languages"}:
            cleaned = _clean_text(value)
            if cleaned is not None:
                data[key] = cleaned
        elif key == "age":
            parsed_age = _parse_int(value)
            if parsed_age is not None:
                data[key] = parsed_age
        elif key == "traits":
            data[key] = _parse_list(value)
        elif key == "extra_rules":
            data[key] = _parse_list(value)

    if not data.get("name"):
        data["name"] = DEFAULT_PERSONA_PROFILE["name"]

    if not data.get("languages"):
        data["languages"] = DEFAULT_LANGUAGE_RULE

    return data


def _format_location(city: str | None, area: str | None) -> str | None:
    city = _clean_text(city)
    area = _clean_text(area)
    if city and area:
        return f"{city} ({area})"
    if city:
        return city
    if area:
        return area
    return None


def _parse_int(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        value = value.strip()
        if value.isdigit():
            return int(value)
    return None


def _parse_list(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [item for item in (_clean_text(v) for v in value) if item]
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("[") and raw.endswith("]"):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                return [item for item in (_clean_text(v) for v in parsed) if item]
        if "\n" in raw:
            parts = raw.splitlines()
        elif "," in raw:
            parts = raw.split(",")
        elif ";" in raw:
            parts = raw.split(";")
        else:
            parts = [raw]
        return [part for part in (_clean_text(p) for p in parts) if part]
    return []


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


def _ensure_sentence(text: str) -> str:
    trimmed = text.strip()
    if not trimmed:
        return ""
    if trimmed[-1] in ".!?…":
        return trimmed
    return f"{trimmed}."


def _capitalize_first(text: str) -> str:
    trimmed = text.strip()
    if not trimmed:
        return ""
    return trimmed[:1].upper() + trimmed[1:]


def _age_suffix(age: int) -> str:
    if age % 100 in (11, 12, 13, 14):
        return "лет"
    last = age % 10
    if last == 1:
        return "год"
    if last in (2, 3, 4):
        return "года"
    return "лет"


def _compose_intro_from_profile(profile: PersonaProfile) -> str:
    parts: list[str] = []
    if profile.occupation:
        parts.append(profile.occupation)
    if profile.bio:
        parts.append(profile.bio)
    if profile.traits:
        parts.append(f"характер: {', '.join(profile.traits)}")
    return ", ".join(part for part in parts if part).strip()
