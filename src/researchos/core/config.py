from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field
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
    # Persistent PostgreSQL-backed processing worker. Disabled by default so
    # API tests and development instances never start background work
    # accidentally; set WORKER_ENABLED=true in production deployments that
    # should process uploaded documents automatically.
    worker_enabled: bool = False
    # Seconds between worker polling passes over the ``pending`` queue.
    # This is also the bounded backoff between automatic retry attempts:
    # a requeued document is only re-claimed on the next pass.
    worker_poll_interval_seconds: float = Field(default=5.0, gt=0)
    # Maximum number of concurrently processing documents per worker.
    worker_max_concurrency: int = Field(default=2, ge=1)
    # Lifetime of a claimed attempt's lease. An attempt renews it periodically
    # (every third of the duration); an unexpired lease is never recovered.
    worker_lease_duration_seconds: float = Field(default=60.0, gt=0)
    # Maximum automatic attempts per document (claim-based retries). The third
    # failure moves the document to ``failed``; no further automatic retries.
    worker_max_attempts: int = Field(default=3, ge=1)
    # Graceful shutdown: seconds an active attempt may keep running after the
    # worker stops polling before it is cancelled (its lease is then released
    # immediately instead of waiting for expiry).
    worker_drain_timeout_seconds: float = Field(default=30.0, gt=0)

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    return Settings()
