from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    app_name: str = "researchos"
    app_env: str = "development"
    debug: bool = False
    database_url: str = "postgresql+asyncpg://localhost/researchos"
    openalex_api_key: Optional[str] = None
    # Root directory for content-addressed document files (STORAGE_ROOT env).
    # No directory is created here; LocalStorageAdapter creates it on init.
    storage_root: Path = Path("data/documents")

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    return Settings()
