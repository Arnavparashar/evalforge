from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = Field(
        description="SQLAlchemy async URL, e.g. postgresql+asyncpg://user:pass@host:5432/db"
    )
    redis_url: str = Field(description="Redis URL used by the arq queue, e.g. redis://redis:6379/0")
    log_level: str = "INFO"
    environment: str = "dev"

    # LLM judge: any OpenAI-compatible endpoint; defaults to Gemini's free tier.
    judge_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    judge_model: str = "gemini-3.5-flash-lite"
    judge_rpm: float = Field(default=12.0, gt=0, description="client-side request limit")
    gemini_api_key: SecretStr | None = None

    # Experiments: request-rate budget per LLM provider, `host/model` or `host` -> requests/min.
    # Groq's free tier limits tokens/minute per model (8k for gpt-oss-20b, 6k for allam-2-7b);
    # at ~750 tokens per RAG call that's about 10 and 8 requests/minute.
    provider_rpm: dict[str, float] = {
        "api.groq.com/openai/gpt-oss-20b": 9.0,
        "api.groq.com/allam-2-7b": 7.0,
        "api.groq.com": 20.0,
    }

    @field_validator("gemini_api_key", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        # A stray space after `=` in .env would otherwise end up in the Authorization header.
        return v.strip() or None if isinstance(v, str) else v


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
