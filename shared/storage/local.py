from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from pathlib import Path
from typing import Final

from .protocols import Storage, StoredFile

_MIME_OVERRIDES: Final[dict[str, str]] = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


class LocalStorage(Storage):
    def __init__(self, base_path: Path):
        self._base_path = base_path
        self._tmp_path = base_path / ".tmp"
        self._base_path.mkdir(parents=True, exist_ok=True)
        self._tmp_path.mkdir(parents=True, exist_ok=True)

    async def save(self, data: bytes, *, category: str, mime_type: str) -> StoredFile:
        return await asyncio.to_thread(
            self._save_sync,
            data,
            category,
            mime_type,
        )

    async def read(self, key: str) -> bytes:
        path = self.path(key)
        return await asyncio.to_thread(path.read_bytes)

    async def delete(self, key: str) -> None:
        path = self.path(key)

        def _delete() -> None:
            try:
                path.unlink()
            except FileNotFoundError:
                return

        await asyncio.to_thread(_delete)

    def path(self, key: str) -> Path:
        path = (self._base_path / key).resolve(strict=False)
        try:
            path.relative_to(self._base_path.resolve(strict=False))
        except ValueError as exc:
            raise ValueError(f"Invalid key outside storage root: {key}") from exc
        return path

    def _save_sync(self, data: bytes, category: str, mime_type: str) -> StoredFile:
        sha256 = hashlib.sha256(data).hexdigest()
        size = len(data)
        extension = self._extension_from_mime(mime_type)

        key = self._build_key(category, sha256, extension)
        destination = self.path(key.as_posix())

        if destination.exists():
            return StoredFile(
                key=key.as_posix(),
                sha256=sha256,
                size=size,
                mime_type=mime_type,
            )

        destination.parent.mkdir(parents=True, exist_ok=True)

        tmp_path = self._tmp_path / f"{sha256}-{uuid.uuid4().hex}.tmp"
        with tmp_path.open("wb") as tmp_file:
            tmp_file.write(data)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())

        os.replace(tmp_path, destination)

        return StoredFile(
            key=key.as_posix(),
            sha256=sha256,
            size=size,
            mime_type=mime_type,
        )

    @staticmethod
    def _extension_from_mime(mime_type: str) -> str:
        override = _MIME_OVERRIDES.get(mime_type.lower())
        if override:
            return override
        import mimetypes

        ext = mimetypes.guess_extension(mime_type, strict=False)
        return ext or ".bin"

    @staticmethod
    def _build_key(category: str, sha256: str, extension: str) -> Path:
        safe_category = category.strip().replace("\\", "/").strip("/")
        if not safe_category:
            raise ValueError("Storage category cannot be empty")

        key_parts = [
            safe_category,
            sha256[:2],
            sha256[2:4],
            sha256,
        ]
        filename = f"{sha256}{extension}"
        return Path(*key_parts, filename)
