"""Secret handling for persisted translation provider settings (Task T4.1).

Implements the approved contract change of ``docs/translation_design.md``
§8.2.1: provider secrets (the API key) MAY be persisted, but only in
encrypted form. All encryption goes through :class:`SecretCipher` (Fernet,
AES-128-CBC + HMAC-SHA256 from ``cryptography``); the plaintext key only ever
exists as a :class:`pydantic.SecretStr` in memory.

Master-key policy (never stored in PostgreSQL):

- primary source: the ``TRANSLATION_SETTINGS_MASTER_KEY`` environment
  variable holding a urlsafe-base64 Fernet key (32 bytes);
- Windows fallback: a file under ``%APPDATA%\\ResearchOS`` whose bytes are
  protected with the Windows DPAPI (``CryptProtectData``/
  ``CryptUnprotectData``), so the key is bound to the current user account
  and unreadable by other users/process tokens on the machine.

The master key is validated (must be a well-formed Fernet key) before use,
and no key material, ciphertext or DPAPI blob is ever logged or embedded in
error messages. First-run provisioning goes through
:func:`initialize_master_key`, which is create-only: an existing key file is
never regenerated over, so an unavailable key can never destroy access to
previously stored secrets (resolution fails loudly instead).

Scope note: this module is the crypto/key plumbing only. It knows nothing
about runs, segments or the worker; the settings repository injects a cipher
and never sees plaintext.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from .exceptions import (
    InvalidMasterKeyError,
    MasterKeyAlreadyExistsError,
    MasterKeyUnavailableError,
    SecretDecryptError,
)

logger = logging.getLogger(__name__)

#: Environment variable carrying the urlsafe-base64 Fernet master key.
MASTER_KEY_ENV_VAR: str = "TRANSLATION_SETTINGS_MASTER_KEY"

#: DPAPI flag: never show UI dialogs on failure.
_DPAPI_UI_FORBIDDEN: int = 0x01


def generate_master_key() -> str:
    """Generate a fresh urlsafe-base64 Fernet master key."""
    return Fernet.generate_key().decode("ascii")


def _validate_master_key(master_key: str) -> None:
    """Raise :class:`InvalidMasterKeyError` unless *master_key* is a Fernet key."""
    try:
        Fernet(master_key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise InvalidMasterKeyError(
            "the translation settings master key is not a valid Fernet key"
        ) from exc


class _DataBlob(ctypes.Structure):
    """WIN32 ``DATA_BLOB`` layout used by the DPAPI entry points."""

    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _load_crypt32() -> ctypes.CDLL:
    """Load ``crypt32.dll`` with typed DPAPI signatures.

    Raises :class:`MasterKeyUnavailableError` on non-Windows platforms where
    the library does not exist.
    """
    try:
        lib = ctypes.CDLL("crypt32")
    except OSError as exc:
        raise MasterKeyUnavailableError(
            "the Windows DPAPI key store is only available on Windows"
        ) from exc
    lib.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_wchar_p,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_DataBlob),
    ]
    lib.CryptProtectData.restype = ctypes.c_int
    lib.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(_DataBlob),
    ]
    lib.CryptUnprotectData.restype = ctypes.c_int
    # wincrypt.h documents CryptFreeMemory as the deallocator of DPAPI output
    # buffers; on current Windows builds cryptbase.dll no longer exports it
    # by name, while crypt32.dll exports its alias CryptMemFree (verified
    # empirically: protect/free loops keep the working set flat).
    lib.CryptMemFree.argtypes = [ctypes.c_void_p]
    lib.CryptMemFree.restype = ctypes.c_int
    return lib


def _blob_from(data: bytes) -> tuple["ctypes.Array[ctypes.c_char]", _DataBlob]:
    """Wrap *data* into a mutable buffer plus its ``DATA_BLOB`` view."""
    buffer = ctypes.create_string_buffer(data, max(len(data), 1))
    blob = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    return buffer, blob


def _dpapi_call(lib: ctypes.CDLL, protect: bool, data: bytes) -> bytes:
    """Run one DPAPI transform; failures never carry the input or output."""
    fn = lib.CryptProtectData if protect else lib.CryptUnprotectData
    _, blob_in = _blob_from(data)
    blob_out = _DataBlob()
    ok = fn(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        _DPAPI_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        direction = "CryptProtectData" if protect else "CryptUnprotectData"
        raise MasterKeyUnavailableError(f"Windows DPAPI {direction} call failed")
    # pDataOut is allocator-owned memory that MUST be released through the
    # documented deallocator (CryptMemFree, the current Windows export of
    # CryptFreeMemory); the bytes are copied out first, then the buffer is
    # freed so repeated key loads cannot leak.
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        lib.CryptMemFree(blob_out.pbData)


def dpapi_protect(data: bytes) -> bytes:
    """Protect *data* with the current-user Windows DPAPI key."""
    return _dpapi_call(_load_crypt32(), protect=True, data=data)


def dpapi_unprotect(blob: bytes) -> bytes:
    """Reverse :func:`dpapi_protect`; a foreign/corrupt blob fails loudly."""
    return _dpapi_call(_load_crypt32(), protect=False, data=blob)


def default_dpapi_key_path() -> Path:
    """Default location of the DPAPI-protected master-key file."""
    appdata = os.environ.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / ".researchos"
    return base / "ResearchOS" / "translation-master.key"


def _write_bytes_exclusive(path: Path, data: bytes) -> None:
    """Write *data* to a brand-new file, refusing to clobber an existing one.

    Exclusive creation (``"xb"``) is the mutual-exclusion point: two
    concurrent writers can never share (or silently overwrite) the same path.
    The file is written in binary mode (no newline translation — DPAPI blobs
    are arbitrary bytes) and fsynced before the handle closes.
    """
    with open(path, "xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _atomic_write_protected_blob(target: Path, blob: bytes, *, replace: bool) -> None:
    """Persist a DPAPI blob to *target* atomically via a unique temp file.

    The blob is first written completely to a process-unique ``.tmp`` sibling
    (``O_EXCL`` + fsync), then published: ``os.replace`` for rotation
    (*replace=True*) or an NTFS hard link for create-only initialization
    (*replace=False*), which fails atomically when the target already exists.
    A crash mid-write therefore never leaves a half-written key file at the
    target path, and initialization never overwrites an existing key.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    _write_bytes_exclusive(temp_path, blob)
    try:
        if replace:
            os.replace(temp_path, target)
        else:
            # Hard-link publication is atomic and create-only on NTFS: it
            # fails with FileExistsError instead of overwriting the target.
            os.link(temp_path, target)
    except FileExistsError as exc:
        if not replace:
            raise MasterKeyAlreadyExistsError(
                "a translation settings master key file already exists; refusing to overwrite it"
            ) from exc
        raise
    finally:
        temp_path.unlink(missing_ok=True)


