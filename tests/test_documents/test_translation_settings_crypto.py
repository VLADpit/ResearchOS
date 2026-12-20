"""Tests for the provider settings secret plumbing (Task T4.1).

Covers :mod:`researchos.documents.translation.crypto`: Fernet round-trips
through :class:`SecretCipher`, master-key resolution order (environment
variable first, DPAPI-protected file second) and the Windows DPAPI store
itself (skipped on non-Windows platforms). No database is involved.
"""

import ctypes
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

import pytest
from pydantic import SecretStr

from researchos.documents.translation.crypto import (
    MASTER_KEY_ENV_VAR,
    SecretCipher,
    dpapi_protect,
    dpapi_unprotect,
    ensure_master_key_provisioned,
    generate_master_key,
    initialize_master_key,
    load_master_key_dpapi,
    resolve_master_key,
    save_master_key_dpapi,
)
from researchos.documents.translation.exceptions import (
    InvalidMasterKeyError,
    MasterKeyAlreadyExistsError,
    MasterKeyUnavailableError,
    SecretDecryptError,
)

_WIN_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI only")


class _ProcessMemoryCounters(ctypes.Structure):
    """WIN32 ``PROCESS_MEMORY_COUNTERS`` layout for working-set measurement."""

    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _working_set_bytes() -> int:
    """Current-process working set in bytes via the Windows ``psapi`` API."""
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    psapi = ctypes.windll.psapi
    if not psapi.GetProcessMemoryInfo(wintypes.HANDLE(-1), ctypes.byref(counters), counters.cb):
        raise OSError("GetProcessMemoryInfo failed")
    return int(counters.WorkingSetSize)


class TestSecretCipher:
    def test_round_trip_preserves_secret_str(self) -> None:
        cipher = SecretCipher(generate_master_key())
        secret = SecretStr("sk-secret-value-123")
        token = cipher.encrypt_secret(secret)
        assert "sk-secret-value-123" not in token
        decrypted = cipher.decrypt_secret(token)
        assert isinstance(decrypted, SecretStr)
        assert decrypted.get_secret_value() == "sk-secret-value-123"

    def test_ciphertext_is_nondeterministic(self) -> None:
        cipher = SecretCipher(generate_master_key())
        secret = SecretStr("same-key")
        assert cipher.encrypt_secret(secret) != cipher.encrypt_secret(secret)

    def test_wrong_master_key_fails_loudly(self) -> None:
        token = SecretCipher(generate_master_key()).encrypt_secret(SecretStr("k"))
        other = SecretCipher(generate_master_key())
        with pytest.raises(SecretDecryptError):
            other.decrypt_secret(token)

    @pytest.mark.parametrize("token", ["", "not-a-token", "gAAAA"])
    def test_malformed_token_fails_loudly(self, token: str) -> None:
        cipher = SecretCipher(generate_master_key())
        with pytest.raises(SecretDecryptError):
            cipher.decrypt_secret(token)

    def test_invalid_master_key_rejected_at_construction(self) -> None:
        with pytest.raises(InvalidMasterKeyError):
            SecretCipher("too-short")

    def test_from_environment_uses_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(MASTER_KEY_ENV_VAR, generate_master_key())
        cipher = SecretCipher.from_environment()
        assert (
            cipher.decrypt_secret(cipher.encrypt_secret(SecretStr("k"))).get_secret_value() == "k"
        )


