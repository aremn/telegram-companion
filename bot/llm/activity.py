from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from shared.instance_paths import episodes_dir

_EPISODES_DIR = episodes_dir()


@dataclass(frozen=True)
class ActivityEntry:
    ts: datetime
    activity: str
    busy_level: int | None
    status_note: str | None
    mini_goal: str | None
    emotion_nuance: str | None
    place: str | None
    people: list[str]


def _iter_episode_files(directory: Path) -> Iterable[Path]:
    if not directory.exists():
        return []
    return sorted(path for path in directory.glob("*.json") if path.is_file())


def _parse_activity_entry(raw: dict) -> ActivityEntry | None:
    ts_raw = raw.get("ts")
    if not isinstance(ts_raw, str):
        return None

    try:
        ts = datetime.fromisoformat(ts_raw)
    except ValueError:
        return None

    activity = raw.get("activity")
    if not isinstance(activity, str) or not activity.strip():
        return None

    busy_level = raw.get("busy_level")
    if isinstance(busy_level, int):
        busy = busy_level
    elif isinstance(busy_level, str) and busy_level.isdigit():
        busy = int(busy_level)
    else:
        busy = None

    people_raw = raw.get("people")
    people = people_raw if isinstance(people_raw, list) else []

    return ActivityEntry(
        ts=ts,
        activity=activity.strip(),
        busy_level=busy,
        status_note=_clean_optional_text(raw.get("status_note")),
        mini_goal=_clean_optional_text(raw.get("mini_goal")),
        emotion_nuance=_clean_optional_text(raw.get("emotion_nuance")),
        place=_clean_optional_text(raw.get("place")),
        people=people,
    )


def _clean_optional_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed or None


def load_latest_activity(directory: Path | None = None) -> ActivityEntry | None:
    episodes_dir = directory or _EPISODES_DIR
    latest: ActivityEntry | None = None

    for path in _iter_episode_files(episodes_dir):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        if not isinstance(payload, list):
            continue

        for item in payload:
            if not isinstance(item, dict):
                continue
            entry = _parse_activity_entry(item)
            if not entry:
                continue
            if latest is None or entry.ts > latest.ts:
                latest = entry

    return latest


def build_activity_message(entry: ActivityEntry | None) -> str:
    if not entry:
        return ""

    parts: list[str] = [entry.activity.rstrip(".")]
    if entry.status_note:
        sentence = entry.status_note.split(".")[0].strip()
        if sentence:
            parts.append(sentence)

    message = ". ".join(parts).strip()
    if message and not message.endswith("."):
        message = f"{message}."
    return message


def format_activity_context(entry: ActivityEntry | None) -> str:
    if not entry:
        return "\u0422\u0435\u043a\u0443\u0449\u0435\u0435 \u0434\u0435\u043b\u043e: \u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u043e."

    busy_level = (
        entry.busy_level
        if entry.busy_level is not None
        else "\u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u043d\u043e"
    )
    context = entry.status_note or "\u043d\u0435\u0442 \u0434\u0430\u043d\u043d\u044b\u0445"
    return (
        f"\u0422\u0435\u043a\u0443\u0449\u0435\u0435 \u0434\u0435\u043b\u043e: {entry.activity}\n"
        f"\u041a\u043e\u043d\u0442\u0435\u043a\u0441\u0442: {context}\n"
        f"\u0417\u0430\u043d\u044f\u0442\u043e\u0441\u0442\u044c: {busy_level}/10"
    )


def _contains_any(text: str, tokens: Iterable[str]) -> bool:
    return any(token in text for token in tokens)


