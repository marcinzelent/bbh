"""Authenticated AES-256-GCM encryption at rest and keyed HMAC identifiers for VaultGraph.

Ensures Knowledge Graph facts, document chunks, entity labels, candidate facts in approval queues,
audit logs, and pseudonym lookup tables are never stored in plaintext on disk.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_STR_PREFIX = "enc:v1:"
_BYTES_MAGIC = b"VG01"
_NONCE_LEN = 12
_PBKDF2_ITERATIONS = 200_000


class VaultDecryptionError(ValueError):
    """Raised when ciphertext fails AES-256-GCM authentication (wrong key or tampered data)."""


class VaultCipher:
    """Thread-safe AES-256-GCM cipher + domain-separated HMAC key for indexed lookups."""

    def __init__(self, raw_key_32: bytes) -> None:
        if len(raw_key_32) != 32:
            raise ValueError("VaultCipher requires a 32-byte (256-bit) master key.")
        # Derive domain-separated subkeys for AES-GCM encryption vs. deterministic HMAC indexing
        enc_subkey = hashlib.blake2b(raw_key_32, key=b"vaultgraph-aes256gcm-v1", digest_size=32).digest()
        self._hmac_subkey = hashlib.blake2b(raw_key_32, key=b"vaultgraph-hmac-idx-v1", digest_size=32).digest()
        self._aesgcm = AESGCM(enc_subkey)

    @classmethod
    def from_passphrase(cls, passphrase: str | bytes, salt: bytes | None = None) -> tuple[VaultCipher, bytes]:
        raw_pass = passphrase.encode("utf-8") if isinstance(passphrase, str) else bytes(passphrase)
        if not raw_pass:
            raise ValueError("Encryption passphrase cannot be empty.")
        effective_salt = salt if salt is not None else secrets.token_bytes(16)
        if len(effective_salt) < 16:
            raise ValueError("PBKDF2 salt must be at least 16 bytes.")
        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=effective_salt,
            iterations=_PBKDF2_ITERATIONS,
        )
        derived = kdf.derive(raw_pass)
        return cls(derived), effective_salt

    def encrypt_str(self, plaintext: str) -> str:
        nonce = secrets.token_bytes(_NONCE_LEN)
        ct = self._aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
        packed = base64.urlsafe_b64encode(nonce + ct).decode("ascii")
        return f"{_STR_PREFIX}{packed}"

    def decrypt_str(self, value: str, *, allow_legacy_plaintext: bool = False) -> str:
        if not value.startswith(_STR_PREFIX):
            if allow_legacy_plaintext:
                return value
            raise VaultDecryptionError("Expected encrypted field (`enc:v1:...`), found unencrypted data.")
        b64_part = value[len(_STR_PREFIX) :]
        try:
            raw = base64.urlsafe_b64decode(b64_part.encode("ascii"))
            if len(raw) < _NONCE_LEN + 16:
                raise VaultDecryptionError("Truncated AES-GCM payload.")
            nonce, ct = raw[:_NONCE_LEN], raw[_NONCE_LEN:]
            pt = self._aesgcm.decrypt(nonce, ct, None)
            return pt.decode("utf-8")
        except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
            raise VaultDecryptionError("Decryption failed: invalid encryption key or tampered vault data.") from exc

    def encrypt_bytes(self, data: bytes) -> bytes:
        nonce = secrets.token_bytes(_NONCE_LEN)
        ct = self._aesgcm.encrypt(nonce, data, None)
        return _BYTES_MAGIC + nonce + ct

    def decrypt_bytes(self, blob: bytes, *, allow_legacy_raw: bool = False) -> bytes:
        if not blob.startswith(_BYTES_MAGIC):
            if allow_legacy_raw:
                return blob
            raise VaultDecryptionError("Expected encrypted binary blob (`VG01...`).")
        if len(blob) < len(_BYTES_MAGIC) + _NONCE_LEN + 16:
            raise VaultDecryptionError("Truncated AES-GCM binary payload.")
        nonce = blob[len(_BYTES_MAGIC) : len(_BYTES_MAGIC) + _NONCE_LEN]
        ct = blob[len(_BYTES_MAGIC) + _NONCE_LEN :]
        try:
            return self._aesgcm.decrypt(nonce, ct, None)
        except InvalidTag as exc:
            raise VaultDecryptionError("Binary decryption failed: invalid key or tampered blob.") from exc

    def hmac_digest(self, text: str) -> str:
        return hmac.new(self._hmac_subkey, text.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_api_token(raw_token: str) -> str:
    """Compute a deterministic SHA-256 hex digest for user bearer token verification."""
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


def resolve_or_create_cipher(
    storage_path: Path | None,
    *,
    encryption_key: str | bytes | None = None,
    encrypt_at_rest: bool | None = None,
    persisted_salt_b64: str | None = None,
) -> tuple[VaultCipher | None, str | None]:
    """Resolve a `VaultCipher` from explicit key, `VAULTGRAPH_ENCRYPTION_KEY`, or sidecar `.key` file.

    Returns `(cipher, salt_b64_if_pbkdf2)`.
    - For SQLite `.db`/`.sqlite`/`.sqlite3` files, `encrypt_at_rest` defaults to `True`.
    - For legacy `.json` files, `encrypt_at_rest` defaults to `True` when a key/env var is set, else `False`.
    """
    env_key = os.getenv("VAULTGRAPH_ENCRYPTION_KEY", "").strip()
    effective_secret: str | bytes | None = encryption_key if encryption_key is not None else (env_key or None)

    is_sqlite = storage_path is not None and storage_path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}
    if encrypt_at_rest is None:
        env_flag = os.getenv("VAULTGRAPH_ENCRYPT_AT_REST", "").strip().lower()
        if env_flag in {"0", "false", "no", "off"}:
            should_encrypt = False
        elif env_flag in {"1", "true", "yes", "on"}:
            should_encrypt = True
        else:
            should_encrypt = bool(effective_secret) or is_sqlite
    else:
        should_encrypt = encrypt_at_rest

    if not should_encrypt:
        return None, None

    if effective_secret is not None:
        if isinstance(effective_secret, bytes) and len(effective_secret) == 32 and persisted_salt_b64 is None:
            return VaultCipher(effective_secret), None
        salt = base64.urlsafe_b64decode(persisted_salt_b64.encode("ascii")) if persisted_salt_b64 else None
        cipher, used_salt = VaultCipher.from_passphrase(effective_secret, salt=salt)
        return cipher, base64.urlsafe_b64encode(used_salt).decode("ascii")

    if storage_path is None:
        return VaultCipher(secrets.token_bytes(32)), None

    key_file = storage_path.with_name(f"{storage_path.name}.key")
    key_file.parent.mkdir(parents=True, exist_ok=True)
    if key_file.is_file():
        raw_b64 = key_file.read_text(encoding="utf-8").strip()
        raw_key = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
        return VaultCipher(raw_key), None

    raw_key = secrets.token_bytes(32)
    tmp_key = key_file.with_suffix(".key.tmp")
    fd = os.open(str(tmp_key), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(base64.urlsafe_b64encode(raw_key).decode("ascii"))
    tmp_key.replace(key_file)
    return VaultCipher(raw_key), None
