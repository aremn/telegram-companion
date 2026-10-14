from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

from shared.instance_paths import instance_var_root

AGENT_LOG_DIR = instance_var_root() / "agent_logs"
AGENT_LOG_DIR.mkdir(parents=True, exist_ok=True)

LOG_RETENTION_DAYS = 7
MAX_LOG_VALUE_CHARS = 4000
_last_prune_ts = 0


def _truncate_value(value: object, limit: int = MAX_LOG_VALUE_CHARS) -> object:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "..."
    return value


def _normalize_event(event: dict) -> dict:
    normalized: dict = {}
    for key, value in event.items():
        if isinstance(value, dict):
            normalized[key] = {k: _truncate_value(v) for k, v in value.items()}
        elif isinstance(value, list):
            normalized[key] = [_truncate_value(item) for item in value]
        else:
            normalized[key] = _truncate_value(value)
    return normalized


def _prune_old_logs(now_ts: int) -> None:
    global _last_prune_ts
    if now_ts - _last_prune_ts < 3600:
        return
    _last_prune_ts = now_ts
    cutoff = now_ts - LOG_RETENTION_DAYS * 86400
    for path in AGENT_LOG_DIR.rglob("*.jsonl"):
        try:
            if int(path.stat().st_mtime) < cutoff:
                path.unlink()
        except OSError:
            continue


async def log_agent_event(user_id: int, event: dict) -> None:
    now = datetime.now(UTC)
    now_ts = int(now.timestamp())
    _prune_old_logs(now_ts)

    payload = {
        "ts": now.isoformat(),
        "user_id": user_id,
        **_normalize_event(event),
    }

    day = now.strftime("%Y%m%d")
    user_dir = AGENT_LOG_DIR / f"user_{user_id}"
    user_dir.mkdir(parents=True, exist_ok=True)
    path = user_dir / f"{day}.jsonl"
    line = json.dumps(payload, ensure_ascii=False)

    def _append() -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    try:
        await asyncio.to_thread(_append)
    except OSError:
        return