def _activity_overrides(entry: ActivityEntry | None) -> dict[str, object]:
    if not entry:
        return {
            "setting": "Cozy indoor setting with casual atmosphere",
            "background_elements": ["Soft ambient light", "Everyday room details"],
            "foreground_props": {"details": "Phone in hand"},
            "illumination_source": "Soft natural window light",
            "illumination_temp": "5500K",
            "illumination_transport": "Soft shadows / gentle falloff",
            "posture": "Arm-extended selfie / slight top-down angle",
            "expression": "Natural relaxed smile",
            "gaze": "Direct-to-lens / looking into phone camera",
            "shot_type": "Selfie / front-facing phone camera",
            "lens": "24mm front-facing phone camera",
            "depth_of_field": "Phone selfie depth / mild wide-angle distortion",
            "outfit": "Casual outfit / clean lines",
        }

    text = " ".join(
        part
        for part in (entry.activity, entry.status_note, entry.place, entry.emotion_nuance)
        if part
    ).lower()

    movie_tokens = (
        "\u043a\u0438\u043d\u043e",
        "\u0444\u0438\u043b\u044c\u043c",
        "\u0441\u0435\u0440\u0438\u0430\u043b",
        "\u043a\u0438\u043d\u043e\u043f\u043e\u0438\u0441\u043a",
        "movie",
        "film",
        "netflix",
    )
    blanket_tokens = (
        "\u043f\u043b\u0435\u0434",
        "\u043e\u0434\u0435\u044f\u043b\u043e",
    )
    lying_tokens = (
        "\u043b\u0435\u0436",
        "\u043a\u0440\u043e\u0432\u0430\u0442",
        "\u0434\u0438\u0432\u0430\u043d",
    )
    sitting_tokens = (
        "\u0441\u0438\u0436",
        "\u0441\u0438\u0434",
    )
    home_tokens = (
        "\u043a\u0432\u0430\u0440\u0442\u0438\u0440",
        "\u0434\u043e\u043c",
        "\u043a\u043e\u043c\u043d\u0430\u0442",
        "\u0434\u0438\u0432\u0430\u043d",
        "\u043a\u0440\u043e\u0432\u0430\u0442",
    )
    food_tokens = (
        "\u0435\u0434\u0430",
        "\u0434\u043e\u0441\u0442\u0430\u0432\u043a",
        "\u0443\u0436\u0438\u043d",
        "\u043e\u0431\u0435\u0434",
        "\u043f\u0435\u0440\u0435\u043a\u0443\u0441",
        "\u043a\u043e\u0444\u0435",
        "\u0447\u0430\u0439",
    )
    evening_tokens = (
        "\u0432\u0435\u0447\u0435\u0440",
        "\u043d\u043e\u0447",
    )

    is_movie = _contains_any(text, movie_tokens)
    is_blanket = _contains_any(text, blanket_tokens)
    is_lying = is_blanket or _contains_any(text, lying_tokens)
    is_sitting = _contains_any(text, sitting_tokens)
    is_home = is_blanket or _contains_any(text, home_tokens)
    is_food = _contains_any(text, food_tokens)
    is_evening = _contains_any(text, evening_tokens)

    if is_lying:
        posture = "Reclined under a blanket / arm-extended selfie / slight top-down angle"
    elif is_sitting:
        posture = "Seated comfortably / arm-extended selfie / slight top-down angle"
    else:
        posture = "Arm-extended selfie / slight top-down angle"

    if entry.busy_level is not None and entry.busy_level >= 7:
        expression = "Focused, neutral expression"
    elif entry.busy_level is not None and entry.busy_level <= 3:
        expression = "Soft relaxed smile / calm eyes"
    else:
        expression = "Natural relaxed expression"

    setting = "Cozy indoor setting with casual atmosphere"
    background_elements = ["Soft ambient light", "Everyday room details"]
    foreground_props = {"details": "Phone in hand"}

    if is_movie:
        setting = "Cozy living room at home / movie-night vibe"
        background_elements = [
            "Soft TV or laptop glow",
            "Dim ambient lighting",
            "Cozy room details",
        ]
        foreground_props = {"details": "Phone in hand, laptop on lap with a show playing"}
    elif is_food:
        setting = "Kitchen or living room / casual meal moment"
        background_elements = ["Warm indoor light", "Casual home details"]
        foreground_props = {"details": "Phone in hand / food app screen"}
    elif is_home:
        setting = "Cozy indoor setting at home"
        background_elements = ["Soft ambient light", "Everyday room details"]

    illumination_source = "Soft natural window light"
    illumination_temp = "5500K"
    illumination_transport = "Soft shadows / gentle falloff"
    if is_movie or is_evening:
        illumination_source = "Warm ambient lamp light with screen glow"
        illumination_temp = "3200K"
        illumination_transport = "Soft shadows / low-contrast ambience"

    shot_type = "Selfie / front-facing phone camera"
    lens = "24mm front-facing phone camera"
    depth_of_field = "Phone selfie depth / mild wide-angle distortion"

    outfit = "Cozy loungewear / soft knit layers" if is_home else "Casual outfit / clean lines"

    return {
        "setting": setting,
        "background_elements": background_elements,
        "foreground_props": foreground_props,
        "illumination_source": illumination_source,
        "illumination_temp": illumination_temp,
        "illumination_transport": illumination_transport,
        "posture": posture,
        "expression": expression,
        "gaze": "Direct-to-lens / looking into phone camera",
        "shot_type": shot_type,
        "lens": lens,
        "depth_of_field": depth_of_field,
        "outfit": outfit,
    }