def save_master_key_dpapi(master_key: str, *, path: Path | None = None) -> Path:
    """Persist *master_key* into a DPAPI-protected file bound to this user.

    Explicit rotation entry point: an existing file is replaced atomically.
    The key is validated before anything is written; the file content is the
    DPAPI-protected blob, never the raw key. Returns the written path.
    """
    _validate_master_key(master_key)
    target = path if path is not None else default_dpapi_key_path()
    _atomic_write_protected_blob(target, dpapi_protect(master_key.encode("utf-8")), replace=True)
    logger.debug("translation settings master key stored in the DPAPI key file")
    return target


def initialize_master_key(*, path: Path | None = None, master_key: str | None = None) -> Path:
    """Create the DPAPI-protected master-key file **only if none exists**.

    First-run provisioning: generates a fresh Fernet key (or validates the
    supplied one), then publishes the protected blob atomically with a
    create-only write. An existing key file — valid, stale or corrupt — is
    never replaced: :class:`MasterKeyAlreadyExistsError` is raised instead, so
    a failed start can never destroy access to previously stored secrets.
    Re-initialization requires an explicit operator action (delete or rotate
    via :func:`save_master_key_dpapi`). Returns the created path.
    """
    target = path if path is not None else default_dpapi_key_path()
    if target.exists():
        raise MasterKeyAlreadyExistsError(
            "a translation settings master key file already exists; refusing to overwrite it"
        )
    key = master_key if master_key is not None else generate_master_key()
    _validate_master_key(key)
    _atomic_write_protected_blob(target, dpapi_protect(key.encode("utf-8")), replace=False)
    logger.debug("translation settings master key initialized in the DPAPI key file")
    return target


def ensure_master_key_provisioned(*, path: Path | None = None) -> Path | None:
    """First-run master-key provisioning for the application startup.

    Lets a fresh Windows desktop install save its first provider API key
    with no manual step: the DPAPI-protected key file is created once at
    backend start through :func:`initialize_master_key`, keeping all of its
    create-only guarantees.

    Rules:

    - ``TRANSLATION_SETTINGS_MASTER_KEY`` always wins: when the environment
      variable is set nothing is provisioned and ``None`` is returned.
    - Non-Windows platforms keep the environment-only path: DPAPI does not
      exist there, so provisioning is skipped (``None``).
    - An existing key file — valid, stale or corrupt — is never touched;
      re-initialization stays an explicit operator action.
    - A concurrent first start is safe: the exclusive create in
      :func:`initialize_master_key` lets exactly one process publish the
      key; the loser observes :class:`MasterKeyAlreadyExistsError` and
      accepts the winner's file.
    - A DPAPI failure (no usable key store) is logged as a warning and
      startup continues; the first secret save then fails loudly through
      :func:`resolve_master_key` instead of blocking the whole backend.

    Returns the created or existing key path, or ``None`` when no key file
    was provisioned.
    """
    if os.environ.get(MASTER_KEY_ENV_VAR):
        # The environment source takes precedence; there is nothing to do.
        return None
    if sys.platform != "win32":
        # Non-Windows keeps the environment-only master-key path.
        return None
    target = path if path is not None else default_dpapi_key_path()
    if target.exists():
        # Never regenerate over an existing (possibly stale or corrupt) file.
        return target
    try:
        return initialize_master_key(path=target)
    except MasterKeyAlreadyExistsError:
        # A concurrent first start published the key first; its key wins.
        return target
    except MasterKeyUnavailableError as exc:
        # The error message carries no key material; startup must continue.
        logger.warning("translation settings master key could not be provisioned: %s", exc)
        return None


