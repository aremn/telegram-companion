import asyncio
import logging
import mimetypes
import subprocess
import tempfile
from pathlib import Path

from google import genai

from bot.llm.clients import genai_client
from bot.llm.gemini import DEBUG_DIR
from bot.llm.reference_photos import get_reference_photo_paths

logger = logging.getLogger(__name__)


VIDEO_MODEL = "veo-3.1-generate-preview"


VIDEO_POLL_INTERVAL_SECONDS = 10.0


VIDEO_NOTE_SIZE = 384


VIDEO_NOTE_DURATION_SECONDS = 8


def _guess_image_mime_type(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(path.name)
    return mime_type or "image/jpeg"


async def _build_video_reference_images() -> list[genai.types.VideoGenerationReferenceImage]:
    paths = get_reference_photo_paths()[:3]
    references: list[genai.types.VideoGenerationReferenceImage] = []

    for path in paths:
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            logger.warning("Failed to read reference photo %s: %s", path, exc)
            continue

        references.append(
            genai.types.VideoGenerationReferenceImage(
                image=genai.types.Image(
                    image_bytes=data,
                    mime_type=_guess_image_mime_type(path),
                ),
                reference_type=genai.types.VideoGenerationReferenceType.ASSET,
            )
        )

    return references


async def _poll_veo_operation(operation: genai.types.GenerateVideosOperation):
    while True:
        operation = await genai_client.aio.operations.get(operation)
        logger.info("Veo operation done=%s", operation.done)

        if operation.done:
            logger.info(
                "Veo operation completed. response=%s, error=%s",
                operation.response,
                getattr(operation, "error", None),
            )
            return operation

        await asyncio.sleep(VIDEO_POLL_INTERVAL_SECONDS)


async def _download_veo_video_bytes(operation: genai.types.GenerateVideosOperation) -> bytes:
    logger.info(
        "Veo download: response=%s, generated_videos=%s",
        operation.response,
        operation.response.generated_videos if operation.response else None,
    )

    if not operation.response or not operation.response.generated_videos:
        raise RuntimeError("No videos in Veo response")

    generated_video = operation.response.generated_videos[0]
    video = generated_video.video

    if video is None:
        raise RuntimeError("No video in Veo response")

    logger.info(
        "Veo video object: uri=%s, video_bytes=%s",
        video.uri,
        "present" if video.video_bytes else "None",
    )

    if video.video_bytes:
        return video.video_bytes

    downloaded = await genai_client.aio.files.download(file=video)
    if isinstance(downloaded, bytes):
        return downloaded

    raise RuntimeError(f"Unexpected download result type: {type(downloaded)}")


async def _convert_to_video_note(video_bytes: bytes) -> bytes:
    if not video_bytes:
        raise ValueError("Empty video payload received for conversion.")

    debug_source_path = DEBUG_DIR / "video_note_source.mp4"
    debug_output_path = DEBUG_DIR / "video_note_output.mp4"
    await asyncio.to_thread(debug_source_path.write_bytes, video_bytes)
    logger.info("Saved source video to %s (%d bytes)", debug_source_path, len(video_bytes))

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

        result_bytes = await asyncio.to_thread(output_path.read_bytes)

        await asyncio.to_thread(debug_output_path.write_bytes, result_bytes)
        logger.info("Saved output video to %s (%d bytes)", debug_output_path, len(result_bytes))

        return result_bytes


async def generate_reference_video(prompt: str, speech: str | None = None) -> bytes:
    logger.info(
        "Generating Veo video. prompt_len=%d, speech=%s",
        len(prompt),
        speech[:50] if speech else None,
    )

    reference_images = await _build_video_reference_images()
    if reference_images:
        logger.info("Using %d reference images for Veo", len(reference_images))
    else:
        logger.warning("No reference images found, generating video without references")

    composition_prefix = (
        "Extreme Close-up Selfie POV: A candid video message recorded on a smartphone front camera. "
        "A beautiful young woman is talking directly to the viewer. "
        "Camera Movement: Authentic handheld camera shake, slight jitter consistent with holding a phone with one arm extended. "
        "The camera angle is slightly from above (classic selfie angle). "
        "Subject: She is looking straight into the camera lens (making eye contact with the viewer). "
        "Her visible hand is empty, maybe touching her hair or face. "
        "One shoulder is slightly raised, implying the other arm is holding the camera out of frame. "
        "Lighting & Quality: Amateur domestic lighting, slightly dim bedroom or living room background, "
        "realistic skin texture, digital noise, wide-angle lens distortion typical of front cameras. "
        "No professional makeup, casual home clothes. "
    )

    negative_prompt = (
        "holding a phone, cellphone in hand, camera in reflection, third person view, "
        "professional lighting, tripod, stable camera, looking away, phone screen visible, multiple phones"
    )

    if speech:
        speech_instruction = f'She says, "{speech}" '
        full_prompt = composition_prefix + speech_instruction + prompt
    else:
        full_prompt = composition_prefix + prompt

    operation = await genai_client.aio.models.generate_videos(
        model=VIDEO_MODEL,
        prompt=full_prompt,
        config=genai.types.GenerateVideosConfig(
            aspect_ratio="16:9",
            number_of_videos=1,
            duration_seconds=VIDEO_NOTE_DURATION_SECONDS,
            reference_images=reference_images if reference_images else None,
            negative_prompt=negative_prompt,
        ),
    )

    logger.info("Veo operation started: %s", operation.name)

    completed_operation = await _poll_veo_operation(operation)
    video_bytes = await _download_veo_video_bytes(completed_operation)
    logger.info("Downloaded Veo video: %d bytes", len(video_bytes))

    return video_bytes


async def generate_video_note(prompt: str, speech: str | None = None) -> bytes:
    raw_video = await generate_reference_video(prompt, speech=speech)
    return await _convert_to_video_note(raw_video)
