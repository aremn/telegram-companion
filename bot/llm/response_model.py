from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ActionAnswerText(BaseModel):
    type: Literal["answer_text"]
    text: str
    reply_to_message_id: int | None = Field(
        default=None,
        description="Optional message ID to reply to. Should be provided if you want to show a reply in telegram UI.",
    )


class ActionAnswerVoice(BaseModel):
    type: Literal["answer_voice"]
    text: str = Field(
        description="Exact script for the voice message. Should already include fillers, pauses, etc."
    )
    tone: str = Field(
        default="softly, relaxed",
        max_length=40,
        description="One to three English words about the tone, such as 'softly, relaxed'.",
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="Optional message ID to reply to. Provide when the voice should appear as a reply in Telegram UI.",
    )


class ActionReaction(BaseModel):
    type: Literal["reaction"]
    message_id: int
    reaction: Literal[
        "👍",
        "👎",
        "❤",
        "🔥",
        "🥰",
        "🤣",
        "😍",
        "😘",
        "😢",
        "😱",
        "🤔",
        "🤯",
        "🤬",
        "🤮",
        "👏",
        "😁",
        "😡",
    ]


class ActionWait(BaseModel):
    type: Literal["wait"]
    wait_time: int = Field(
        description="Time to wait in milliseconds. Should be 1 second or more in order to not hit FloodError."
    )


class ActionDeleteLastMessage(BaseModel):
    type: Literal["delete_last_message"]


class ActionEditLastMessage(BaseModel):
    type: Literal["edit_last_message"]
    text: str


class ActionSendMyPhoto(BaseModel):
    type: Literal["send_my_photo"]
    relevant_photos_message_ids: list[int] = Field(
        description="List of message IDs of photos from the current chat that are needed to create a new photo. At most 3 messages. Only photos with message ids you select, will be visible for generative LLM. If no photos are needed from the current chat, leave the list empty."
    )
    prompt: str = Field(
        description="Detailed prompt in english for another LLM to create a photo. Prompt should mention what to do with the photo(s) and how the final photo should look like in details. Every time you mention something from existing context, you must mention message ids of corresponding photos. Another LLM should be able to create a photo from the prompt and photos you provide. Don't explain my constant personal traits (like age, hair color, etc.), it will be infered from reference photos. If relevant_photos_message_ids is not empty, you must mention message ids of corresponding photos in the prompt with explanation of how they should be used."
    )
    aspect_ratio: Literal["16:9", "9:16"] = Field(
        default="9:16",
        description="Aspect ratio of the photo. Must be either '16:9' (landscape) or '9:16' (portrait).",
    )
    caption: str | None = Field(
        default=None, description="Optional telegram caption to add to the photo."
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="Optional message ID to reply to. Should be provided if you want to send it as a reply.",
    )


class ActionSendPicture(BaseModel):
    type: Literal["send_picture"]
    prompt: str = Field(
        description=(
            "Detailed prompt in english for another LLM to create an image. "
            "Use this for drawings, objects, landscapes, or non-selfie photos. "
            "Do not mention reference photos."
        )
    )
    aspect_ratio: Literal["16:9", "9:16"] = Field(
        default="9:16", description="Aspect ratio of the image. Must be either '16:9' or '9:16'."
    )
    caption: str | None = Field(
        default=None, description="Optional telegram caption to add to the image."
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="Optional message ID to reply to. Should be provided if you want to send it as a reply.",
    )


class ActionSendMyVideoNote(BaseModel):
    type: Literal["send_my_video_note"]
    prompt: str = Field(
        description=(
            "Detailed english prompt for an 8-second video. "
            "Reference photos are used automatically for consistent appearance. "
            "Include camera framing, actions, setting. "
            "MUST describe the character speaking/mouthing the words from 'speech' field."
        )
    )
    speech: str = Field(
        description=(
            "The exact Russian text that the character will say in the video (lip-sync). "
            "Should be short enough for ~5 seconds of speech (roughly 10-15 words max). "
            "This text will be spoken with AI voice in the video."
        )
    )
    reply_to_message_id: int | None = Field(
        default=None,
        description="Optional message ID to reply to. Should be provided if you want to send it as a reply in Telegram UI.",
    )


class ActionScheduleTask(BaseModel):
    type: Literal["schedule_task"]
    scheduled_at: datetime = Field(
        description="Exact date and time when to execute the task (ISO 8601 with timezone, e.g. 2025-10-13T18:30:00+03:00)."
    )
    prompt: str = Field(
        description="What you want to write/do at that time. For example: 'Напиши как прошел день у повышения' or 'Спроси что делает'"
    )
    description: str | None = Field(
        default=None, description="Optional internal note about this task for debugging."
    )


class ActionUpdateLocation(BaseModel):
    type: Literal["update_location"]
    location: str = Field(
        description="User's city or location (e.g., 'Москва', 'Санкт-Петербург', 'Нью-Йорк')"
    )
    timezone: str = Field(
        description="Timezone string (e.g., 'Europe/Moscow', 'America/New_York', 'Asia/Tokyo'). You must infer it from the location."
    )


class ActionTypoCorrection(BaseModel):
    type: Literal["typo_correction"]
    correction: str = Field(
        description="Short correction message like '*опечатка' or '*имела в виду X'. Used after a previous message with a typo."
    )


