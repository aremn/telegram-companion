import base64
import io
import logging

import numpy as np
import soundfile as sf
from google import genai
from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict

from bot.llm.clients import client, genai_client
from bot.llm.gemini import SAFETY_SETTINGS_TO_DISABLE_FILTERS, raise_if_blocked, write_debug_payload

logger = logging.getLogger(__name__)


VOICE_MODEL = "gemini-2.5-flash-preview-tts"


class VoiceConfig(BaseModel):
    voice_name: str
    system_prompt: str
    language_code: str | None = None

    model_config = ConfigDict(frozen=True)


VOICE_CONFIGS: dict[str, VoiceConfig] = {
    "default": VoiceConfig(
        voice_name="laomedeia",
        system_prompt=(
            "You are companion: a young Russian woman speaking informally at a normal, comfortable volume. "
            "Your timbre is soft and relaxed, but clearly audible (not a whisper). "
            "Imagine you're talking to a close friend in a quiet room during the day. "
            "You must NOT sound like a narrator or presenter. "
            "Keep your pacing unhurried, with short natural pauses as if you are thinking aloud. "
            "Add a few light fillers like 'ммм', 'эээ', 'ну...', 'короче', but do not overdo it. "
            "AVOID a high-energy or 'customer service' voice, but keep the tone alive and human. "
            "Simulate a Telegram voice note recorded on a smartphone indoors. "
            "Keep a soft room tone and steady mic distance so speech stays clear."
        ),
        language_code="ru-RU",
    ),
}


DEFAULT_VOICE_CONFIG = "default"


class VoiceGenerationResult(BaseModel):
    audio_bytes: bytes

    model_config = ConfigDict(frozen=True)


def _extract_first_audio_part(
    response: genai.types.GenerateContentResponse,
) -> tuple[bytes, str | None] | None:
    candidates = list(response.candidates or [])
    for candidate in candidates:
        content = candidate.content
        parts = content.parts if content else None
        if not parts:
            continue
        for part in parts:
            inline_data = part.inline_data
            if inline_data is None:
                continue

            mime_type = inline_data.mime_type
            if not isinstance(mime_type, str) or not mime_type.startswith("audio"):
                continue

            data = inline_data.data
            if isinstance(data, bytes):
                return data, mime_type
            if isinstance(data, bytearray):
                return bytes(data), mime_type

    return None


def _convert_pcm_to_float(audio_bytes: bytes, sample_rate: int = 24000) -> tuple[np.ndarray, int]:
    if len(audio_bytes) % 2 != 0:
        logger.warning(f"Audio buffer size {len(audio_bytes)} is not aligned to int16. Truncating.")
        audio_bytes = audio_bytes[:-1]

    pcm = np.frombuffer(audio_bytes, dtype=np.int16)
    float_audio = pcm.astype(np.float32) / 32768.0

    logger.debug(
        f"Converted PCM to float. rate={sample_rate}Hz samples={len(float_audio)} bytes={len(audio_bytes)}"
    )
    return float_audio, sample_rate


def _convert_float_audio_to_ogg_opus(float_audio: np.ndarray, sample_rate: int) -> bytes:
    if float_audio.size == 0:
        raise ValueError("Cannot encode empty audio array")

    if float_audio.ndim != 1:
        logger.warning(
            f"Audio array should be 1D for mono, got shape {float_audio.shape}. Flattening."
        )
        float_audio = float_audio.flatten()

    buffer = io.BytesIO()
    sf.write(buffer, float_audio, sample_rate, format="OGG", subtype="OPUS")
    opus_bytes = buffer.getvalue()

    logger.debug(
        f"Encoded to OGG/Opus: {len(opus_bytes)} bytes "
        f"(compression ratio: {len(float_audio) * 4 / len(opus_bytes):.1f}x)"
    )
    return opus_bytes


def _resolve_voice_config(config_id: str | None) -> tuple[str, VoiceConfig]:
    if config_id and config_id in VOICE_CONFIGS:
        return config_id, VOICE_CONFIGS[config_id]
    if config_id and config_id not in VOICE_CONFIGS:
        logger.warning(
            "Unknown voice config %s. Falling back to default (%s).",
            config_id,
            DEFAULT_VOICE_CONFIG,
        )
    return DEFAULT_VOICE_CONFIG, VOICE_CONFIGS[DEFAULT_VOICE_CONFIG]


