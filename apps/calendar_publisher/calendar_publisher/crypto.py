"""Authenticated encryption at rest (AES-256-GCM) and atomic file custody for offline OAuth grants."""

import base64
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from calendar_publisher.models import AuthorizationError

ENVELOPE_VERSION = 1
AES_KEY_BYTES = 32
NONCE_BYTES = 12


@dataclass(frozen=True)
class EnvelopeContext:
    """Authenticated associated data binding an encrypted grant to its installation and account."""

    company_key: str
    app_id: str
    account_id: str
    client_id: str
    envelope_version: int = ENVELOPE_VERSION

    def to_aad(self) -> bytes:
        canonical = json.dumps(
            {
                "account_id": self.account_id.lower(),
                "app_id": self.app_id,
                "client_id": self.client_id,
                "company_key": self.company_key,
                "envelope_version": self.envelope_version,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return canonical.encode("utf-8")


def generate_key() -> bytes:
    """Generate a cryptographically secure 256-bit key."""
    return os.urandom(AES_KEY_BYTES)


def decode_key_bytes(raw: bytes | str) -> bytes:
    """Decode a 32-byte key from raw bytes, 64-hex text, or URL-safe base64 text."""
    if isinstance(raw, bytes) and len(raw) == AES_KEY_BYTES:
        return raw
    text = raw.decode("utf-8").strip() if isinstance(raw, bytes) else raw.strip()
    if len(text) == AES_KEY_BYTES * 2:
        try:
            decoded = bytes.fromhex(text)
            if len(decoded) == AES_KEY_BYTES:
                return decoded
        except ValueError:
            pass
    try:
        padded = text + "=" * ((4 - len(text) % 4) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as exc:
        raise AuthorizationError("invalid encryption key encoding") from exc
    if len(decoded) != AES_KEY_BYTES:
        raise AuthorizationError("encryption key must be exactly 32 bytes")
    return decoded


def read_key_file(path: Path) -> bytes:
    """Read and decode a 32-byte key from a protected file."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AuthorizationError(f"unable to read key file: {exc.strerror or 'io error'}") from exc
    return decode_key_bytes(raw)


def atomic_write_private_file(path: Path, payload: bytes) -> None:
    """Atomically replace a private file (mode 0600) with fsync."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def encrypt_grant_envelope(
    grant_payload: Mapping[str, object],
    *,
    key: bytes,
    context: EnvelopeContext,
) -> dict[str, object]:
    """Encrypt a JSON-serializable OAuth grant under AES-256-GCM with fresh 96-bit nonce and AAD."""
    if len(key) != AES_KEY_BYTES:
        raise AuthorizationError("encryption key must be exactly 32 bytes")
    nonce = os.urandom(NONCE_BYTES)
    plaintext = json.dumps(dict(grant_payload), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, context.to_aad())
    return {
        "encrypted_envelope": True,
        "envelope_version": context.envelope_version,
        "company_key": context.company_key,
        "app_id": context.app_id,
        "account_id": context.account_id.lower(),
        "client_id": context.client_id,
        "nonce": base64.urlsafe_b64encode(nonce).decode("ascii"),
        "ciphertext": base64.urlsafe_b64encode(ciphertext).decode("ascii"),
    }


def decrypt_grant_envelope(
    envelope: Mapping[str, object],
    *,
    key: bytes,
    expected_context: EnvelopeContext,
) -> dict[str, object]:
    """Decrypt and verify an AES-256-GCM grant envelope against the expected AAD context."""
    if len(key) != AES_KEY_BYTES:
        raise AuthorizationError("decryption key must be exactly 32 bytes")
    if envelope.get("encrypted_envelope") is not True or envelope.get("envelope_version") != ENVELOPE_VERSION:
        raise AuthorizationError("unsupported encrypted grant envelope format")
    raw_nonce = envelope.get("nonce")
    raw_ciphertext = envelope.get("ciphertext")
    if not isinstance(raw_nonce, str) or not isinstance(raw_ciphertext, str):
        raise AuthorizationError("malformed encrypted grant envelope")
    try:
        nonce = base64.urlsafe_b64decode(raw_nonce.encode("ascii"))
        ciphertext = base64.urlsafe_b64decode(raw_ciphertext.encode("ascii"))
    except ValueError as exc:
        raise AuthorizationError("corrupt base64 in encrypted grant envelope") from exc
    if len(nonce) != NONCE_BYTES:
        raise AuthorizationError("invalid nonce length in encrypted grant envelope")
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, expected_context.to_aad())
    except InvalidTag as exc:
        raise AuthorizationError("encrypted grant authentication failed (key or context mismatch)") from exc
    try:
        parsed: object = json.loads(plaintext.decode("utf-8"))
    except ValueError as exc:
        raise AuthorizationError("decrypted grant payload is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise AuthorizationError("decrypted grant payload must be a JSON object")
    return {str(k): v for k, v in parsed.items()}


def reencrypt_grant_file(
    path: Path,
    *,
    old_key: bytes,
    new_key: bytes,
    context: EnvelopeContext,
) -> None:
    """Atomically re-encrypt an encrypted grant envelope file under a new key."""
    try:
        raw_obj: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AuthorizationError("unable to load encrypted grant file for key rotation") from exc
    if not isinstance(raw_obj, Mapping):
        raise AuthorizationError("encrypted grant file must contain a JSON object")
    decrypted = decrypt_grant_envelope(raw_obj, key=old_key, expected_context=context)
    updated = encrypt_grant_envelope(decrypted, key=new_key, context=context)
    atomic_write_private_file(path, (json.dumps(updated, sort_keys=True, indent=2) + "\n").encode("utf-8"))
