"""Unit tests for the local document storage adapter.

All tests operate inside pytest's ``tmp_path`` so nothing is ever written to
the real project storage directory, and synthetic bytes are used instead of
real PDF files.
"""

import hashlib
import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from researchos.core.config import Settings
from researchos.documents.storage import (
    ChecksumMismatchError,
    InvalidChecksumError,
    InvalidExtensionError,
    LocalStorageAdapter,
    ObjectNotFoundError,
    build_storage_key,
)

CONTENT = b"synthetic document bytes for storage tests"
CHECKSUM = hashlib.sha256(CONTENT).hexdigest()


def _adapter(tmp_path: Path) -> LocalStorageAdapter:
    """Build an adapter rooted inside the pytest temporary directory."""
    return LocalStorageAdapter(tmp_path / "documents")


def _no_temp_files(adapter: LocalStorageAdapter) -> bool:
    """Return True when no temporary files leaked into the storage root."""
    return not any(adapter.root.rglob("*.tmp"))


def test_save_creates_file_and_returns_key(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    key = adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    assert key == build_storage_key(CHECKSUM)
    assert key == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.pdf"
    assert (adapter.root / key).is_file()


def test_saved_file_is_found_by_exists(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    assert adapter.exists(CHECKSUM) is False
    adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    assert adapter.exists(CHECKSUM) is True


def test_open_read_returns_stream_content(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT


def test_storage_key_is_deterministic(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    # Uppercase digests are accepted and normalize to the lowercase key.
    key = adapter.save(CHECKSUM.upper(), io.BytesIO(CONTENT))
    assert key == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.pdf"
    assert build_storage_key(CHECKSUM.upper()) == build_storage_key(CHECKSUM)
    assert adapter.exists(CHECKSUM) is True


def test_resave_is_idempotent(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    first = adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    second = adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    assert first == second
    assert (adapter.root / first).is_file()
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT


def test_resave_does_not_corrupt_existing_file(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    # Re-saving under an already stored checksum short-circuits: the stored
    # object is never rewritten, even if different bytes are streamed.
    key = adapter.save(CHECKSUM, io.BytesIO(b"different content"))
    assert key == build_storage_key(CHECKSUM)
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT


def test_invalid_checksums_are_rejected(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    bad_checksums = [
        "",
        "a" * 63,
        "a" * 65,
        "g" * 64,
        "../escape",
        "/etc/passwd",
        f"{CHECKSUM}/../x",
        f"{CHECKSUM}\n",
    ]
    for bad in bad_checksums:
        with pytest.raises(InvalidChecksumError):
            adapter.save(bad, io.BytesIO(CONTENT))
        with pytest.raises(InvalidChecksumError):
            adapter.exists(bad)
        with pytest.raises(InvalidChecksumError):
            adapter.open_read(bad)
    # Validation happens before any filesystem access.
    assert list(adapter.root.iterdir()) == []


def test_checksum_mismatch_leaves_no_object(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    declared = "b" * 64
    with pytest.raises(ChecksumMismatchError):
        adapter.save(declared, io.BytesIO(CONTENT))
    assert adapter.exists(declared) is False
    assert _no_temp_files(adapter)


def test_missing_file_raises_object_not_found(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    assert adapter.exists(CHECKSUM) is False
    with pytest.raises(ObjectNotFoundError):
        adapter.open_read(CHECKSUM)


def test_empty_stream_is_stored(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    empty_checksum = hashlib.sha256(b"").hexdigest()
    key = adapter.save(empty_checksum, io.BytesIO(b""))
    assert adapter.exists(empty_checksum) is True
    with adapter.open_read(empty_checksum) as stream:
        assert stream.read() == b""
    assert (adapter.root / key).stat().st_size == 0


def test_large_stream_is_read_in_bounded_chunks(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    payload = b"x" * (16 * 1024 * 1024)
    payload_checksum = hashlib.sha256(payload).hexdigest()

    class CountingStream(io.BytesIO):
        read_count = 0

        def read(self, size: int = -1) -> bytes:
            self.read_count += 1
            return super().read(size)

    stream = CountingStream(payload)
    adapter.save(payload_checksum, stream)

    # 16 MiB with 64 KiB chunks must require many bounded read() calls,
    # proving the adapter never loads the whole payload at once.
    assert stream.read_count > 100
    with adapter.open_read(payload_checksum) as saved:
        assert saved.read() == payload


def test_temp_file_cleanup_on_stream_error(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)

    class FailingStream(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            raise OSError("simulated read failure")

    with pytest.raises(OSError, match="simulated read failure"):
        adapter.save(CHECKSUM, FailingStream())
    assert adapter.exists(CHECKSUM) is False
    assert _no_temp_files(adapter)


def test_concurrent_saves_of_identical_content(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)

    def save_once(_: int) -> str:
        return adapter.save(CHECKSUM, io.BytesIO(CONTENT))

    with ThreadPoolExecutor(max_workers=4) as pool:
        keys = list(pool.map(save_once, range(4)))

    assert len(set(keys)) == 1
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT
    assert _no_temp_files(adapter)


def test_settings_storage_root_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("STORAGE_ROOT", raising=False)
    assert Settings().storage_root == Path("data/documents")


def test_settings_storage_root_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STORAGE_ROOT", "custom/storage")
    settings = Settings()
    assert settings.storage_root == Path("custom/storage")
    # Loading settings must not create directories.
    assert not Path("custom/storage").exists()


def test_corrupted_existing_object_fails_repeated_save(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    path = adapter.root / build_storage_key(CHECKSUM)
    path.write_bytes(b"corrupted content")

    with pytest.raises(ChecksumMismatchError):
        adapter.save(CHECKSUM, io.BytesIO(CONTENT))

    # Corruption is reported, never silently accepted or overwritten.
    assert path.read_bytes() == b"corrupted content"
    assert _no_temp_files(adapter)


def _racing_replace(target: Path, payload: bytes) -> Callable[[object, object], None]:
    """Build an ``os.replace`` stub simulating a competing writer.

    The stub publishes *payload* at *target* mid-race and then raises,
    reproducing the Windows sharing-violation path deterministically.
    """

    def replace(src: object, dst: object) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        raise OSError("simulated sharing violation")

    return replace


def test_publication_error_with_corrupted_target_does_not_succeed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _adapter(tmp_path)
    target = adapter.root / build_storage_key(CHECKSUM)
    monkeypatch.setattr(
        "researchos.documents.storage.local.os.replace",
        _racing_replace(target, b"corrupted content"),
    )

    # Target existence is not proof of correct publication: the corrupted
    # object fails verification, so the error must propagate.
    with pytest.raises(OSError, match="simulated sharing violation"):
        adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    assert _no_temp_files(adapter)


def test_publication_error_with_verified_competing_object_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _adapter(tmp_path)
    target = adapter.root / build_storage_key(CHECKSUM)
    monkeypatch.setattr(
        "researchos.documents.storage.local.os.replace",
        _racing_replace(target, CONTENT),
    )

    # The competing writer published byte-identical, checksum-verified
    # content, so the race is accepted as a successful idempotent save.
    key = adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    assert key == build_storage_key(CHECKSUM)
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT
    assert _no_temp_files(adapter)


# ---------------------------------------------------------------------------
# Allowlisted extension support (Task 07.4-V1, design contract §5 Option 1)
# ---------------------------------------------------------------------------


def test_default_extension_keeps_pdf_key(tmp_path: Path) -> None:
    # Backward compatibility: every call without an extension produces and
    # reads the historical ``.pdf`` key, byte-for-byte as before.
    adapter = _adapter(tmp_path)
    key = adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    assert key == build_storage_key(CHECKSUM) == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.pdf"
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT


def test_png_and_jpeg_keys_use_matching_suffixes(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    png_key = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")
    jpeg_key = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="jpeg")
    assert png_key == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.png"
    assert jpeg_key == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.jpeg"
    # Extension casing is normalized to the allowlisted lowercase form.
    upper_key = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="PNG")
    assert upper_key == png_key


def test_extension_is_case_insensitive_on_read(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")
    with adapter.open_read(CHECKSUM, extension="PNG") as stream:
        assert stream.read() == CONTENT
    assert adapter.exists(CHECKSUM, extension="Png") is True


def test_unknown_extensions_are_rejected(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    for bad in ("exe", "PDFX", "", "jpg", "tiff", "pdf.exe", "png;rm"):
        with pytest.raises(InvalidExtensionError):
            adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension=bad)
        with pytest.raises(InvalidExtensionError):
            adapter.exists(CHECKSUM, extension=bad)
        with pytest.raises(InvalidExtensionError):
            adapter.open_read(CHECKSUM, extension=bad)
    # Validation happens before any filesystem access.
    assert list(adapter.root.iterdir()) == []


def test_path_traversal_via_extension_is_rejected(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    for bad in ("../escape", "../../etc/passwd", "png/../../x", "pdf\\..\\x", "png\n"):
        with pytest.raises(InvalidExtensionError):
            adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension=bad)
    # No traversal fragment produced any file outside the allowlisted keys.
    assert list(adapter.root.iterdir()) == []


def test_objects_with_different_extensions_are_isolated(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    pdf_key = adapter.save(CHECKSUM, io.BytesIO(CONTENT))
    png_key = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")
    assert pdf_key != png_key
    # Each extension reads back its own object; the pdf object is untouched.
    with adapter.open_read(CHECKSUM) as stream:
        assert stream.read() == CONTENT
    with adapter.open_read(CHECKSUM, extension="png") as stream:
        assert stream.read() == CONTENT
    assert adapter.exists(CHECKSUM, extension="jpeg") is False
    with pytest.raises(ObjectNotFoundError):
        adapter.open_read(CHECKSUM, extension="jpeg")


def test_resave_with_same_extension_is_idempotent(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    first = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")
    second = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")
    assert first == second
    with adapter.open_read(CHECKSUM, extension="png") as stream:
        assert stream.read() == CONTENT
    assert _no_temp_files(adapter)


def test_checksum_mismatch_with_extension_leaves_no_object(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    declared = "c" * 64
    with pytest.raises(ChecksumMismatchError):
        adapter.save(declared, io.BytesIO(CONTENT), extension="png")
    assert adapter.exists(declared, extension="png") is False
    assert _no_temp_files(adapter)


def test_corrupted_existing_jpeg_object_fails_repeated_save(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)
    adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="jpeg")
    path = adapter.root / build_storage_key(CHECKSUM, "jpeg")
    path.write_bytes(b"corrupted content")
    with pytest.raises(ChecksumMismatchError):
        adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="jpeg")
    assert path.read_bytes() == b"corrupted content"
    assert _no_temp_files(adapter)


def test_concurrent_saves_with_same_extension(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path)

    def save_once(_: int) -> str:
        return adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")

    with ThreadPoolExecutor(max_workers=4) as pool:
        keys = list(pool.map(save_once, range(4)))

    assert len(set(keys)) == 1
    assert keys[0].endswith(".png")
    with adapter.open_read(CHECKSUM, extension="png") as stream:
        assert stream.read() == CONTENT
    assert _no_temp_files(adapter)


def test_publication_error_with_verified_competing_png_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _adapter(tmp_path)
    target = adapter.root / build_storage_key(CHECKSUM, "png")
    monkeypatch.setattr(
        "researchos.documents.storage.local.os.replace",
        _racing_replace(target, CONTENT),
    )
    key = adapter.save(CHECKSUM, io.BytesIO(CONTENT), extension="png")
    assert key == build_storage_key(CHECKSUM, "png")
    with adapter.open_read(CHECKSUM, extension="png") as stream:
        assert stream.read() == CONTENT
    assert _no_temp_files(adapter)


def test_build_storage_key_validates_extension() -> None:
    assert build_storage_key(CHECKSUM) == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.pdf"
    assert build_storage_key(CHECKSUM, "jpeg") == f"sha256/{CHECKSUM[:2]}/{CHECKSUM}.jpeg"
    with pytest.raises(InvalidExtensionError):
        build_storage_key(CHECKSUM, "html")
    with pytest.raises(InvalidChecksumError):
        build_storage_key("not-a-digest", "png")
