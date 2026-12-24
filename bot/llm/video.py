import asyncio
import base64
import logging
import mimetypes
import subprocess
import tempfile
from pathlib import Path

from bot.llm.clients import genai_client
from bot.llm.models import VIDEO_MODEL
from shared.config import config

logger = logging.getLogger(__name__)


MAX_REFERENCE_IMAGES = 3  # the limit for one person


VIDEO_NOTE_SIZE = 384


VIDEO_NOTE_DURATION_SECONDS = 8


PEOPLE = {"female": ("A beautiful young woman", "She", "Her"), "male": ("A young man", "He", "His")}


def _guess_image_mime_type(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(path.name)
    return mime_type or "image/jpeg"


async def _reference_images(photos: list[Path]) -> list[dict[str, str]]:
    return [
        {
            "type": "image",
            "data": base64.b64encode(await asyncio.to_thread(path.read_bytes)).decode(),
            "mime_type": _guess_image_mime_type(path),
        }
        for path in photos[:MAX_REFERENCE_IMAGES]
    ]


async def _convert_to_video_note(video_bytes: bytes) -> bytes:
    if not video_bytes:
        raise ValueError("Empty video payload received for conversion.")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_dir_path = Path(tmpdir)
        source_path = tmp_dir_path / "source.mp4"
        output_path = tmp_dir_path / "video_note.mp4"

        await asyncio.to_thread(source_path.write_bytes, video_bytes)

        crop_filter = (
            f"crop=min(iw\\,ih):min(iw\\,ih):(iw-min(iw\\,ih))/2:(ih-min(iw\\,ih))/2,"
            f"scale={VIDEO_NOTE_SIZE}:{VIDEO_NOTE_SIZE}:flags=lanczos"
        )
        ffmpeg_cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(source_path),
            "-vf",
            crop_filter,
            "-c:v",
            "libx264",
            "-profile:v",
            "baseline",
            "-level",
            "3.0",
            "-preset",
            "medium",
            "-b:v",
            "800k",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-pix_fmt",
            "yuv420p",
            str(output_path),
        ]

        logger.info("Running ffmpeg: %s", " ".join(ffmpeg_cmd))

        process = await asyncio.to_thread(
            subprocess.run, ffmpeg_cmd, capture_output=True, text=True, check=False
        )
        if process.returncode != 0:
            logger.error("ffmpeg failed to create video note: %s", process.stderr)
            raise RuntimeError("Video note conversion failed.")

        return await asyncio.to_thread(output_path.read_bytes)


async def generate_reference_video(
    prompt: str, photos: list[Path], speech: str | None = None
) -> bytes:
    logger.info(
        "Generating a video. prompt_len=%d, speech=%s",
        len(prompt),
        speech[:50] if speech else None,
    )

    person, subject, possessive = PEOPLE[config.persona_variant]
    composition_prefix = (
        "Extreme Close-up Selfie POV: A candid video message recorded on a smartphone front camera. "
        f"{person} is talking directly to the viewer. "
        "Camera Movement: Authentic handheld camera shake, slight jitter consistent with holding a phone with one arm extended. "
        "The camera angle is slightly from above (classic selfie angle). "
        f"Subject: {subject} is looking straight into the camera lens (making eye contact with the viewer). "
        f"{possessive} visible hand is empty, maybe touching the hair or face. "
        "One shoulder is slightly raised, implying the other arm is holding the camera out of frame. "
        "Lighting & Quality: Amateur domestic lighting, slightly dim bedroom or living room background, "
        "realistic skin texture, digital noise, wide-angle lens distortion typical of front cameras. "
        "No professional makeup, casual home clothes. "
    )

    avoid = (
        "Do not show a phone, a phone screen or a reflection of the camera. "
        "No third person view, professional lighting, tripod or stable camera. "
        f"{subject} does not look away. "
    )
    speech_instruction = f'{subject} says, "{speech}" ' if speech else ""

    interaction = await genai_client.aio.interactions.create(
        model=VIDEO_MODEL,
        input=[
            *await _reference_images(photos),
            {"type": "text", "text": composition_prefix + avoid + speech_instruction + prompt},
        ],
        response_format={
            "type": "video",
            "duration": f"{VIDEO_NOTE_DURATION_SECONDS}s",
            "aspect_ratio": "16:9",
            "resolution": "720p",
        },
        store=False,
    )
    if interaction.output_video is None:
        raise RuntimeError(f"The model returned no video (status={interaction.status})")
    video_bytes = base64.b64decode(interaction.output_video.data)
    logger.info("Generated a video: %d bytes", len(video_bytes))
    return video_bytes


async def generate_video_note(prompt: str, photos: list[Path], speech: str | None = None) -> bytes:
    raw_video = await generate_reference_video(prompt, photos, speech=speech)
    return await _convert_to_video_note(raw_video)
