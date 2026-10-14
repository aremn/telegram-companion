from __future__ import annotations

from sqlalchemy.engine import make_url


def async_engine_kwargs(database_url: str) -> dict[str, object]:
    try:
        url = make_url(database_url)
    except Exception:
        return {}

    if url.get_backend_name() == "sqlite":
        return {"connect_args": {"timeout": 30}}
    return {}
