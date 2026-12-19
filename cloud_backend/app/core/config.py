"""Application settings — all config via environment variables."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "netsync-cloud"
    debug: bool = False

    # Supabase
    supabase_url: str = ""                      # https://<project>.supabase.co
    supabase_service_role_key: str = ""         # server-side only, never in agent
    supabase_jwt_secret: str = ""               # legacy HS256 projects

    # JWT verification: "auto" tries JWKS first when no secret is set
    jwt_audience: str = "authenticated"
    jwt_algorithms: list[str] = ["HS256", "ES256"]

    # CORS — browser origins allowed to call this API
    cors_origins: list[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

    # Device registry backend: "memory" (dev/test) or "supabase" (prod)
    device_store: str = "memory"

    # Staged web sends (phone↔phone) — server-side temp file storage
    staged_dir: str = "staged"
    web_send_ttl_days: int = 7
    web_send_max_mb: int = 500        # per-send size cap; 0 = unlimited

    # AI (Phase 5)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    # tiny.pictures-shrinking — optional; agents fall back to local
    # Pillow compression when unset (ai.devs/keys → api.tinify.com/key)
    tinify_api_key: str = ""


settings = Settings()
