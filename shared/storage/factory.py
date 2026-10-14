from __future__ import annotations

from pathlib import Path

from shared.config import config
from shared.storage.local import LocalStorage
from shared.storage.protocols import Storage


def _project_root() -> Path:
    current_path = Path(__file__).resolve().parent
    for path in (current_path, *current_path.parents):
        candidate = path / "pyproject.toml"
        if candidate.exists():
            return path
    raise FileNotFoundError("Project root with 'pyproject.toml' not found.")


def create_storage() -> Storage:
    configured_path = Path(config.media_dir)
    base_path = (
        configured_path if configured_path.is_absolute() else (_project_root() / configured_path)
    )
    return LocalStorage(base_path)