def _is_blank_value(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set)):
        return len(value) == 0
    if isinstance(value, dict):
        return all(_is_blank_value(item) for item in value.values())
    return False


def apply_activity_to_prompt(
    prompt: dict[str, object], entry: ActivityEntry | None
) -> dict[str, object]:
    overrides = _activity_overrides(entry)

    subject_logic = prompt.get("subject_logic")
    if isinstance(subject_logic, dict):
        biometric = subject_logic.get("biometric_anchor")
        if isinstance(biometric, dict):
            facial = biometric.get("facial_configuration")
            if isinstance(facial, dict):
                facial.setdefault("gaze", "")
                facial.setdefault("expression", "")
                facial.setdefault("posture", "")
                if not facial["gaze"]:
                    facial["gaze"] = overrides["gaze"]
                if not facial["expression"]:
                    facial["expression"] = overrides["expression"]
                if not facial["posture"]:
                    facial["posture"] = overrides["posture"]

    wardrobe_logic = prompt.get("wardrobe_logic")
    if isinstance(wardrobe_logic, dict):
        garments = wardrobe_logic.get("garment_hierarchy")
        if isinstance(garments, dict):
            outerwear = garments.get("outerwear")
            if isinstance(outerwear, dict):
                outerwear.setdefault("type", "")
                if not outerwear["type"]:
                    outerwear["type"] = overrides["outfit"]

    environment_logic = prompt.get("environment_logic")
    if isinstance(environment_logic, dict):
        scenography = environment_logic.get("spatial_scenography")
        if isinstance(scenography, dict):
            scenography.setdefault("setting", "")
            scenography.setdefault("background_elements", [])
            scenography.setdefault("foreground_props", {})
            if not scenography["setting"]:
                scenography["setting"] = overrides["setting"]
            if not scenography["background_elements"]:
                scenography["background_elements"] = list(overrides["background_elements"])
            foreground_props = scenography["foreground_props"]
            if isinstance(foreground_props, dict):
                for key, value in overrides["foreground_props"].items():
                    if key not in foreground_props or _is_blank_value(foreground_props.get(key)):
                        foreground_props[key] = value

        illumination = environment_logic.get("illumination_rig")
        if isinstance(illumination, dict):
            illumination.setdefault("source_type", "")
            illumination.setdefault("chromaticity", "")
            illumination.setdefault("light_transport", "")
            if not illumination["source_type"]:
                illumination["source_type"] = overrides["illumination_source"]
            if not illumination["chromaticity"]:
                illumination["chromaticity"] = overrides["illumination_temp"]
            if not illumination["light_transport"]:
                illumination["light_transport"] = overrides["illumination_transport"]

    technical_logic = prompt.get("technical_logic")
    if isinstance(technical_logic, dict):
        optics = technical_logic.get("optical_configuration")
        if isinstance(optics, dict):
            optics.setdefault("lens_simulation", "")
            optics.setdefault("depth_of_field", "")
            optics.setdefault("shot_type", "")
            if not optics["lens_simulation"]:
                optics["lens_simulation"] = overrides["lens"]
            if not optics["depth_of_field"]:
                optics["depth_of_field"] = overrides["depth_of_field"]
            if not optics["shot_type"]:
                optics["shot_type"] = overrides["shot_type"]

    return prompt
