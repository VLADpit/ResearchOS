"""Read-only query service for the Visual Assets API (Task 07.4-V6).

Serves the retrieval endpoints (run listing/status, paginated asset listing,
asset metadata, stored content). Every lookup is scoped to
``(document_id, ...)`` inside this service so ownership never leaks through
the API: a run or asset belonging to another document is indistinguishable
from a missing one (``None`` result -> HTTP 404 in the router).

Content reads go through the application-scoped ``StorageAdapter`` in a
worker thread (assets are bounded PNG payloads); a missing physical object is
returned as ``None`` so the router maps it to a stable 404, while other
storage failures propagate to the centralized 503 handler. No extraction,
worker or mutation logic lives here.
"""

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from researchos.documents.repository import DocumentRepository
from researchos.documents.storage import ObjectNotFoundError, StorageAdapter

from .exceptions import VisualDocumentNotFoundError
from .models import VisualAsset, VisualExtractionRun
from .repository import VisualAssetRepository, VisualExtractionRunRepository


class VisualQueryService:
    """Scoped, read-only access to visual runs, assets and stored content."""

    def __init__(self, session: AsyncSession, storage: StorageAdapter) -> None:
        self._session = session
        self._storage = storage
        self._documents = DocumentRepository(session)
        self._runs = VisualExtractionRunRepository(session)
        self._assets = VisualAssetRepository(session)

    async def list_runs_for_document(self, document_id: int) -> list[VisualExtractionRun]:
        """Return all runs of one document, **newest first** (``id`` DESC).

        Deterministic chronological order including historical re-runs.

        Raises:
            VisualDocumentNotFoundError: no document with *document_id*.
        """
        document = await self._documents.get_by_id(document_id)
        if document is None:
            raise VisualDocumentNotFoundError(f"document {document_id} does not exist")
        runs = await self._runs.list_for_document(document_id)
        return list(reversed(runs))

    async def get_run_for_document(
        self, document_id: int, run_id: int
    ) -> VisualExtractionRun | None:
        """Return the run only if it belongs to *document_id*, else ``None``."""
        run = await self._runs.get_by_id(run_id)
        if run is None or run.document_id != document_id:
            return None
        return run

    async def get_assets_page_for_run(
        self, document_id: int, run_id: int, page: int, per_page: int
    ) -> tuple[list[VisualAsset], int] | None:
        """Return one page of a run's assets plus the total, or ``None``.

        Assets arrive in the deterministic reading order of §4.2
        (``page_number`` then ``ordinal`` ascending). ``None`` when the run
        does not exist or belongs to another document.
        """
        run = await self.get_run_for_document(document_id, run_id)
        if run is None:
            return None
        return await self._assets.list_for_run(run_id, page=page, per_page=per_page)

    async def get_asset_for_document(self, document_id: int, asset_id: int) -> VisualAsset | None:
        """Return the asset only if its run belongs to *document_id*, else ``None``."""
        asset = await self._assets.get_asset(asset_id)
        if asset is None:
            return None
        run = await self._runs.get_by_id(asset.run_id)
        if run is None or run.document_id != document_id:
            return None
        return asset

    async def read_asset_content(self, asset: VisualAsset) -> bytes | None:
        """Read the stored object bytes in a worker thread.

        Returns ``None`` when the physical object is missing (stable 404 at
        the router); other storage failures propagate as
        :class:`~researchos.documents.storage.StorageError` (503 handler).
        The physical extension is taken from the persisted storage key and is
        validated by the adapter against the fixed allowlist.
        """
        extension = asset.storage_key.rsplit(".", 1)[-1]

        def _read() -> bytes | None:
            try:
                with self._storage.open_read(asset.content_sha256, extension=extension) as stream:
                    return stream.read()
            except ObjectNotFoundError:
                return None

        return await asyncio.to_thread(_read)


__all__ = ["VisualQueryService"]