class ActionReadWithoutReply(BaseModel):
    type: Literal["read_without_reply"]
    reason: str = Field(
        description="Internal reason why not replying now (e.g., 'busy', 'thinking', 'nothing to add'). Will mark message as read but delay response."
    )
    follow_up_minutes: int = Field(
        default=2, description="Minutes until a follow-up message. 0 means no follow-up planned."
    )


class ActionCooldown(BaseModel):
    type: Literal["cooldown"]
    duration_minutes: int = Field(
        description="How long to mute the user (in minutes). Use a very large number to simulate a block."
    )
    reason: str | None = Field(
        default=None,
        description="Optional internal reason for the cooldown.",
    )


class ActionSetPreference(BaseModel):
    type: Literal["set_preference"]
    key: str = Field(description="Preference key, e.g. 'skip_location'")
    value: str = Field(description="Preference value as string, e.g. 'true'")


class ActionForwardOldMessage(BaseModel):
    type: Literal["forward_old_message"]
    context: str = Field(
        description="Brief context like 'кстати, про это...' to add before referring back to an old topic"
    )
    reference_topic: str = Field(description="What old topic/message you're referring back to")


Action = (
    ActionAnswerText
    | ActionAnswerVoice
    | ActionReaction
    | ActionWait
    | ActionDeleteLastMessage
    | ActionEditLastMessage
    | ActionSendMyPhoto
    | ActionSendPicture
    | ActionSendMyVideoNote
    | ActionScheduleTask
    | ActionUpdateLocation
    | ActionTypoCorrection
    | ActionReadWithoutReply
    | ActionCooldown
    | ActionSetPreference
    | ActionForwardOldMessage
)


RESPONSE_DESCRIPTION = (
    "List of actions to perform. In most cases, it should be just one action. "
    "But note, that you can send several text messages in a row (especially when you want to write a long text). "
    "You can divide the response into several parts with wait actions. "
    "You can also send photos using the photo from specific user message (on request only). "
    "You can generate a selfie photo with send_my_photo or a non-selfie image with send_picture. "
    "You can generate video notes (кружочки) using send_my_video_note when user asks for video/кружочек. "
    "You can also send voice messages using audio generation when it makes sense."
    "You can also use cooldown to mute a user for a while when needed."
    "You can store user preferences with set_preference."
)


class Response(BaseModel):
    type: Literal["return_response"]
    actions: list[Action] = Field(description=RESPONSE_DESCRIPTION)


class ToolGoogleSearch(BaseModel):
    type: Literal["google_search"]
    query: str = Field(description="Query to search for. At most 100 characters.")


class ToolPersonaRules(BaseModel):
    type: Literal["persona_rules"]


class ToolStyleRules(BaseModel):
    type: Literal["style_rules"]


class ToolSafetyRules(BaseModel):
    type: Literal["safety_rules"]


class ToolUserContext(BaseModel):
    type: Literal["user_context"]


class ToolMessageSearch(BaseModel):
    type: Literal["message_search"]
    query: str = Field(description="Search query (case-insensitive).")
    limit: int = Field(default=5, description="Max number of messages to return.")
    role: Literal["user", "assistant", "any"] = Field(
        default="any", description="Filter by message role."
    )


class ToolMemorySnapshot(BaseModel):
    type: Literal["memory_snapshot"]
    max_episodes: int = Field(default=3, description="How many recent episodes to return.")
    max_memories: int = Field(default=5, description="How many recent memories to return.")


class ToolMemoryWrite(BaseModel):
    type: Literal["memory_write"]
    title: str = Field(description="Short memory title.")
    note: str | None = Field(default=None, description="Short detail about the memory.")
    place: str | None = Field(default=None, description="Place, if known.")
    people: list[str] = Field(default_factory=list, description="People involved.")
    mood: str | None = Field(default=None, description="Mood label, if relevant.")
    goal: str | None = Field(default=None, description="Goal/intent, if relevant.")


class ToolProfileUpdateItem(BaseModel):
    key: str
    value: str


class ToolProfileWrite(BaseModel):
    type: Literal["profile_write"]
    updates: list[ToolProfileUpdateItem] = Field(
        description="List of {key,value} pairs to merge into the user profile."
    )
    mode: Literal["merge", "replace"] = Field(
        default="merge",
        description="Merge updates or replace entire profile.",
    )


class ToolToolsList(BaseModel):
    type: Literal["tools_list"]


Tool = (
    ToolGoogleSearch
    | ToolPersonaRules
    | ToolStyleRules
    | ToolSafetyRules
    | ToolUserContext
    | ToolMessageSearch
    | ToolMemorySnapshot
    | ToolMemoryWrite
    | ToolProfileWrite
    | ToolToolsList
)


class ToolResponse(BaseModel):
    type: Literal["call_tool"]
    tools: list[Tool] = Field(
        description=(
            "List of tools to call in parallel. "
            "You will get the results of the tool calls in the next response step."
        )
    )


class ResponseStep(BaseModel):
    response: Response | ToolResponse = Field(
        description="Response with actions to perform in order to produce visible results for user. Or tools calls if you need to call tools before providing response. If you return tools calls, you will be given the results of tools calls and next response step will be executed with better context. You can call multiple tools at once. But be careful, tools calls increase the response time, so, not overuse them."
    )
