from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class StoredFile:
    key: str
    sha256: str
    size: int
    mime_type: str


class Storage(Protocol):
    async def save(self, data: bytes, *, category: str, mime_type: str) -> StoredFile:
        pass

    async def read(self, key: str) -> bytes:
        pass

    async def delete(self, key: str) -> None:
        pass

    def path(self, key: str) -> Path:
        pass
