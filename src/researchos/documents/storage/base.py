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

# Fixed allowlist of physical file extensions a stored object may carry.
# The suffix only describes the already-verified content format: callers must
# derive it from verified content (magic bytes / decoded header), never from
# user-supplied or PDF-supplied names. Because only these three literal
# strings survive validation, arbitrary strings (paths, separators, ``..``)
# can never influence a physical path.
SUPPORTED_EXTENSIONS: tuple[str, ...] = ("pdf", "png", "jpeg")

# Backward-compatible default: every pre-existing call site stores PDFs and
# keeps producing/reading ``.pdf`` keys unchanged.
DEFAULT_EXTENSION = "pdf"

# Content-addressed key format. The suffix is always an allowlisted
# extension; original filenames and PDF image resource names never
# contribute to paths. The same checksum stored under the *same* extension
# always maps to exactly one key; callers must pass the extension of the
# verified content format so identical bytes never land under two keys.
STORAGE_KEY_TEMPLATE = "sha256/{prefix}/{checksum}.{extension}"


class StorageError(Exception):
    """Base class for all storage backend errors."""


class InvalidChecksumError(StorageError):
    """Raised when a checksum is not a valid 64-character hex digest."""


class InvalidExtensionError(StorageError):
    """Raised when an extension is not in the fixed support allowlist."""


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


def validate_extension(extension: str) -> str:
    """Return the normalized lowercase extension or raise ``InvalidExtensionError``.

    The extension is matched against the fixed ``SUPPORTED_EXTENSIONS``
    allowlist (case-insensitively). Nothing outside the allowlist — including
    path separators and traversal fragments — can pass validation, so keys
    remain derived exclusively from validated digests plus a whitelisted
    suffix.
    """
    if not isinstance(extension, str):
        raise InvalidExtensionError("extension must be a string")
    normalized = extension.lower()
    if normalized not in SUPPORTED_EXTENSIONS:
        raise InvalidExtensionError(f"extension must be one of: {', '.join(SUPPORTED_EXTENSIONS)}")
    return normalized


def build_storage_key(checksum: str, extension: str = DEFAULT_EXTENSION) -> str:
    """Derive the deterministic content-addressed storage key for *checksum*.

    The key format is ``sha256/<first-two-hex>/<sha256>.<extension>``: the
    same checksum and extension always map to exactly one key, so identical
    files shared by multiple records reference a single physical object.
    Omitting *extension* keeps the historical ``.pdf`` behavior, which is why
    every existing PDF call site remains byte-for-byte compatible.

    The adapter cannot verify that *extension* matches the actual content
    format; callers must derive it from verified content (magic bytes or a
    decoded header), never from untrusted metadata, so one checksum maps to
    one canonical extension per actual format.
    """
    normalized = validate_checksum(checksum)
    validated_extension = validate_extension(extension)
    return STORAGE_KEY_TEMPLATE.format(
        prefix=normalized[:2], checksum=normalized, extension=validated_extension
    )


class StorageAdapter(ABC):
    """Abstract contract for content-addressed document storage.

    All methods accept a raw SHA-256 checksum and derive the physical key
    internally; arbitrary caller-supplied paths or keys are never accepted,
    which eliminates path traversal by construction. The optional keyword-only
    *extension* parameter selects the physical suffix from a fixed allowlist
    and defaults to ``pdf``, so every pre-existing call site keeps working
    unchanged.
    """

    @abstractmethod
    def save(self, checksum: str, content: BinaryIO, *, extension: str = DEFAULT_EXTENSION) -> str:
        """Persist *content* under the key derived from *checksum*.

        The stream is consumed in bounded chunks; the adapter hashes what it
        writes and verifies it against *checksum* before publishing the
        object. Saving an already existing object is idempotent, but only
        after the stored object's actual checksum has been verified; a
        corrupted existing object raises instead of being silently accepted
        or overwritten.

        *extension* must reflect the verified content format of *content*
        (e.g. ``png`` for a PNG payload); it is validated against the fixed
        allowlist and never used beyond the key suffix.

        Returns:
            The deterministic storage key of the stored object.

        Raises:
            InvalidChecksumError: if *checksum* is not a valid digest.
            InvalidExtensionError: if *extension* is not allowlisted.
            ChecksumMismatchError: if the streamed content hashes differently.
        """
        ...  # pragma: no cover - abstract interface

    @abstractmethod
    def open_read(self, checksum: str, *, extension: str = DEFAULT_EXTENSION) -> BinaryIO:
        """Open the stored object for reading as a binary stream.

        Raises:
            InvalidChecksumError: if *checksum* is not a valid digest.
            InvalidExtensionError: if *extension* is not allowlisted.
            ObjectNotFoundError: if no object exists for *checksum* under the
                requested extension.
        """
        ...  # pragma: no cover - abstract interface

    @abstractmethod
    def exists(self, checksum: str, *, extension: str = DEFAULT_EXTENSION) -> bool:
        """Return whether an object exists for *checksum*.

        Raises:
            InvalidChecksumError: if *checksum* is not a valid digest.
            InvalidExtensionError: if *extension* is not allowlisted.
        """
        ...  # pragma: no cover - abstract interface
