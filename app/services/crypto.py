"""Reversible encryption for system provider secrets.

The Fernet key is derived from SECRET_KEY so no second secret has to be stored.
Ciphertext is safe to keep in the database; plaintext never reaches templates,
audit logs, or API responses except on an explicit admin reveal action.
"""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


@lru_cache(maxsize=1)
def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.SECRET_KEY.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return None


def mask_secret(value: str | None) -> str:
    """Return a short non-reversible preview. Empty values are explicit."""
    if not value:
        return "Not configured"
    visible = value[:3] if len(value) > 6 else value[:1]
    return f"{visible}{'•' * 8}"
