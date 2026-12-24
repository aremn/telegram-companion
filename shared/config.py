from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()


class Config(BaseSettings):
    # Otherwise an error about one setting prints the values of all, keys and tokens included.
    model_config = SettingsConfigDict(hide_input_in_errors=True)

    bot_token: str = Field(..., validation_alias="TELEGRAM_BOT_TOKEN")
    bot_token_male: str | None = Field(None, validation_alias="TELEGRAM_BOT_TOKEN_MALE")
    database_url: str = Field(..., validation_alias="DB_URL")
    other_bot_db_url: str | None = Field(None, validation_alias="OTHER_BOT_DB_URL")
    gemini_api_key: str
    media_dir: str = Field("var/media", validation_alias="MEDIA_DIR")
    admin_password: str | None = Field(None, validation_alias="ADMIN_PASSWORD")
    persona_variant: str = Field("female", validation_alias="BOT_PERSONA_VARIANT")
    admin_telegram_ids: list[int] = Field([], validation_alias="ADMIN_TELEGRAM_IDS")
    self_chat_mode: bool = Field(False, validation_alias="BOT_SELF_CHAT_MODE")
    self_chat_partner_bot_id: int | None = Field(None, validation_alias="SELF_CHAT_PARTNER_BOT_ID")
    reference_photos_dir: str | None = Field(
        default=None,
        validation_alias="REFERENCE_PHOTOS_DIR",
    )
    reference_photos_limit: int = Field(
        default=0,
        validation_alias="REFERENCE_PHOTOS_LIMIT",
        ge=0,
    )

    @property
    def active_bot_token(self) -> str:
        variant = (self.persona_variant or "female").strip().lower()
        if variant in {"male", "man", "m"} and self.bot_token_male:
            return self.bot_token_male
        return self.bot_token


config = Config()
