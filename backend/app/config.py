# Settings: read from environment variables and the .env file at the repo root.

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


# Every setting the app uses, with its default. Names match .env (DATABASE_URL -> database_url).
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    database_url: str
    jwt_secret: str = Field(min_length=32)
    jwt_ttl_minutes: int = 24 * 60

    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str = "qwen3:4b"
    llm_api_key: str = "ollama"
    llm_fallback_models: str = ""  # comma-separated backups used when LLM_MODEL's daily quota is used up

    eval_token_enabled: bool = True
    google_client_id: str | None = None  # Google sign-in (OAuth client id); unset = the Google button is hidden
    sim_speed: float = Field(default=1.0, gt=0)
    sim_interval_seconds: float = Field(default=2.0, gt=0)
    enforce_hours: bool = True
    preview_ttl_seconds: int = 300
    max_delivery_km: float = 15.0

    # Agent worker pool: how many chats run the LLM at once, queue size, cleanup, per-user cap.
    agent_workers: int = Field(default=2, ge=1, le=64)
    agent_queue_max: int = Field(default=50, ge=1)
    agent_idle_seconds: float = Field(default=900, gt=0)
    agent_max_sessions: int = Field(default=200, ge=1)
    agent_max_conversations_per_user: int = Field(default=3, ge=1)
    agent_turn_timeout_seconds: float = Field(default=600, gt=0)

    log_level: str = "INFO"  # DEBUG shows more (each model call); WARNING shows only problems

    # Keep-alive for free hosting plans that sleep when idle (see keep_alive.py). Render sets
    # RENDER_EXTERNAL_URL itself; KEEP_ALIVE_URL overrides it. Neither set = keep-alive off.
    keep_alive_url: str | None = None
    render_external_url: str | None = None
    keep_alive_minutes: float = Field(default=10, gt=0)

    # Time-and-weather suggestions (suggestions.py): weather from Open-Meteo, cached per city.
    weather_enabled: bool = True
    weather_cache_minutes: float = Field(default=30, gt=0)

    self_url: str = "http://127.0.0.1:8000"
    data_dir: Path = REPO_ROOT / "data"
    web_dist_dir: Path = REPO_ROOT / "web" / "dist"  # the built React app, served at /app


_settings: Settings | None = None


# Install the settings this process runs with (create_app calls this; tests pass their own).
def configure(new_settings: Settings) -> None:
    global _settings
    _settings = new_settings


# The current settings. Loaded from .env the first time if nobody configured them.
def settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
