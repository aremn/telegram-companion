from google import genai
from google.genai.types import HttpOptions

from shared.config import config

genai_client = genai.Client(
    api_key=config.gemini_api_key,
    http_options=HttpOptions(api_version="v1beta"),  # v1 has no speech and no preview models
)
