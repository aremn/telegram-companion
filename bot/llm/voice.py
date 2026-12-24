import io

import numpy as np
import soundfile as sf
from google.genai import types as genai_types

from bot.llm.clients import genai_client
from bot.llm.gemini import SAFETY_SETTINGS_TO_DISABLE_FILTERS, raise_if_blocked
from bot.llm.models import VOICE_MODEL
from shared.config import config

VOICES = {"female": "laomedeia", "male": "charon"}
LANGUAGE = "ru-RU"
SAMPLE_RATE = 24_000


async def generate_voice(script: str, tone: str) -> bytes:
    """Return the script read aloud, as OGG/Opus, the format of Telegram voice notes.

    The tone is a short remark in brackets. Given longer instructions, the model says
    sentences that are not in the script.
    """
    response = await genai_client.aio.models.generate_content(
        model=VOICE_MODEL,
        contents=f"[{tone}] {script}",
        config=genai_types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            safety_settings=SAFETY_SETTINGS_TO_DISABLE_FILTERS,
            speech_config=genai_types.SpeechConfig(
                voice_config=genai_types.VoiceConfig(
                    prebuilt_voice_config=genai_types.PrebuiltVoiceConfig(
                        voice_name=VOICES[config.persona_variant]
                    )
                ),
                language_code=LANGUAGE,
            ),
        ),
    )
    raise_if_blocked(response)
    pcm = b"".join(part.inline_data.data for part in response.parts or [] if part.inline_data)
    if not pcm:
        raise RuntimeError("The model returned no audio")
    audio = io.BytesIO()
    sf.write(audio, np.frombuffer(pcm, np.int16), SAMPLE_RATE, format="OGG", subtype="OPUS")
    return audio.getvalue()
