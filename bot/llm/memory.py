"""Files with what the bot remembers about each user."""

import json
from pathlib import Path
from typing import Any

from shared.instance_paths import episodes_dir, memories_dir, profiles_dir

EPISODES_DIR = episodes_dir()
MEMORIES_DIR = memories_dir()
PROFILES_DIR = profiles_dir()
MAX_EPISODES = 30
MAX_MEMORIES = 20


def load_episodes(user_id: int) -> list[dict[str, Any]]:
    """What the persona itself was doing."""
    return _read(EPISODES_DIR / f"{user_id}.json", [])


def add_episode(user_id: int, episode: dict[str, Any]) -> None:
    _write(EPISODES_DIR / f"{user_id}.json", [*load_episodes(user_id), episode][-MAX_EPISODES:])


def load_memories(user_id: int) -> list[dict[str, Any]]:
    """What the user told."""
    return _read(MEMORIES_DIR / f"{user_id}.json", [])


def add_memory(user_id: int, memory: dict[str, Any]) -> None:
    _write(MEMORIES_DIR / f"{user_id}.json", [*load_memories(user_id), memory][-MAX_MEMORIES:])


def load_user_profile(user_id: int) -> dict[str, str]:
    return _read(PROFILES_DIR / f"{user_id}.json", {})


def update_user_profile(user_id: int, key: str, value: str) -> None:
    _write(PROFILES_DIR / f"{user_id}.json", load_user_profile(user_id) | {key: value})


def _read(path: Path, empty: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty


def _write(path: Path, content: Any) -> None:
    # The file is replaced as a whole, so a crash cannot leave half of it.
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
