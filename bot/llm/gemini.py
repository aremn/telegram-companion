from google import genai
from google.genai import types as genai_types
from google.genai.types import FinishReason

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


# Some filters stay on whatever the settings above say.
BLOCKED = {FinishReason.SAFETY, FinishReason.PROHIBITED_CONTENT, FinishReason.BLOCKLIST}


class ContentFilterError(Exception):
    def __init__(self, detail: str | None = None):
        super().__init__(detail or "Content blocked by safety filters.")
        self.detail = detail


def raise_if_blocked(response: genai.types.GenerateContentResponse) -> None:
    feedback = response.prompt_feedback
    if feedback and feedback.block_reason:
        raise ContentFilterError(f"The prompt was blocked: {feedback.block_reason}")
    for candidate in response.candidates or []:
        if candidate.finish_reason in BLOCKED:
            raise ContentFilterError(f"The answer was blocked: {candidate.finish_reason}")
