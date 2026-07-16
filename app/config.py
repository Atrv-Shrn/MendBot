"""Environment-based configuration (pydantic-settings).

Settings are loaded lazily via :func:`get_settings` so that test modules can be
imported without real secrets present in the environment.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration, sourced from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    # --- GitHub App ---
    GITHUB_APP_ID: str = Field(..., description="Numeric GitHub App ID.")
    # Raw PEM; newlines may be literal or "\n"-escaped. See github_private_key_pem.
    GITHUB_APP_PRIVATE_KEY: str = Field(..., description="App private key (PEM).")
    GITHUB_WEBHOOK_SECRET: str = Field(..., description="Webhook HMAC secret.")
    GITHUB_API_BASE: str = "https://api.github.com"
    BOT_LOGIN: str = "mendbot[bot]"

    # --- Ollama Cloud ---
    OLLAMA_API_KEY: str = Field(..., description="Ollama Cloud API key.")
    OLLAMA_BASE_URL: str = "https://api.ollama.com"
    OLLAMA_MODEL: str = "glm-5.2:cloud"

    # --- Safety caps ---
    MAX_FIX_LINES: int = Field(200, description="Max total fix lines per run.")
    MAX_FIX_SPAN: int = Field(50, description="Max lines a single edit may span.")

    # --- Agent ---
    AGENT_RECURSION_LIMIT: int = 40

    # --- Langfuse (observability + evals) ---
    # All optional. Tracing is OFF unless BOTH keys are present, so leaving these
    # blank makes MendBot behave exactly like a build without Langfuse at all.
    LANGFUSE_PUBLIC_KEY: str = ""
    LANGFUSE_SECRET_KEY: str = ""
    # Where the app reaches Langfuse. In the bundled compose stack the app talks
    # to the langfuse-web container at http://langfuse-web:3000 (overridden there);
    # host-run tooling (evals) uses http://localhost:3000.
    LANGFUSE_HOST: str = "http://localhost:3000"

    @property
    def langfuse_enabled(self) -> bool:
        """True only when both Langfuse keys are set — the tracing on/off switch."""
        return bool(self.LANGFUSE_PUBLIC_KEY and self.LANGFUSE_SECRET_KEY)

    @property
    def github_private_key_pem(self) -> str:
        """The private key with normalized newlines.

        Allows storing the PEM as a single .env line containing literal ``\\n``
        sequences (the common case) *or* with real newlines.
        """
        return self.GITHUB_APP_PRIVATE_KEY.replace("\\n", "\n")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the cached :class:`Settings` singleton.

    Tests that mutate the environment should call ``get_settings.cache_clear()``
    afterwards so the next call re-reads the environment.
    """
    return Settings()  # type: ignore[call-arg]