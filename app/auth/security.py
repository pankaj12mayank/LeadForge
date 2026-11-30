from __future__ import annotations

import hashlib
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from app.config import settings

_ph = PasswordHasher()


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return _ph.verify(hashed, password)
    except VerifyMismatchError:
        return False


def _serializers(salt: str) -> list[URLSafeTimedSerializer]:
    """Current key first, previous key second for zero-downtime rotation."""
    keys = [settings.SECRET_KEY]
    previous = getattr(settings, "SECRET_KEY_PREVIOUS", None)
    if previous and previous != settings.SECRET_KEY:
        keys.append(previous)
    return [URLSafeTimedSerializer(key, salt=salt) for key in keys]


def _dump(salt: str, payload) -> str:
    return _serializers(salt)[0].dumps(payload)


def _load(salt: str, token: str, max_age: int):
    for serializer in _serializers(salt):
        try:
            return serializer.loads(token, max_age=max_age)
        except (BadSignature, SignatureExpired, ValueError):
            continue
    return None


def create_session_token(
    user_id: int,
    org_id: int | None = None,
    session_version: int = 0,
) -> str:
    """Create a signed session scoped to the user's current session version."""
    return _dump(
        "leadforge-session",
        {
            "uid": user_id,
            "org_id": org_id,
            "sv": int(session_version),
            "purpose": "session",
        },
    )


def read_session_payload(token: str, max_age: int = 60 * 60 * 24 * 30) -> dict:
    data = _load("leadforge-session", token, max_age)
    if not isinstance(data, dict) or data.get("purpose", "session") != "session":
        return {}
    return data


def read_session_token(token: str, max_age: int = 60 * 60 * 24 * 30) -> int | None:
    data = read_session_payload(token, max_age=max_age)
    try:
        return int(data["uid"])
    except (KeyError, TypeError, ValueError):
        return None


def create_csrf_token(session_id: str) -> str:
    return _dump("leadforge-csrf", session_id)


def verify_csrf_token(token: str, session_id: str, max_age: int = 60 * 60 * 2) -> bool:
    return _load("leadforge-csrf", token, max_age) == session_id


RESET_MAX_AGE = 60 * 60  # 1 hour


def create_reset_token(user_id: int) -> tuple[str, str]:
    """Return (raw token, sha256 hash). Only the hash belongs in the database."""
    raw = _dump(
        "leadforge-password-reset",
        {"uid": user_id, "purpose": "reset", "jti": uuid.uuid4().hex},
    )
    return raw, hash_reset_token(raw)


def hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def read_reset_token(token: str, max_age: int = RESET_MAX_AGE) -> int | None:
    """Password reset tokens can never be consumed as session tokens."""
    data = _load("leadforge-password-reset", token, max_age)
    if not isinstance(data, dict) or data.get("purpose") != "reset":
        return None
    try:
        return int(data["uid"])
    except (KeyError, TypeError, ValueError):
        return None