class TestMasterKeyResolution:
    def test_env_var_takes_precedence(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        key = generate_master_key()
        monkeypatch.setenv(MASTER_KEY_ENV_VAR, key)
        # The DPAPI path points at a nonexistent file: env must still win.
        assert resolve_master_key(dpapi_path=tmp_path / "missing.key") == key

    def test_missing_everything_fails(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        with pytest.raises(MasterKeyUnavailableError):
            resolve_master_key(dpapi_path=tmp_path / "missing.key")

    def test_invalid_env_master_key_fails(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        monkeypatch.setenv(MASTER_KEY_ENV_VAR, "garbage")
        with pytest.raises(InvalidMasterKeyError):
            resolve_master_key(dpapi_path=tmp_path / "missing.key")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows DPAPI is available here")
class TestDpapiUnavailableOnNonWindows:
    """Non-Windows CI scenario: DPAPI does not exist and must fail cleanly.

    These tests verify the *real* unavailability handling (no mocks): every
    DPAPI entry point raises :class:`MasterKeyUnavailableError` and never
    writes, clobbers or silently replaces key material.
    """

    def test_dpapi_protect_reports_unavailable_key_store(self) -> None:
        with pytest.raises(MasterKeyUnavailableError, match="Windows"):
            dpapi_protect(b"payload")

    def test_dpapi_unprotect_reports_unavailable_key_store(self) -> None:
        with pytest.raises(MasterKeyUnavailableError, match="Windows"):
            dpapi_unprotect(b"blob")

    def test_save_master_key_writes_nothing(self, tmp_path) -> None:
        path = tmp_path / "master.key"
        with pytest.raises(MasterKeyUnavailableError):
            save_master_key_dpapi(generate_master_key(), path=path)
        assert not path.exists()
        assert list(tmp_path.iterdir()) == []

    def test_load_existing_unprotectable_file_fails_loudly(self, tmp_path) -> None:
        """An existing key file cannot be unprotected without DPAPI; the
        failure is loud and the file is never touched."""
        path = tmp_path / "master.key"
        path.write_bytes(b"some-existing-blob")
        with pytest.raises(MasterKeyUnavailableError):
            load_master_key_dpapi(path=path)
        assert path.read_bytes() == b"some-existing-blob"


@_WIN_ONLY
class TestDpapiStore:
    def test_protect_unprotect_round_trip(self) -> None:
        payload = b"secret-bytes-\x00\xff"
        assert dpapi_unprotect(dpapi_protect(payload)) == payload

    def test_foreign_blob_is_rejected(self) -> None:
        with pytest.raises(MasterKeyUnavailableError):
            dpapi_unprotect(b"this-is-not-a-dpapi-blob")

    def test_corrupt_key_file_fails(self, tmp_path) -> None:
        path = tmp_path / "master.key"
        path.write_bytes(b"corrupted")
        with pytest.raises(MasterKeyUnavailableError):
            load_master_key_dpapi(path=path)

    def test_missing_key_file_fails(self, tmp_path) -> None:
        with pytest.raises(MasterKeyUnavailableError):
            load_master_key_dpapi(path=tmp_path / "absent.key")

    def test_dpapi_file_fallback(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        """Real Windows integration: with no environment key, resolution
        falls back to the DPAPI-protected key file end to end."""
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        key = generate_master_key()
        path = save_master_key_dpapi(key, path=tmp_path / "nested" / "master.key")
        # The file holds the DPAPI blob, never the raw key.
        assert key.encode("utf-8") not in path.read_bytes()
        assert load_master_key_dpapi(path=path) == key
        assert resolve_master_key(dpapi_path=path) == key

    def test_saved_file_holds_blob_not_raw_key(self, tmp_path) -> None:
        key = generate_master_key()
        path = save_master_key_dpapi(key, path=tmp_path / "master.key")
        raw = path.read_bytes()
        assert key.encode("utf-8") not in raw
        assert raw != key.encode("utf-8")

    def test_repeated_transforms_release_dpapi_output_buffers(self) -> None:
        """Every DPAPI transform allocates an output blob that the module
        must release through its documented deallocator; a bounded loop of
        large round-trips keeps the process working set flat — an unfreed
        buffer would grow it linearly with every call."""
        payload = bytes(512 * 1024)
        # Warm-up: first-call lazy allocations must not pollute the delta.
        for _ in range(3):
            assert dpapi_unprotect(dpapi_protect(payload)) == payload
        before = _working_set_bytes()
        for _ in range(40):
            assert dpapi_unprotect(dpapi_protect(payload)) == payload
        growth = _working_set_bytes() - before
        # A leak would add ~40 * 512 KiB = 20 MiB; the 8 MiB headroom
        # absorbs unrelated runtime noise without masking the leak signature.
        assert growth < 8 * 1024 * 1024


@_WIN_ONLY
class TestMasterKeyInitialization:
    """Safe first-run provisioning: create-only, atomic, never regenerates."""

    def test_initialize_generates_loadable_key(self, tmp_path, monkeypatch) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        path = tmp_path / "nested" / "master.key"
        assert initialize_master_key(path=path) == path
        # The generated key is a valid Fernet key loadable through the store.
        loaded = load_master_key_dpapi(path=path)
        assert resolve_master_key(dpapi_path=path) == loaded
        SecretCipher(loaded)  # construction validates the key shape

    def test_initialize_with_explicit_key_preserves_it(self, tmp_path) -> None:
        key = generate_master_key()
        path = tmp_path / "master.key"
        initialize_master_key(path=path, master_key=key)
        assert load_master_key_dpapi(path=path) == key

    def test_initialize_leaves_no_temp_files(self, tmp_path) -> None:
        path = tmp_path / "master.key"
        initialize_master_key(path=path)
        leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
        assert leftovers == []

    def test_initialize_refuses_existing_file(self, tmp_path) -> None:
        key = generate_master_key()
        path = save_master_key_dpapi(key, path=tmp_path / "master.key")
        before = path.read_bytes()
        with pytest.raises(MasterKeyAlreadyExistsError):
            initialize_master_key(path=path)
        # The existing key survives untouched: access is never lost.
        assert path.read_bytes() == before
        assert load_master_key_dpapi(path=path) == key

    def test_initialize_refuses_corrupt_file(self, tmp_path) -> None:
        path = tmp_path / "master.key"
        path.write_bytes(b"corrupted-not-a-blob")
        with pytest.raises(MasterKeyAlreadyExistsError):
            initialize_master_key(path=path)
        assert path.read_bytes() == b"corrupted-not-a-blob"

    def test_resolve_with_corrupt_file_does_not_regenerate(self, tmp_path, monkeypatch) -> None:
        """An unavailable existing key fails loudly and stays untouched: no
        silent regeneration, no loss of the (possibly recoverable) file."""
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        path = tmp_path / "master.key"
        path.write_bytes(b"corrupted-not-a-blob")
        with pytest.raises(MasterKeyUnavailableError):
            resolve_master_key(dpapi_path=path)
        assert path.read_bytes() == b"corrupted-not-a-blob"
        assert [p.name for p in tmp_path.iterdir()] == ["master.key"]

    def test_resolve_with_empty_file_fails(self, tmp_path, monkeypatch) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        path = tmp_path / "master.key"
        path.write_bytes(b"")
        with pytest.raises(MasterKeyUnavailableError):
            resolve_master_key(dpapi_path=path)

    def test_rotation_replaces_existing_file(self, tmp_path) -> None:
        """save_master_key_dpapi is the explicit rotation entry point."""
        path = tmp_path / "master.key"
        initialize_master_key(path=path)
        rotated = generate_master_key()
        save_master_key_dpapi(rotated, path=path)
        assert load_master_key_dpapi(path=path) == rotated
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


class TestMasterKeyProvisioning:
    """Startup provisioning (:func:`ensure_master_key_provisioned`): env wins,
    non-Windows stays env-only, first run creates, reruns/races/corruption are
    safe. Real DPAPI integration runs only on Windows (never mocked)."""

    def test_env_var_wins_and_no_file_is_created(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(MASTER_KEY_ENV_VAR, generate_master_key())
        missing = tmp_path / "missing.key"
        assert ensure_master_key_provisioned(path=missing) is None
        assert not missing.exists()

    @pytest.mark.skipif(sys.platform == "win32", reason="non-Windows env-only path")
    def test_non_windows_keeps_env_only_path(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        missing = tmp_path / "missing.key"
        assert ensure_master_key_provisioned(path=missing) is None
        assert not missing.exists()

    @_WIN_ONLY
    def test_first_run_creates_loadable_key(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        path = tmp_path / "nested" / "master.key"
        assert ensure_master_key_provisioned(path=path) == path
        assert path.is_file()
        # The provisioned key resolves through the normal fallback chain.
        key = load_master_key_dpapi(path=path)
        assert resolve_master_key(dpapi_path=path) == key

    @_WIN_ONLY
    def test_rerun_keeps_existing_file_untouched(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        path = tmp_path / "master.key"
        ensure_master_key_provisioned(path=path)
        before = path.read_bytes()
        # A second start never regenerates over the existing key.
        assert ensure_master_key_provisioned(path=path) == path
        assert path.read_bytes() == before

    @_WIN_ONLY
    def test_concurrent_first_start_publishes_exactly_one_key(self, tmp_path) -> None:
        """Two simultaneous first starts: the exclusive create lets exactly
        one win; the loser accepts the winner's file without error."""
        barrier = threading.Barrier(2)

        def run() -> Path | None:
            barrier.wait(timeout=10)
            return ensure_master_key_provisioned(path=tmp_path / "master.key")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(), range(2)))
        path = tmp_path / "master.key"
        assert results == [path, path]
        assert path.is_file()
        # Exactly one key file, no temp leftovers, key is loadable.
        assert [p.name for p in tmp_path.iterdir()] == ["master.key"]
        SecretCipher(load_master_key_dpapi(path=path))

    @_WIN_ONLY
    def test_corrupt_file_is_never_overwritten(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(MASTER_KEY_ENV_VAR, raising=False)
        path = tmp_path / "master.key"
        path.write_bytes(b"corrupted-not-a-blob")
        assert ensure_master_key_provisioned(path=path) == path
        assert path.read_bytes() == b"corrupted-not-a-blob"
        # Resolution still fails loudly instead of silently regenerating.
        with pytest.raises(MasterKeyUnavailableError):
            resolve_master_key(dpapi_path=path)
