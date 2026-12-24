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


class ContentFilterError(Exception):
    def __init__(self, detail: str | None = None):
        super().__init__(detail or "Content blocked by safety filters.")
        self.detail = detail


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
