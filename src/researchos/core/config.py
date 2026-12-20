from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    app_name: str = "researchos"
    app_env: str = "development"
    debug: bool = False
    # Network binding (Task 07.5-E1 desktop supervisor). Defaults preserve
    # the historical development behaviour (0.0.0.0:8000); the desktop
    # supervisor injects ROS_HOST=127.0.0.1 and an ephemeral ROS_PORT so the
    # packaged backend never listens on a non-loopback interface.
    ros_host: str = "0.0.0.0"
    ros_port: int = Field(default=8000, ge=1, le=65535)
    # Optional per-run API token (ROS_API_TOKEN). When set, every /api/v1
    # request must carry a matching X-ROS-Token header; /health endpoints
    # stay open for readiness probing. SecretStr keeps the value out of
    # repr()/logs. Unset (default) preserves the historical no-auth behaviour.
    api_token: Optional[SecretStr] = Field(
        default=None,
        validation_alias=AliasChoices("ROS_API_TOKEN", "API_TOKEN"),
    )
    # Optional extra CORS origin (e.g. http://tauri.localhost) for packaged
    # desktop builds. CORS is not an authentication mechanism; it only keeps
    # browser-based cross-origin callers away. Default: no extra origins.
    cors_origin: Optional[str] = None
    # Optional shutdown signal file (ROS_SHUTDOWN_FILE). When set, a watcher
    # task asks the running uvicorn server to exit gracefully once the file
    # appears, so the desktop supervisor can trigger a clean shutdown without
    # a new API endpoint. Unset (default) disables the watcher entirely.
    shutdown_file: Optional[Path] = Field(
        default=None,
        validation_alias=AliasChoices("ROS_SHUTDOWN_FILE", "SHUTDOWN_FILE"),
    )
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
    # Translation provider (Task 06.3): remote OpenAI-compatible chat
    # completions endpoint. Base URL and model are required for the provider
    # to work; the API key is optional because local OpenAI-compatible
    # servers may not require authentication. These are runtime-only values
    # (design contract §8.2.1): never persisted, never logged, never part of
    # any hash.
    translation_provider_base_url: str | None = None
    translation_provider_api_key: str | None = None
    translation_provider_model: str | None = None
    translation_provider_timeout_seconds: float = Field(default=60.0, gt=0)
    # Translation worker (Task 06.6): persistent PostgreSQL-backed worker
    # processing translation runs sequentially. Disabled by default with the
    # same default-off posture as WORKER_ENABLED.
    translation_worker_enabled: bool = False
    # Seconds between worker polling passes over the ``pending`` queue (also
    # the bounded backoff between automatic retry attempts).
    translation_worker_poll_interval_seconds: float = Field(default=5.0, gt=0)
    # Lifetime of a claimed run's lease; renewed by the heartbeat.
    translation_worker_lease_duration_seconds: float = Field(default=60.0, gt=0)
    # Lease renewal interval; must be smaller than the lease duration so a
    # single slow heartbeat cannot turn into an unwanted recovery.
    translation_worker_heartbeat_interval_seconds: float = Field(default=20.0, gt=0)
    # Maximum automatic attempts per run (claim-based retries).
    translation_worker_max_attempts: int = Field(default=3, ge=1)
    # Graceful shutdown: seconds an active attempt may keep running after the
    # worker stops polling before it is cancelled (its claim is then released
    # immediately instead of waiting for lease expiry).
    translation_worker_drain_timeout_seconds: float = Field(default=30.0, gt=0)
    # Local translation provider (Task T3): Qwen3-1.7B Q8_0 served by a
    # long-lived loopback-only llama-server process. Disabled by default —
    # the model is never loaded without this explicit opt-in. When enabled,
    # the weights and the llama-server executable must be user-provided
    # paths: weights are never downloaded by the application and never live
    # inside the install directory. The host is loopback-only by design.
    local_translation_enabled: bool = False
    local_translation_server_path: Path | None = None
    local_translation_model_path: Path | None = None
    local_translation_host: str = "127.0.0.1"
    local_translation_port: int = Field(default=8765, ge=1, le=65535)
    # Prompt context window for the local server (tokens). 4096 fits the
    # measured segment sizes of the T2 benchmark corpus with headroom.
    local_translation_context_size: int = Field(default=4096, ge=512)
    # Per-segment request timeout: T2 measured 33-57 s per fragment with a
    # 245 s stress outlier on a slower runtime; the default is generous.
    local_translation_request_timeout_seconds: float = Field(default=900.0, gt=0)
    # Readiness budget for the server process to load the model and answer
    # /health after spawn (cold-disk load of a ~1.8 GB GGUF can be slow).
    local_translation_readiness_timeout_seconds: float = Field(default=300.0, gt=0)
    # Visual Assets embedded raster extraction limits (Task 07.4-V2). These
    # bounds are frozen into every run's engine_params snapshot, so a stored
    # run always records the exact limits its assets were produced under.
    # Conservative defaults for a 16 GB RAM machine without a GPU.
    visual_max_source_image_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    visual_max_image_side_px: int = Field(default=4096, gt=0)
    visual_max_image_pixels: int = Field(default=40_000_000, gt=0)
    visual_max_normalized_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    visual_max_assets_per_run: int = Field(default=500, gt=0)
    # Visual Assets geometric region detection and rendering limits
    # (Task 07.4-V3). Frozen into every region run's engine_params snapshot.
    # Every detection threshold and rendering bound is configurable here;
    # no threshold is hardcoded inside the detector or renderer.
    # Maximum number of pages analyzed in one region run.
    visual_region_max_pages: int = Field(default=200, ge=1)
    # Maximum geometric objects (rects/lines/curves/images) analyzed per page.
    visual_region_max_objects_per_page: int = Field(default=1500, ge=1)
    # Maximum detected region candidates kept per page and per run.
    visual_region_max_candidates_per_page: int = Field(default=20, ge=1)
    visual_region_max_candidates_per_run: int = Field(default=200, ge=1)
    # Minimum region area (PDF points squared) and maximum region area as a
    # fraction of the visible page area.
    visual_region_min_area_pt2: float = Field(default=900.0, gt=0)
    visual_region_max_area_fraction: float = Field(default=0.85, gt=0, le=1)
    # Clustering gap: objects within this distance are grouped together.
    visual_region_cluster_gap_pt: float = Field(default=6.0, gt=0)
    # Chars-coverage ratio above which a candidate is treated as a text block.
    visual_region_text_dominance_threshold: float = Field(default=0.35, gt=0, le=1)
    # Overlap ratio above which a candidate is a duplicate of a kept one.
    visual_region_overlap_threshold: float = Field(default=0.6, gt=0, le=1)
    # Thin-object detection: a line/thin rect spanning this fraction of the
    # page with a thickness at most this many points is page decoration.
    visual_region_rule_thickness_pt: float = Field(default=2.0, gt=0)
    visual_region_rule_span_fraction: float = Field(default=0.9, gt=0, le=1)
    # Rendering: DPI used for region crops and the hard DPI ceiling.
    visual_region_render_dpi: int = Field(default=150, ge=1)
    visual_region_max_dpi: int = Field(default=300, ge=1)
    # Output bounds for rendered region PNGs.
    visual_region_max_side_px: int = Field(default=4096, ge=1)
    visual_region_max_pixels: int = Field(default=40_000_000, ge=1)
    visual_region_max_png_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    # Visual Assets worker (Task 07.4-V6): persistent PostgreSQL-backed
    # worker processing visual extraction runs. Disabled by default with the
    # same default-off posture as WORKER_ENABLED/TRANSLATION_WORKER_ENABLED.
    visual_worker_enabled: bool = False
    # Seconds between worker polling passes over the ``pending`` queue (also
    # the bounded backoff between automatic retry attempts).
    visual_worker_poll_interval_seconds: float = Field(default=5.0, gt=0)
    # Maximum number of simultaneously running visual extraction attempts.
    # The default of 1 serializes runs, keeping native PDFium/Pillow work
    # single-threaded per process (PDFium is documented as not thread-safe).
    visual_worker_max_concurrency: int = Field(default=1, ge=1)
    # Lifetime of a claimed run's lease; renewed by the heartbeat.
    visual_worker_lease_duration_seconds: float = Field(default=60.0, gt=0)
    # Lease renewal interval; must be smaller than the lease duration so a
    # single slow heartbeat cannot turn into an unwanted recovery.
    visual_worker_heartbeat_interval_seconds: float = Field(default=20.0, gt=0)
    # Maximum automatic attempts per run (claim-based retries).
    visual_worker_max_attempts: int = Field(default=3, ge=1)
    # Graceful shutdown: seconds an active attempt may keep running after the
    # worker stops polling before it is cancelled (its claim is then released
    # immediately instead of waiting for lease expiry).
    visual_worker_drain_timeout_seconds: float = Field(default=30.0, gt=0)

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }

    @model_validator(mode="after")
    def _validate_translation_worker_intervals(self) -> "Settings":
        """The heartbeat must renew the lease well before it expires (§11.4.2)."""
        if (
            self.translation_worker_heartbeat_interval_seconds
            >= self.translation_worker_lease_duration_seconds
        ):
            raise ValueError(
                "TRANSLATION_WORKER_HEARTBEAT_INTERVAL_SECONDS must be smaller "
                "than TRANSLATION_WORKER_LEASE_DURATION_SECONDS"
            )
        return self

    @model_validator(mode="after")
    def _validate_local_translation_settings(self) -> "Settings":
        """Local model server is loopback-only and needs explicit paths."""
        if self.local_translation_host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("LOCAL_TRANSLATION_HOST must be a loopback address")
        if self.local_translation_enabled:
            if self.local_translation_server_path is None:
                raise ValueError(
                    "LOCAL_TRANSLATION_SERVER_PATH is required when local translation is enabled"
                )
            if self.local_translation_model_path is None:
                raise ValueError(
                    "LOCAL_TRANSLATION_MODEL_PATH is required when local translation is enabled"
                )
            if not self.local_translation_server_path.is_file():
                raise ValueError("LOCAL_TRANSLATION_SERVER_PATH is not an existing file")
            if not self.local_translation_model_path.is_file():
                raise ValueError("LOCAL_TRANSLATION_MODEL_PATH is not an existing file")
        return self

    @model_validator(mode="after")
    def _validate_visual_worker_intervals(self) -> "Settings":
        """The visual worker heartbeat must renew the lease well before expiry."""
        if (
            self.visual_worker_heartbeat_interval_seconds
            >= self.visual_worker_lease_duration_seconds
        ):
            raise ValueError(
                "VISUAL_WORKER_HEARTBEAT_INTERVAL_SECONDS must be smaller "
                "than VISUAL_WORKER_LEASE_DURATION_SECONDS"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
