from __future__ import annotations

import json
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


def load_latest_activity(user_id: int, directory: Path = _EPISODES_DIR) -> ActivityEntry | None:
    try:
        payload = json.loads((directory / f"{user_id}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    entries = [entry for item in payload if (entry := _parse_activity_entry(item))]
    return max(entries, key=lambda entry: entry.ts, default=None)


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
