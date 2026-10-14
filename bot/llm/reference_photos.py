import asyncio
import hashlib
import logging
import mimetypes
from collections.abc import Iterable
from pathlib import Path

from google.genai.types import Content, FileData, Part

from bot.llm.preprocessors_genai import ensure_file_uploaded
from shared.config import config
from shared.models import MediaType

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

_reference_photo_contents: list[Content] | None = None
_reference_photo_lock = asyncio.Lock()
_reference_photo_contents_by_key: dict[str, list[Content]] = {}
_reference_photo_locks_by_key: dict[str, asyncio.Lock] = {}
_logged_missing_directory = False
_logged_missing_directories: set[str] = set()


def _project_root() -> Path:
    current_path = Path(__file__).resolve().parent
    for path in (current_path, *current_path.parents):
        candidate = path / "pyproject.toml"
        if candidate.exists():
            return path
    return Path.cwd()


def _guess_mime_type(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(path.name)
    if mime_type:
        return mime_type
    return "image/png"


def _resolve_reference_dir() -> Path | None:
    global _logged_missing_directory

    directory = config.reference_photos_dir
    if not directory:
        return None

    path = Path(directory)
    if not path.is_absolute():
        path = _project_root() / path

    if path.exists():
        return path

    if not _logged_missing_directory:
        logger.warning("Reference photos directory not found: %s", path)
        _logged_missing_directory = True

    return None


def _resolve_reference_dir_value(directory: str | Path | None) -> Path | None:
    if directory is None:
        return _resolve_reference_dir()

    path = Path(directory)
    if not path.is_absolute():
        path = _project_root() / path

    if path.exists():
        return path

    path_key = str(path)
    if path_key not in _logged_missing_directories:
        logger.warning("Reference photos directory not found: %s", path)
        _logged_missing_directories.add(path_key)

    return None


def _iter_reference_photo_paths(directory: Path) -> Iterable[Path]:
    try:
        files = sorted(
            [
                entry
                for entry in directory.iterdir()
                if entry.is_file() and entry.suffix.lower() in SUPPORTED_EXTENSIONS
            ]
        )
    except OSError as exc:
        logger.warning("Failed to read reference photos directory %s: %s", directory, exc)
        return []

    limit = config.reference_photos_limit
    if limit and limit > 0:
        files = files[:limit]
    return files


async def _build_reference_photo_content(path: Path, index: int) -> Content | None:
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError as exc:
        logger.warning("Failed to read reference photo %s: %s", path, exc)
        return None

    sha256 = hashlib.sha256(data).hexdigest()
    message_key = f"reference_photo_{index}_{sha256[:8]}"

    try:
        file_resource = await ensure_file_uploaded(message_key, data, MediaType.photo)
    except ValueError as exc:
        logger.warning("Failed to upload reference photo %s: %s", path, exc)
        return None

    mime_type = getattr(file_resource, "mime_type", None) or _guess_mime_type(path)
    file_uri = getattr(file_resource, "uri", "") or getattr(file_resource, "file_uri", "") or ""

    parts = [
        Part(
            file_data=FileData(
                file_uri=file_uri,
                mime_type=mime_type,
            )
        ),
        Part(
            text=(
                f"<reference_photo index={index} sha256={sha256[:10]} "
                f"filename='{path.name}'>Base appearance reference</reference_photo>"
            )
        ),
    ]

    return Content(role="user", parts=parts)


def _reference_cache_key(paths: Iterable[Path]) -> str:
    key_parts = []
    for path in paths:
        try:
            resolved = str(path.resolve())
        except OSError:
            resolved = str(path)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0
        key_parts.append(f"{resolved}:{mtime}")
    return "|".join(key_parts)


async def _load_reference_photo_contents_from_dir(directory: Path) -> list[Content]:
    contents: list[Content] = []
    for idx, photo_path in enumerate(_iter_reference_photo_paths(directory), start=1):
        content = await _build_reference_photo_content(photo_path, idx)
        if content:
            contents.append(content)

    if not contents:
        logger.info("No reference photos loaded from %s", directory)
    else:
        logger.info("Loaded %d reference photos from %s", len(contents), directory)

    return contents


async def _load_reference_photo_contents() -> list[Content]:
    directory = _resolve_reference_dir()
    if not directory:
        return []

    return await _load_reference_photo_contents_from_dir(directory)


async def get_reference_photo_contents() -> list[Content]:
    global _reference_photo_contents

    if _reference_photo_contents is not None:
        return list(_reference_photo_contents)

    async with _reference_photo_lock:
        if _reference_photo_contents is None:
            _reference_photo_contents = await _load_reference_photo_contents()

    return list(_reference_photo_contents)


async def get_reference_photo_contents_for_paths(paths: Iterable[Path]) -> list[Content]:
    path_list = sorted(
        [path for path in paths if path.exists()],
        key=lambda p: p.name.lower(),
    )
    if not path_list:
        return []

    cache_key = _reference_cache_key(path_list)
    cached = _reference_photo_contents_by_key.get(cache_key)
    if cached is not None:
        return list(cached)

    lock = _reference_photo_locks_by_key.setdefault(cache_key, asyncio.Lock())
    async with lock:
        cached_inside = _reference_photo_contents_by_key.get(cache_key)
        if cached_inside is not None:
            return list(cached_inside)

        contents: list[Content] = []
        for idx, path in enumerate(path_list, start=1):
            content = await _build_reference_photo_content(path, idx)
            if content:
                contents.append(content)
        _reference_photo_contents_by_key[cache_key] = contents
        return list(contents)


def get_reference_photo_paths(directory: str | Path | None = None) -> list[Path]:
    directory_path = _resolve_reference_dir_value(directory)
    if not directory_path:
        return []

    return list(_iter_reference_photo_paths(directory_path))
