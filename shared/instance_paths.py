from __future__ import annotations

from pathlib import Path

from shared.config import config


def parse_bot_id_from_token(token: str | None) -> int | None:
    if not token:
        return None
    prefix, _, _ = token.partition(":")
    try:
        return int(prefix)
    except (TypeError, ValueError):
        return None


def instance_bot_id() -> int | None:
    return parse_bot_id_from_token(config.active_bot_token)


def instance_tag(*, bot_id: int | None = None) -> str:
    resolved_bot_id = bot_id if bot_id is not None else instance_bot_id()
    if resolved_bot_id is not None:
        return f"bot_{resolved_bot_id}"

    variant = (config.persona_variant or "default").strip().lower()
    safe = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in variant)
    return f"variant_{safe or 'default'}"


def instance_var_root(*, bot_id: int | None = None) -> Path:
    root = Path.cwd() / "var" / "instances" / instance_tag(bot_id=bot_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


def debug_dir(*, bot_id: int | None = None) -> Path:
    path = instance_var_root(bot_id=bot_id) / "debug"
    path.mkdir(parents=True, exist_ok=True)
    return path


def episodes_dir(*, bot_id: int | None = None) -> Path:
    path = instance_var_root(bot_id=bot_id) / "episodes"
    path.mkdir(parents=True, exist_ok=True)
    return path


def memories_dir(*, bot_id: int | None = None) -> Path:
    path = instance_var_root(bot_id=bot_id) / "memories"
    path.mkdir(parents=True, exist_ok=True)
    return path


def profiles_dir(*, bot_id: int | None = None) -> Path:
    path = instance_var_root(bot_id=bot_id) / "user_profiles"
    path.mkdir(parents=True, exist_ok=True)
    return path
