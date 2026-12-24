import base64
import json
import logging

from google import genai
from google.genai import types as genai_types
from google.genai.types import FinishReason

from shared.instance_paths import debug_dir

DEBUG_DIR = debug_dir()


SAFETY_SETTINGS_TO_DISABLE_FILTERS = [
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
    genai_types.SafetySetting(
        category=genai_types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
        threshold=genai_types.HarmBlockThreshold.BLOCK_NONE,
    ),
]


def _debug_json_default(obj: object) -> str:
    if isinstance(obj, (bytes, bytearray)):
        return base64.b64encode(obj).decode("ascii")
    return repr(obj)


class ContentFilterError(Exception):
    def __init__(self, detail: str | None = None):
        super().__init__(detail or "Content blocked by safety filters.")
        self.detail = detail


def write_debug_payload(filename: str, payload: object) -> None:
    path = DEBUG_DIR / filename
    try:
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(
                json.dumps(
                    payload,
                    indent=2,
                    ensure_ascii=False,
                    default=_debug_json_default,
                ),
                encoding="utf-8",
            )
    except OSError as exc:
        logging.getLogger(__name__).debug("Failed to write %s: %s", path, exc)


def raise_if_blocked(response: genai.types.GenerateContentResponse) -> None:
    prompt_feedback = response.prompt_feedback
    if prompt_feedback:
        for rating in prompt_feedback.safety_ratings or []:
            if rating.blocked:
                raise ContentFilterError("Prompt rejected by safety filters.")

    for candidate in response.candidates or []:
        if candidate.finish_reason == FinishReason.SAFETY:
            raise ContentFilterError("Generation stopped by safety filters.")
        for rating in candidate.safety_ratings or []:
            if rating.blocked:
                raise ContentFilterError("Generation stopped by safety filters.")
