import secrets
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.core.config import settings

_ph = PasswordHasher()
_serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="keysprint-session-v1")
_csrf_serializer = URLSafeTimedSerializer(settings.SECRET_KEY, salt="keysprint-csrf-v1")

SESSION_COOKIE_NAME = "ks_session"
CSRF_COOKIE_NAME = "ks_csrf"


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def create_session_token(user_id: str, session_id: str | None = None) -> str:
    sid = session_id or secrets.token_hex(16)
    return _serializer.dumps({"uid": user_id, "sid": sid})


def decode_session_details(token: str) -> tuple[str, str | None] | None:
    try:
        data = _serializer.loads(token, max_age=settings.SESSION_MAX_AGE_SECONDS)
        if not isinstance(data, dict):
            return None
        uid = data.get("uid")
        sid = data.get("sid")
        if not uid:
            return None
        return (str(uid), str(sid) if sid else None)
    except (BadSignature, SignatureExpired):
        return None


def decode_session_token(token: str) -> str | None:
    details = decode_session_details(token)
    return details[0] if details else None


def generate_csrf_token(session_id: str | None = None) -> str:
    return _csrf_serializer.dumps(
        {"sid": session_id or "", "nonce": secrets.token_urlsafe(12)}
    )


def verify_csrf_token(token: str, expected_sid: str | None = None) -> bool:
    try:
        data = _csrf_serializer.loads(token, max_age=settings.SESSION_MAX_AGE_SECONDS)
    except (BadSignature, SignatureExpired):
        return False
    if not isinstance(data, dict):
        return False
    raw_sid = data.get("sid")
    token_sid = raw_sid if isinstance(raw_sid, str) else ""
    if expected_sid:
        if not token_sid:
            return False
        return secrets.compare_digest(token_sid, expected_sid)
    return True
