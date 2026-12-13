"""Storage abstraction for persisted document files.

This module defines the implementation-independent contract used by the
documents domain to store and read physical files. It deliberately imports
nothing from FastAPI, SQLAlchemy or other ResearchOS modules, so any backend
(local filesystem first, object storage later) can replace the current one
without touching application logic.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from typing import BinaryIO

# SHA-256 digests are exactly 64 hexadecimal characters. Both cases are
# accepted from callers; keys are always derived from the lowercase form.
_CHECKSUM_PATTERN = re.compile(r"[0-9a-fA-F]{64}")

# Content-addressed key format. The ``.pdf`` suffix is fixed because Sprint 2
# stores PDF documents only; original filenames never contribute to paths.
STORAGE_KEY_TEMPLATE = "sha256/{prefix}/{checksum}.pdf"


class StorageError(Exception):
    """Base class for all storage backend errors."""


class InvalidChecksumError(StorageError):
    """Raised when a checksum is not a valid 64-character hex digest."""


class ChecksumMismatchError(StorageError):
    """Raised when streamed content does not match the declared checksum."""


class ObjectNotFoundError(StorageError):
    """Raised when a requested stored object does not exist."""


def validate_checksum(checksum: str) -> str:
    """Return the normalized lowercase digest or raise ``InvalidChecksumError``.

    Validation happens before any filesystem access. Because only hexadecimal
    characters survive validation, malformed input (``..``, absolute paths,
    separators) can never influence a physical path.
    """
    if not isinstance(checksum, str) or _CHECKSUM_PATTERN.fullmatch(checksum) is None:
        raise InvalidChecksumError("checksum must be exactly 64 hexadecimal characters")
    return checksum.lower()


def build_storage_key(checksum: str) -> str:
    """Derive the deterministic content-addressed storage key for *checksum*.

    The key format is ``sha256/<first-two-hex>/<sha256>.pdf``: the same
    checksum always maps to exactly one key, so identical files shared by
    multiple document records reference a single physical object.
    """
    normalized = validate_checksum(checksum)
    return STORAGE_KEY_TEMPLATE.format(prefix=normalized[:2], checksum=normalized)


class StorageAdapter(ABC):
    """Abstract contract for content-addressed document storage.

    All methods accept a raw SHA-256 checksum and derive the physical key
    internally; arbitrary caller-supplied paths or keys are never accepted,
    which eliminates path traversal by construction.
    """

    @abstractmethod
    def save(self, checksum: str, content: BinaryIO) -> str:
        """Persist *content* under the key derived from *checksum*.

        The stream is consumed in bounded chunks; the adapter hashes what it
        writes and verifies it against *checksum* before publishing the
        object. Saving an already existing object is idempotent, but only
        after the stored object's actual checksum has been verified; a
        corrupted existing object raises instead of being silently accepted
        or overwritten.

        Returns:
            The deterministic storage key of the stored object.

        Raises:
            InvalidChecksumError: if *checksum* is not a valid digest.
            ChecksumMismatchError: if the streamed content hashes differently.
        """
        ...  # pragma: no cover - abstract interface

    @abstractmethod
    def open_read(self, checksum: str) -> BinaryIO:
        """Open the stored object for reading as a binary stream.

        Raises:
            InvalidChecksumError: if *checksum* is not a valid digest.
            ObjectNotFoundError: if no object exists for *checksum*.
        """
        ...  # pragma: no cover - abstract interface

    @abstractmethod
    def exists(self, checksum: str) -> bool:
        """Return whether an object exists for *checksum*.

        Raises:
            InvalidChecksumError: if *checksum* is not a valid digest.
        """
        ...  # pragma: no cover - abstract interface