def load_master_key_dpapi(*, path: Path | None = None) -> str:
    """Read and DPAPI-unprotect the master key from the protected file."""
    target = path if path is not None else default_dpapi_key_path()
    if not target.is_file():
        raise MasterKeyUnavailableError(
            "no translation settings master key found in the environment or "
            "in the DPAPI-protected key file"
        )
    try:
        raw = dpapi_unprotect(target.read_bytes())
        master_key = raw.decode("utf-8")
    except MasterKeyUnavailableError:
        raise
    except (OSError, ValueError) as exc:
        raise MasterKeyUnavailableError(
            "the DPAPI-protected translation settings master key file could "
            "not be read or unprotected"
        ) from exc
    _validate_master_key(master_key)
    return master_key


def resolve_master_key(*, dpapi_path: Path | None = None) -> str:
    """Resolve the settings master key: environment first, DPAPI file second.

    The environment variable wins so deployments can keep the key outside
    any user profile. The DPAPI fallback is Windows-only. Raises
    :class:`MasterKeyUnavailableError` when no source yields a valid key.
    """
    env_key = os.environ.get(MASTER_KEY_ENV_VAR)
    if env_key:
        _validate_master_key(env_key)
        return env_key
    return load_master_key_dpapi(path=dpapi_path)


class SecretCipher:
    """Encrypts and decrypts provider secrets with a Fernet master key.

    One cipher instance is bound to exactly one master key. Plaintext only
    crosses this boundary as :class:`SecretStr` (masked in ``repr``/logs);
    ciphertext is an ASCII Fernet token. Decryption failures (wrong key,
    corrupted or tampered token) raise :class:`SecretDecryptError` without
    ever echoing key material.
    """

    def __init__(self, master_key: str) -> None:
        _validate_master_key(master_key)
        self._fernet = Fernet(master_key.encode("utf-8"))

    @classmethod
    def from_environment(cls, *, dpapi_path: Path | None = None) -> SecretCipher:
        """Build a cipher from :func:`resolve_master_key`."""
        return cls(resolve_master_key(dpapi_path=dpapi_path))

    def encrypt_secret(self, secret: SecretStr) -> str:
        """Encrypt one secret into an ASCII Fernet token."""
        return self._fernet.encrypt(secret.get_secret_value().encode("utf-8")).decode("ascii")

    def decrypt_secret(self, token: str) -> SecretStr:
        """Decrypt one persisted token back into a :class:`SecretStr`."""
        try:
            plaintext = self._fernet.decrypt(token.encode("utf-8")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeError) as exc:
            raise SecretDecryptError(
                "a persisted provider secret could not be decrypted with the resolved master key"
            ) from exc
        return SecretStr(plaintext)


class LazySecretCipher(SecretCipher):
    """``SecretCipher`` facade that resolves the master key on first use.

    Read-only operations (listing, deleting, the active-provider lookup) can
    construct their repository with this facade so a missing master key never
    breaks them; only actual encrypt/decrypt calls trigger
    :meth:`SecretCipher.from_environment`, which fails loudly with
    ``MasterKeyUnavailableError`` when no key source is available. Shared by
    the settings service, the enqueue provider resolver and the worker
    (Task T4.2-B).
    """

    def __init__(self) -> None:
        # Intentionally skips ``SecretCipher.__init__``: no master key is
        # resolved until the first transform below.
        self._cipher: SecretCipher | None = None

    def _resolve(self) -> SecretCipher:
        if self._cipher is None:
            self._cipher = SecretCipher.from_environment()
        return self._cipher

    def encrypt_secret(self, secret: SecretStr) -> str:
        return self._resolve().encrypt_secret(secret)

    def decrypt_secret(self, token: str) -> SecretStr:
        return self._resolve().decrypt_secret(token)


__all__ = [
    "MASTER_KEY_ENV_VAR",
    "LazySecretCipher",
    "SecretCipher",
    "default_dpapi_key_path",
    "dpapi_protect",
    "dpapi_unprotect",
    "ensure_master_key_provisioned",
    "generate_master_key",
    "initialize_master_key",
    "load_master_key_dpapi",
    "resolve_master_key",
    "save_master_key_dpapi",
]
