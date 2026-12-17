"""Authenticated encryption and secret sanitization utilities for database-stored gateway config."""

from __future__ import annotations

import base64
import json
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings

from .conf import app_settings
from .exceptions import ProviderConfigurationError

CIPHER_PREFIX = "v1:"
_HKDF_SALT = b"django-iran-payment.db-secrets.v1"
_HKDF_INFO = b"fernet-aes128-hmac-sha256"

_SENSITIVE_KEY_TOKENS = (
    "secret",
    "password",
    "token",
    "api_key",
    "apikey",
    "merchant",
    "private",
    "signature",
    "cvv",
    "pin",
)


@lru_cache(maxsize=16)
def _normalize_fernet_key(raw_key: str | bytes) -> bytes:
    key_bytes = raw_key.encode("utf-8") if isinstance(raw_key, str) else bytes(raw_key)
    if not key_bytes:
        raise ProviderConfigurationError("Encryption key material cannot be empty.")
    try:
        decoded = base64.urlsafe_b64decode(key_bytes)
        if len(decoded) == 32 and base64.urlsafe_b64encode(decoded) == key_bytes:
            return key_bytes
    except Exception:
        pass
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=_HKDF_INFO,
    )
    return base64.urlsafe_b64encode(hkdf.derive(key_bytes))


def clear_cipher_cache() -> None:
    """Clear cached derived keys (used on settings reload or key rotation)."""
    _normalize_fernet_key.cache_clear()


def get_cipher() -> MultiFernet:
    """Build a MultiFernet cipher from IRAN_PAYMENT['ENCRYPTION_KEY'] or settings.SECRET_KEY."""
    configured = app_settings.ENCRYPTION_KEY
    if configured:
        raw_keys = [configured] if isinstance(configured, (str, bytes)) else list(configured)
    else:
        raw_keys = [settings.SECRET_KEY]

    fernets = []
    for raw_key in raw_keys:
        if raw_key:
            fernets.append(Fernet(_normalize_fernet_key(raw_key)))
    if not fernets:
        raise ProviderConfigurationError(
            "Cannot encrypt payment credentials: neither IRAN_PAYMENT['ENCRYPTION_KEY'] nor SECRET_KEY is set."
        )
    return MultiFernet(fernets)


def encrypt_json(data: dict[str, Any] | None) -> str:
    """Encrypt a dictionary as a versioned Fernet token."""
    if not data:
        return ""
    serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    token = get_cipher().encrypt(serialized).decode("ascii")
    return f"{CIPHER_PREFIX}{token}"


def decrypt_json(token: str | None) -> dict[str, Any]:
    """Decrypt a versioned Fernet token back into a dictionary."""
    if not token:
        return {}
    if isinstance(token, dict):
        return dict(token)
    raw = str(token)
    if not raw.startswith(CIPHER_PREFIX):
        raise ProviderConfigurationError("Encrypted credential payload has an unsupported format.")
    payload = raw[len(CIPHER_PREFIX) :].encode("ascii")
    try:
        decrypted = get_cipher().decrypt(payload)
        parsed = json.loads(decrypted.decode("utf-8"))
    except InvalidToken as exc:
        raise ProviderConfigurationError(
            "Unable to decrypt stored payment credentials. Check SECRET_KEY or IRAN_PAYMENT['ENCRYPTION_KEY']."
        ) from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProviderConfigurationError("Stored payment credentials are corrupted.") from exc
    if not isinstance(parsed, dict):
        raise ProviderConfigurationError("Stored payment credentials must decode to a JSON object.")
    return parsed


def mask_secret(value: Any, *, visible_tail: int = 4) -> str:
    """Return a masked display representation of a sensitive string."""
    text = str(value or "").strip()
    if not text:
        return ""
    if len(text) <= visible_tail + 2:
        return "•" * max(6, len(text))
    return ("•" * (len(text) - visible_tail)) + text[-visible_tail:]


def mask_card_number(card_number: str) -> str:
    """Mask a 16-digit bank card PAN to preserve only the first 6 and last 4 digits."""
    digits = "".join(ch for ch in str(card_number or "") if ch.isdigit())
    if len(digits) < 10:
        return mask_secret(digits)
    return f"{digits[:6]}{'*' * (len(digits) - 10)}{digits[-4:]}"


def sanitize_payload(data: Any) -> Any:
    """Recursively redact sensitive keys before saving payloads into transaction audit logs."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for key, value in data.items():
            lower_key = str(key).lower()
            if any(token in lower_key for token in _SENSITIVE_KEY_TOKENS):
                sanitized[key] = mask_secret(value) if value else ""
            elif "card" in lower_key and "last4" not in lower_key and isinstance(value, str) and len(value) >= 12:
                sanitized[key] = mask_card_number(value)
            else:
                sanitized[key] = sanitize_payload(value)
        return sanitized
    if isinstance(data, list):
        return [sanitize_payload(item) for item in data]
    if isinstance(data, tuple):
        return [sanitize_payload(item) for item in data]
    return data
