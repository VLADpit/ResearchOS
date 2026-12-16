"""Local filesystem implementation of the storage adapter contract."""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path
from typing import BinaryIO, cast

from .base import (
    DEFAULT_EXTENSION,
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

# Verbatim (extended-length) path prefixes Windows resolution can hand back
# during a concurrent-replace race; both must be stripped before comparing a
# resolved candidate against the plain storage root.
_VERBATIM_PREFIX = "\\\\?\\"
_VERBATIM_UNC_PREFIX = "\\\\?\\UNC\\"


def _strip_verbatim_prefix(path: Path) -> Path:
    """Strip a leading Windows verbatim (``\\\\?\\``) prefix from *path*.

    During a concurrent ``os.replace`` race, ``Path.resolve()`` can return the
    verbatim ``\\\\?\\C:\\...`` form of an ordinary path while the storage root
    stays in its plain form; a naive ``is_relative_to`` comparison would then
    falsely report a containment violation. The ``\\\\?\\UNC\\`` variant is
    stripped back to its ``\\\\server\\share`` form. Plain paths pass through.
    """
    text = str(path)
    if text.startswith(_VERBATIM_UNC_PREFIX):
        return Path("\\\\" + text[len(_VERBATIM_UNC_PREFIX) :])
    if text.startswith(_VERBATIM_PREFIX):
        return Path(text[len(_VERBATIM_PREFIX) :])
    return path


class LocalStorageAdapter(StorageAdapter):
    """Content-addressed storage backed by a local directory tree.

    The adapter creates its root directory on initialization (never at module
    import time). Physical files live at
    ``<root>/sha256/<xx>/<digest>.<extension>`` (allowlisted extension,
    ``pdf`` by default) and are published atomically: data is streamed into a
    temporary file in the target directory, hashed on the fly, and only moved
    into place with ``os.replace`` after the computed digest matches the
    declared checksum.
    """

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    @property
    def root(self) -> Path:
        """Return the resolved storage root directory."""
        return self._root

    def save(self, checksum: str, content: BinaryIO, *, extension: str = DEFAULT_EXTENSION) -> str:
        normalized = validate_checksum(checksum)
        # Extension validation happens before any filesystem access; only
        # allowlisted suffixes can reach the physical path.
        key = build_storage_key(normalized, extension)
        target = self._path_for(normalized, extension)
        if target.exists():
            # Idempotent only after verification: an existing file may be
            # corrupted or predate the current storage format, so its actual
            # checksum must match before it counts as a successful save.
            # Verification tolerates the transient lock a concurrent writer's
            # ``os.replace`` places on an identical object (see below).
            if self._verify_integrity_retrying(target, normalized):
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

    def open_read(self, checksum: str, *, extension: str = DEFAULT_EXTENSION) -> BinaryIO:
        path = self._path_for(checksum, extension)
        if not path.is_file():
            raise ObjectNotFoundError(f"no stored object for checksum {checksum}")
        return cast(BinaryIO, path.open("rb"))

    def exists(self, checksum: str, *, extension: str = DEFAULT_EXTENSION) -> bool:
        return self._path_for(checksum, extension).is_file()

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

    def _verify_integrity_retrying(self, path: Path, expected_checksum: str) -> bool:
        """Hash-verify an existing object across transient Windows locks.

        A concurrent writer publishing the identical object can transiently
        lock the target while its ``os.replace`` completes, so a single
        ``PermissionError`` does not mean the object is corrupt: verification
        retries within the same bounded backoff budget used for publication
        races. A completed hash mismatch returns ``False``; if the lock never
        clears, the final attempt's ``PermissionError`` propagates — the
        object is neither silently accepted nor falsely rejected.
        """
        for attempt in range(_RACE_VERIFY_ATTEMPTS - 1):
            try:
                return self._verify_integrity(path, expected_checksum)
            except PermissionError:
                time.sleep(_RACE_VERIFY_BASE_DELAY_SECONDS * (attempt + 1))
        # Final attempt: its PermissionError (if any) propagates to the caller.
        return self._verify_integrity(path, expected_checksum)

    def _verify_after_race(self, target: Path, expected_checksum: str) -> bool:
        """Verify a target published during a concurrent-save race.

        Windows can transiently lock the target while the competing writer's
        ``os.replace`` completes, so verification retries with a bounded
        backoff on ``PermissionError``. When verification cannot be
        completed or fails, the result is ``False`` and the caller must
        propagate the original publication error.
        """
        try:
            return self._verify_integrity_retrying(target, expected_checksum)
        except PermissionError:
            return False

    def _path_for(self, checksum: str, extension: str = DEFAULT_EXTENSION) -> Path:
        """Resolve a checksum to a path inside the storage root.

        Defense in depth: keys are derived exclusively from validated hex
        digests and an allowlisted extension suffix, so traversal is
        impossible by construction; the containment check guards against
        future regressions in key derivation. The
        resolved candidate and the root are both stripped of any Windows
        verbatim prefix before comparison, because ``resolve()`` can hand
        back the ``\\\\?\\`` form of the very same path during a
        concurrent-replace race (which would otherwise look like an escape).
        """
        candidate = _strip_verbatim_prefix(
            (self._root / build_storage_key(checksum, extension)).resolve()
        )
        root = _strip_verbatim_prefix(self._root)
        if not candidate.is_relative_to(root):
            raise InvalidChecksumError("resolved key escapes the storage root")
        return candidate
