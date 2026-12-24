"""Photos that show how the persona looks."""

import mimetypes
from pathlib import Path

from google.genai.types import Part

from shared.config import config

PROJECT = Path(__file__).resolve().parents[2]
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def get_reference_photo_paths(directory: str | None = None, file: str | None = None) -> list[Path]:
    """The photos of a folder, or only the given one if the folder has it."""
    directory = directory or config.reference_photos_dir
    if not directory:
        return []
    folder = PROJECT / directory
    if not folder.is_dir():
        return []
    paths = sorted(path for path in folder.iterdir() if path.suffix.lower() in EXTENSIONS)
    if chosen := [path for path in paths if path.name == file]:
        return chosen
    return paths[: config.reference_photos_limit or None]


def reference_photo_parts(paths: list[Path]) -> list[Part]:
    # Sent with each request: files uploaded to Gemini disappear after two days.
    return [
        Part.from_bytes(data=path.read_bytes(), mime_type=mimetypes.guess_type(path)[0])
        for path in paths
    ]