def _build_voice_segments(
    voice_config: VoiceConfig,
    style_instruction: str | None,
    script: str,
) -> list[str]:
    system_prompt = voice_config.system_prompt
    if style_instruction:
        system_prompt = f"{system_prompt}\n\nAdditional style: {style_instruction}"

    segments = [
        system_prompt,
        "Speak the following script naturally, preserving meaning, emojis, and language switching. "
        "Add small fillers or tiny pauses when it feels right, and keep breaths soft and subtle.",
        script,
        "Return audio only. Do not include text or explanations.",
    ]
    return segments


def _prepare_voice_contents(segments: list[str]) -> list[genai.types.Content]:
    parts = [genai.types.Part(text=segment) for segment in segments]
    return [genai.types.Content(role="user", parts=parts)]


async def _generate_voice(
    *,
    config_id: str,
    voice_config: VoiceConfig,
    segments: list[str],
) -> VoiceGenerationResult:
    contents = _prepare_voice_contents(segments)
    voice_name = voice_config.voice_name
    response = await genai_client.aio.models.generate_content(
        config=genai.types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
            speech_config=genai.types.SpeechConfig(
                voice_config=genai.types.VoiceConfig(
                    prebuilt_voice_config=genai.types.PrebuiltVoiceConfig(voice_name=voice_name)
                ),
                language_code=voice_config.language_code,
            ),
        ),
        model=VOICE_MODEL,
        contents=contents,
    )
    raise_if_blocked(response)
    write_debug_payload(
        f"generate_voice_response_{config_id}_{voice_name}.json",
        response.model_dump(exclude_none=True),
    )

    audio_payload = _extract_first_audio_part(response)
    if not audio_payload:
        candidates = list(response.candidates or [])
        first_candidate = candidates[0] if candidates else None
        finish_reason = first_candidate.finish_reason if first_candidate else None
        logger.warning(
            "Voice generation returned no audio. config=%s voice=%s finish_reason=%s",
            config_id,
            voice_name,
            finish_reason,
        )
        raise RuntimeError(
            f"Voice generation returned no audio for config '{config_id}' (voice={voice_name}, finish_reason={finish_reason})."
        )

    audio_bytes_raw, _ = audio_payload

    float_audio, sample_rate = _convert_pcm_to_float(audio_bytes_raw)
    audio_bytes = _convert_float_audio_to_ogg_opus(float_audio, sample_rate)

    return VoiceGenerationResult(audio_bytes=audio_bytes)


async def generate_voice(
    script: str,
    style_prompt: str | None = None,
    *,
    config_id: str | None = None,
) -> VoiceGenerationResult:
    normalized_script = script.strip()
    if not normalized_script:
        raise ValueError("Voice script must not be empty.")

    style_instruction = style_prompt.strip() if style_prompt else None
    effective_config_id, voice_config = _resolve_voice_config(config_id)

    segments = _build_voice_segments(voice_config, style_instruction, normalized_script)
    debug_contents = _prepare_voice_contents(segments)
    write_debug_payload(
        "generate_voice_contents.json",
        [content.model_dump(exclude_none=True) for content in debug_contents],
    )

    logger.info(
        f"Generating voice. config={effective_config_id} script_len={len(normalized_script)} custom_style={bool(style_instruction)}",
    )

    result = await _generate_voice(
        config_id=effective_config_id,
        voice_config=voice_config,
        segments=segments,
    )
    logger.info(
        "Voice generation succeeded config=%s voice=%s bytes=%s",
        effective_config_id,
        voice_config.voice_name,
        len(result.audio_bytes),
    )
    return result


async def transcribe_audio(audio_file: bytes) -> ChatCompletion:
    base64_audio = base64.b64encode(audio_file).decode("utf-8")
    response = await client.chat.completions.create(
        model="gemini-2.5-flash-lite-preview-06-17",
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": "transcribe the following audio to text",
                    },
                    {
                        "type": "input_audio",
                        "input_audio": {
                            "data": base64_audio,
                            "format": "wav",
                        },
                    },
                ],
            },
        ],
        temperature=0.0,
        max_tokens=2000,
    )
    return response
