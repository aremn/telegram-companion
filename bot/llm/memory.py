import json
import logging

from shared.instance_paths import episodes_dir, memories_dir, profiles_dir

logger = logging.getLogger(__name__)


EPISODES_DIR = episodes_dir()


MEMORIES_DIR = memories_dir()


PROFILES_DIR = profiles_dir()


MAX_TOOL_MEMORIES = 20


def load_recent_episodes(user_id: int, limit: int = 3) -> list[dict[str, str]]:
    path = EPISODES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        return data[-limit:]
    except OSError:
        return []
    except json.JSONDecodeError:
        return []


def load_recent_memories(user_id: int, limit: int = 5) -> list[dict[str, str]]:
    path = MEMORIES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            return []
        return data[-limit:]
    except OSError:
        return []
    except json.JSONDecodeError:
        return []


def load_user_profile(user_id: int) -> dict[str, str]:
    path = PROFILES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items()}
    except OSError:
        return {}
    except json.JSONDecodeError:
        return {}


def write_user_profile(
    user_id: int, updates: dict[str, str], mode: str = "merge"
) -> dict[str, str]:
    profile = {} if mode == "replace" else load_user_profile(user_id)
    for key, value in updates.items():
        profile[str(key)] = str(value)
    path = PROFILES_DIR / f"{user_id}.json"
    try:
        path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Failed to write profile for user %s: %s", user_id, exc)
    return profile


def append_user_memory(user_id: int, entry: dict) -> None:
    path = MEMORIES_DIR / f"{user_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            data = []
    except OSError:
        data = []
    except json.JSONDecodeError:
        data = []

    data.append(entry)
    data = data[-MAX_TOOL_MEMORIES:]
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Failed to append memory for user %s: %s", user_id, exc)
