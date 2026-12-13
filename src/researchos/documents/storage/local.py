"""Local filesystem implementation of the storage adapter contract."""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path
from typing import BinaryIO, cast

from .base import (
    ChecksumMismatchError,
    InvalidChecksumError,
    ObjectNotFoundError,
    StorageAdapter,
    build_storage_key,
    validate_checksum,
)

# Bounded read chunks keep memory usage independent of file size.
_CHUNK_SIZE = 64 * 1024

# Windows may transiently lock a target while a competing writer's replace
# completes, so post-race verification is retried with a bounded backoff.
_RACE_VERIFY_ATTEMPTS = 5
_RACE_VERIFY_BASE_DELAY_SECONDS = 0.05


class LocalStorageAdapter(StorageAdapter):
    """Content-addressed storage backed by a local directory tree.

    The adapter creates its root directory on initialization (never at module
    import time). Physical files live at ``<root>/sha256/<xx>/<digest>.pdf``
    and are published atomically: data is streamed into a temporary file in
    the target directory, hashed on the fly, and only moved into place with
    ``os.replace`` after the computed digest matches the declared checksum.
    """

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """Return the resolved storage root directory."""
        return self._root

    def save(self, checksum: str, content: BinaryIO) -> str:
        normalized = validate_checksum(checksum)
        key = build_storage_key(normalized)
        target = self._path_for(normalized)
        if target.exists():
            # Idempotent only after verification: an existing file may be
            # corrupted or predate the current storage format, so its actual
            # checksum must match before it counts as a successful save.
            if self._verify_integrity(target, normalized):
                return key
            raise ChecksumMismatchError(
                "existing stored object does not match its declared checksum"
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{normalized[:2]}-", suffix=".tmp", dir=target.parent
        )
        os.close(fd)
        temp_path = Path(temp_name)
        digest = hashlib.sha256()
        try:
            with temp_path.open("wb") as output:
                while True:
                    chunk = content.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    output.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != normalized:
                raise ChecksumMismatchError("streamed content does not match the declared checksum")
            # Atomic publish; concurrent writers of identical content produce
            # byte-identical files, so last-writer-wins cannot corrupt data.
            try:
                os.replace(temp_path, target)
            except OSError:
                # A concurrent writer may have published the identical object
                # first (Windows raises a sharing violation on such races).
                # Target existence alone is not proof of correct publication:
                # accept the race only when the target verifies against the
                # declared checksum; otherwise the error must propagate.
                if not target.is_file() or not self._verify_after_race(target, normalized):
                    raise
        finally:
            # No-op after a successful replace; removes the temporary file on
            # every error path, including checksum mismatch and stream errors.
            temp_path.unlink(missing_ok=True)
        return key

    def open_read(self, checksum: str) -> BinaryIO:
        path = self._path_for(checksum)
        if not path.is_file():
            raise ObjectNotFoundError(f"no stored object for checksum {checksum}")
        return cast(BinaryIO, path.open("rb"))

    def exists(self, checksum: str) -> bool:
        return self._path_for(checksum).is_file()

    def _verify_integrity(self, path: Path, expected_checksum: str) -> bool:
        """Stream-hash an existing file and compare it with *expected_checksum*.

        The file is read incrementally in bounded chunks, so verification
        never loads the complete object into memory.
        """
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while True:
                chunk = source.read(_CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest() == expected_checksum

    def _verify_after_race(self, target: Path, expected_checksum: str) -> bool:
        """Verify a target published during a concurrent-save race.

        Windows can transiently lock the target while the competing writer's
        ``os.replace`` completes, so verification retries with a bounded
        backoff on ``PermissionError``. When verification cannot be
        completed or fails, the result is ``False`` and the caller must
        propagate the original publication error.
        """
        for attempt in range(_RACE_VERIFY_ATTEMPTS):
            try:
                return self._verify_integrity(target, expected_checksum)
            except PermissionError:
                if attempt + 1 >= _RACE_VERIFY_ATTEMPTS:
                    return False
                time.sleep(_RACE_VERIFY_BASE_DELAY_SECONDS * (attempt + 1))
        return False

    def _path_for(self, checksum: str) -> Path:
        """Resolve a checksum to a path inside the storage root.

        Defense in depth: keys are derived exclusively from validated hex
        digests, so traversal is impossible by construction; the containment
        check guards against future regressions in key derivation.
        """
        candidate = (self._root / build_storage_key(checksum)).resolve()
        if not candidate.is_relative_to(self._root):
            raise InvalidChecksumError("resolved key escapes the storage root")
        return candidate
