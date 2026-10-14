import logging
from typing import Any

from google.genai import types as genai_types
from pydantic import BaseModel

logger = logging.getLogger(__name__)


def get_google_search_declaration() -> genai_types.FunctionDeclaration:
    parameters = genai_types.Schema(
        type=genai_types.Type.OBJECT,
        properties={
            "query": genai_types.Schema(
                type=genai_types.Type.STRING,
                description="Search query for Google",
            )
        },
        required=["query"],
    )
    return genai_types.FunctionDeclaration(
        name="google_search",
        description="Search for current information on the internet (weather, news, events after 2021)",
        parameters=parameters,
    )


async def google_search(query: str) -> str:
    logger.info(f"GoogleSearch called: {query}")
    result = "Погода в Москве: +12°C, облачно с прояснениями. Ветер 3 м/с, влажность 65%."
    return result


async def execute_function_call(function_call: genai_types.FunctionCall) -> str:
    function_name = function_call.name
    args: dict[str, Any] = function_call.args or {}
    logger.info(f"Executing function: {function_name}")

    if function_name == "google_search":
        query_value = args.get("query", "")
        query = str(query_value)
        return await google_search(query)
    else:
        logger.warning(f"Unknown function: {function_name}")
        return f"Error: Unknown function '{function_name}'"


class PhotoPrompt(BaseModel):
    prompt: dict[str, Any]


async def generate_photo_prompt(user_request: str, reference_photos_count: int = 1) -> PhotoPrompt:
    identity = (
        "the same woman from the reference photos"
        if reference_photos_count > 0
        else "a young woman"
    )
    prompt = {
        "protocol_manifest": {
            "version": "19.0_terminal_logic_matrix",
            "architecture_type": "Node-Based Hierarchical Schema",
            "objective": "Everyday smartphone selfie realism",
            "fidelity_parameters": {
                "aspect_ratio": "3:4",
                "resolution": "12MP / phone camera",
                "engine_mode": "Physical Rendering (PBR)",
                "filtering_synthesis": "Phone-camera processing / authentic grain",
            },
        },
        "subject_logic": {
            "biometric_anchor": {
                "identity": identity,
                "likeness_fidelity": 1.0,
                "facial_configuration": {
                    "gaze": "",
                    "expression": "",
                    "posture": "",
                },
            },
            "anatomical_specifications": {
                "dermal_layer": {
                    "texture": "",
                    "environmental_response": "",
                    "detail_mapping": "",
                    "shader_logic": "",
                },
                "ocular_system": {
                    "pigmentation": "",
                    "iris_rendering": "",
                    "corneal_reflection": "",
                },
                "capillary_system": {
                    "color_profile": "",
                    "geometry": "",
                    "interaction": "",
                },
            },
        },
        "wardrobe_logic": {
            "garment_hierarchy": {
                "outerwear": {
                    "type": "",
                    "material_physics": "",
                    "structural_details": [],
                },
                "headwear_module": {
                    "primary": "",
                    "secondary": "",
                },
            },
            "cosmetic_logic": {
                "philosophy": "Natural look",
                "application": [],
            },
        },
        "environment_logic": {
            "spatial_scenography": {
                "setting": "",
                "background_elements": [],
                "foreground_props": {
                    "skis": "",
                    "physics": "",
                },
            },
            "illumination_rig": {
                "source_type": "",
                "chromaticity": "",
                "light_transport": "",
            },
        },
        "technical_logic": {
            "optical_configuration": {
                "lens_simulation": "",
                "depth_of_field": "",
                "shot_type": "",
            },
            "pipeline_directives": {
                "color_grade": "Natural phone-camera palette",
                "texture_retention": "Smartphone grain / light compression",
                "artifacting": "No beauty filters / No idealized perfections / handheld phone capture",
            },
        },
    }
    logger.info("Built base photo prompt schema for request=%r", user_request[:80])
    return PhotoPrompt(prompt=prompt)
