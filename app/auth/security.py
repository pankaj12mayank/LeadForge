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


_serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="leadforge-session")


def create_session_token(
    user_id: int,
    org_id: int | None = None,
    session_version: int = 0,
) -> str:
    """Create a signed session scoped to the user's current session version."""
    return _serializer.dumps(
        {
            "uid": user_id,
            "org_id": org_id,
            "sv": int(session_version),
            "purpose": "session",
        }
    )


def read_session_payload(token: str, max_age: int = 60 * 60 * 24 * 30) -> dict:
    try:
        data = _serializer.loads(token, max_age=max_age)
        if not isinstance(data, dict) or data.get("purpose", "session") != "session":
            return {}
        return data
    except (BadSignature, SignatureExpired, ValueError):
        return {}


def read_session_token(token: str, max_age: int = 60 * 60 * 24 * 30) -> int | None:
    data = read_session_payload(token, max_age=max_age)
    try:
        return int(data["uid"])
    except (KeyError, TypeError, ValueError):
        return None


_csrf = URLSafeTimedSerializer(settings.SECRET_KEY, salt="leadforge-csrf")


def create_csrf_token(session_id: str) -> str:
    return _csrf.dumps(session_id)


def verify_csrf_token(token: str, session_id: str, max_age: int = 60 * 60 * 2) -> bool:
    try:
        val = _csrf.loads(token, max_age=max_age)
        return val == session_id
    except (BadSignature, SignatureExpired):
        return False


_reset_serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="leadforge-password-reset")
RESET_MAX_AGE = 60 * 60  # 1 hour


def create_reset_token(user_id: int) -> tuple[str, str]:
    """Return (raw token, sha256 hash). Only the hash belongs in the database."""
    raw = _reset_serializer.dumps(
        {"uid": user_id, "purpose": "reset", "jti": uuid.uuid4().hex}
    )
    return raw, hash_reset_token(raw)


def hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def read_reset_token(token: str, max_age: int = RESET_MAX_AGE) -> int | None:
    """Password reset tokens can never be consumed as session tokens."""
    try:
        data = _reset_serializer.loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired, ValueError):
        return None
    if not isinstance(data, dict) or data.get("purpose") != "reset":
        return None
    try:
        return int(data["uid"])
    except (KeyError, TypeError, ValueError):
        return None
