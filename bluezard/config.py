"""Application configuration via environment variables / .env file."""

from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BLUEZARD_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = Field(default="127.0.0.1", description="Bind host")
    port: int = Field(default=8088, description="Bind port")
    debug: bool = Field(default=False, description="Enable debug mode")
    log_level: str = Field(default="INFO", description="Logging level")

    # Optional token-based auth (disabled when empty/None)
    token: str | None = Field(default=None, description="Auth token for remote access")

    @field_validator("token", mode="before")
    @classmethod
    def empty_token_is_none(cls, v: object) -> object:
        return None if v == "" else v

    # When True, bypass localhost-only auth exemption and enforce token everywhere.
    require_token: bool = Field(default=False, description="Require auth even for localhost")

    # Bluetooth adapter
    bluez_adapter: str = Field(default="hci0", description="HCI adapter name")

    # Default ALSA output PCM device for A2DP (used by bluealsa-aplay)
    default_pcm: str = Field(default="", description="Default ALSA PCM device (e.g. plughw:C20,0)")

    # Writable runtime state directory. UI-managed settings are stored here, not in .env.
    state_dir: str = Field(default="/var/lib/bluezard", description="Writable state directory")

    # When True, pause all other A2DP devices when a new one starts streaming
    exclusive_sink: bool = Field(default=True, description="Exclusive sink mode — only one source plays at a time")

    # Player lifecycle mode:
    #   connected    — run bluealsa-aplay only while the device is connected
    #   always_ready — keep one bluealsa-aplay process per trusted A2DP device
    player_mode: Literal["connected", "always_ready"] = Field(
        default="connected",
        description="When to run per-device bluealsa-aplay processes",
    )


settings = Settings()
