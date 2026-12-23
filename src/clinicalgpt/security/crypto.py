# SPDX-License-Identifier: Apache-2.0
"""AES-256-GCM envelope encryption with HKDF-SHA256 per-user/record subkeys and rotation."""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class KeyringError(RuntimeError):
    """Raised when encryption keys are missing, invalid, or decryption authentication fails."""


@dataclass(frozen=True)
class EncryptedEnvelope:
    """Serialized AES-256-GCM envelope bound to (key_id, user_id, record_id)."""

    key_id: str
    nonce: bytes
    ciphertext: bytes

    def to_blob(self) -> bytes:
        """Serialize the envelope metadata and base64url fields as JSON bytes."""
        payload = {
            "v": 1,
            "kid": self.key_id,
            "nonce": base64.urlsafe_b64encode(self.nonce).decode("ascii"),
            "ct": base64.urlsafe_b64encode(self.ciphertext).decode("ascii"),
        }
        return json.dumps(payload, separators=(",", ":")).encode()

    @classmethod
    def from_blob(cls, blob: bytes) -> EncryptedEnvelope:
        """Parse and validate a serialized JSON envelope blob."""
        try:
            raw = json.loads(blob.decode("utf-8"))
            if raw.get("v") != 1:
                raise ValueError("Unsupported envelope version")
            return cls(
                key_id=str(raw["kid"]),
                nonce=base64.urlsafe_b64decode(raw["nonce"].encode("ascii")),
                ciphertext=base64.urlsafe_b64decode(raw["ct"].encode("ascii")),
            )
        except Exception as exc:
            raise KeyringError("Malformed encrypted envelope") from exc


def _derive_subkey(master_key: bytes, key_id: str, user_id: str, record_id: str) -> bytes:
    """Derive a per-user, per-record 32-byte subkey using HKDF-SHA256."""
    salt = f"clinicalgpt:{key_id}".encode()
    info = f"envelope:v1:{user_id}:{record_id}".encode()
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        info=info,
    )
    return hkdf.derive(master_key)


def _build_aad(key_id: str, user_id: str, record_id: str, purpose: str) -> bytes:
    """Construct canonical AES-GCM associated data binding key, purpose, and IDs."""
    return f"v1|{key_id}|{purpose}|{user_id}|{record_id}".encode()


class EnvelopeCipher:
    """Multi-key AES-256-GCM cipher supporting HKDF subkeys and transparent key rotation."""

    def __init__(self, *, active_key_id: str, keyring: dict[str, bytes]) -> None:
        """Validate keyring entries and select the active AES-256-GCM key ID."""
        if not active_key_id or active_key_id not in keyring:
            raise KeyringError(f"Active master key_id {active_key_id!r} missing from keyring")
        for kid, key in keyring.items():
            if len(key) != 32:
                raise KeyringError(f"Key {kid!r} must be exactly 32 bytes for AES-256-GCM")
        self._active_key_id = active_key_id
        self._keyring = dict(keyring)

    @property
    def active_key_id(self) -> str:
        """Return the key identifier used for new encryptions."""
        return self._active_key_id

    def encrypt(
        self,
        plaintext: bytes,
        *,
        user_id: str,
        record_id: str,
        purpose: str = "chat",
    ) -> EncryptedEnvelope:
        """Encrypt plaintext with an HKDF-derived subkey and bound AAD."""
        master = self._keyring[self._active_key_id]
        subkey = _derive_subkey(master, self._active_key_id, user_id, record_id)
        nonce = os.urandom(12)
        aad = _build_aad(self._active_key_id, user_id, record_id, purpose)
        ciphertext = AESGCM(subkey).encrypt(nonce, plaintext, aad)
        return EncryptedEnvelope(key_id=self._active_key_id, nonce=nonce, ciphertext=ciphertext)

    def decrypt(
        self,
        envelope: EncryptedEnvelope,
        *,
        user_id: str,
        record_id: str,
        purpose: str = "chat",
    ) -> bytes:
        """Authenticate and decrypt an envelope bound to the caller's context."""
        master = self._keyring.get(envelope.key_id)
        if master is None:
            raise KeyringError(f"Unknown key_id {envelope.key_id!r}")
        if len(envelope.nonce) != 12:
            raise KeyringError("Invalid AES-GCM nonce length")
        subkey = _derive_subkey(master, envelope.key_id, user_id, record_id)
        aad = _build_aad(envelope.key_id, user_id, record_id, purpose)
        try:
            return AESGCM(subkey).decrypt(envelope.nonce, envelope.ciphertext, aad)
        except InvalidTag as exc:
            raise KeyringError("Envelope authentication failed") from exc

    def reencrypt_envelope(
        self,
        envelope: EncryptedEnvelope,
        *,
        user_id: str,
        record_id: str,
        purpose: str = "chat",
    ) -> EncryptedEnvelope:
        """Decrypt under envelope.key_id and re-encrypt under active_key_id."""
        plaintext = self.decrypt(envelope, user_id=user_id, record_id=record_id, purpose=purpose)
        return self.encrypt(plaintext, user_id=user_id, record_id=record_id, purpose=purpose)
