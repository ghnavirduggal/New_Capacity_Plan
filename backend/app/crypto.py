"""Secrets at rest: API key hashing and AES-256-GCM for stored credentials.

* API key secrets: 32 random bytes, shown once, stored as SHA-256 (a slow hash
  adds nothing for a 256-bit random secret). Format of a key as handed out:
  ``cck_<key id hex>_<secret>``.
* Pull-feed credentials and Teams webhook URLs: AES-256-GCM with a key from the
  environment (CAPACITY_SECRETS_KEY, 32 bytes, base64). Ciphertext is bound to
  its purpose and tenant (associated data), so a value copied to another row
  or tenant does not decrypt. CAPACITY_SECRETS_KEY_OLD allows rotation: new
  values use the current key; values under the old key still decrypt.

Plaintext secrets are never logged, never returned by the API, and never sent
to the database.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
import uuid

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_RE = re.compile(r"^cck_([0-9a-f]{32})_([A-Za-z0-9_-]{40,64})$")


class SecretsUnavailable(RuntimeError):
    """No encryption key configured, or a stored value cannot be decrypted."""


# ---------------------------------------------------------------------------- API keys

def new_api_key() -> tuple[uuid.UUID, str, str, str]:
    """Returns (key id, full key to show once, sha256 hex of the secret, display hint)."""
    kid = uuid.uuid4()
    secret = secrets.token_urlsafe(32)
    full = f"cck_{kid.hex}_{secret}"
    return kid, full, hash_secret(secret), f"…{secret[-4:]}"


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def parse_api_key(value: str) -> tuple[uuid.UUID, str] | None:
    m = KEY_RE.match((value or "").strip())
    if not m:
        return None
    return uuid.UUID(m.group(1)), hash_secret(m.group(2))


# ---------------------------------------------------------------------------- AES-GCM

def _load_key(raw: str | None, name: str) -> bytes | None:
    if not raw:
        return None
    try:
        s = raw.strip().replace("-", "+").replace("_", "/")
        key = base64.b64decode(s + "=" * (-len(s) % 4), validate=True)
    except (binascii.Error, ValueError):
        raise SecretsUnavailable(f"{name} is not valid base64") from None
    if len(key) != 32:
        raise SecretsUnavailable(f"{name} must decode to 32 bytes")
    return key


def _kid(key: bytes) -> str:
    return hashlib.sha256(b"cap-connect-kid" + key).hexdigest()[:8]


class Vault:
    def __init__(self, current: str | None, old: str | None = None):
        self.current = _load_key(current, "CAPACITY_SECRETS_KEY")
        self.old = _load_key(old, "CAPACITY_SECRETS_KEY_OLD")

    @property
    def available(self) -> bool:
        return self.current is not None

    def encrypt(self, plaintext: str, purpose: str, tenant_id: str) -> str:
        if self.current is None:
            raise SecretsUnavailable("Stored credentials need CAPACITY_SECRETS_KEY to be set on the API and worker.")
        nonce = os.urandom(12)
        ct = AESGCM(self.current).encrypt(nonce, plaintext.encode(), f"{purpose}|{tenant_id}".encode())
        return f"v1:{_kid(self.current)}:{base64.urlsafe_b64encode(nonce + ct).decode()}"

    def decrypt(self, token: str, purpose: str, tenant_id: str) -> str:
        try:
            ver, kid, body = token.split(":", 2)
        except ValueError:
            raise SecretsUnavailable("stored secret has an unknown format") from None
        if ver != "v1":
            raise SecretsUnavailable("stored secret has an unknown format")
        key = next((k for k in (self.current, self.old) if k is not None and hmac.compare_digest(_kid(k), kid)), None)
        if key is None:
            raise SecretsUnavailable("stored secret was encrypted with a key that is not configured")
        try:
            raw = base64.urlsafe_b64decode(body)
            return AESGCM(key).decrypt(raw[:12], raw[12:], f"{purpose}|{tenant_id}".encode()).decode()
        except Exception:  # noqa: BLE001 - never echo crypto internals
            raise SecretsUnavailable("stored secret could not be decrypted") from None


    def is_current(self, token: str) -> bool:
        """True when ``token`` was encrypted with the current key."""
        parts = (token or "").split(":", 2)
        return self.current is not None and len(parts) == 3 and hmac.compare_digest(parts[1], _kid(self.current))

    def reencrypt(self, token: str, purpose: str, tenant_id: str) -> str:
        """The same secret under the current key (review RA5-6). Unchanged if it already is."""
        if self.is_current(token):
            return token
        return self.encrypt(self.decrypt(token, purpose, tenant_id), purpose, tenant_id)


def key_id(token: str) -> str:
    """Short id of the key a stored value was encrypted with ("" if not recognised)."""
    parts = (token or "").split(":", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "v1" else ""


def vault_from(settings) -> Vault:
    return Vault(getattr(settings, "secrets_key", None), getattr(settings, "secrets_key_old", None))
