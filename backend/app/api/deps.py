import secrets
from urllib.parse import urlparse
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    decode_session_details,
    verify_csrf_token,
)
from app.models.entities import User


def is_trusted_request_origin(request: Request) -> bool:
    """Validate explicit Origin header on mutating cookie-authenticated requests."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    try:
        parsed = urlparse(origin.strip())
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    allowed = {o.lower() for o in settings.cors_origin_list}
    if normalized in allowed:
        return True
    # Allow explicit same-origin calls (scheme+host match)
    request_origin = f"{request.url.scheme.lower()}://{request.url.netloc.lower()}"
    return normalized == request_origin


def verify_mutating_csrf(
    request: Request,
    ks_csrf: str | None,
    x_csrf_token: str | None,
    session_id: str | None = None,
) -> None:
    if not is_trusted_request_origin(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Untrusted request origin.",
        )
    if (
        not ks_csrf
        or not x_csrf_token
        or not secrets.compare_digest(x_csrf_token, ks_csrf)
        or not verify_csrf_token(x_csrf_token, expected_sid=session_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing CSRF token.",
        )


def get_current_user_optional(
    db: Session = Depends(get_db),
    ks_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
) -> User | None:
    if not ks_session:
        return None
    details = decode_session_details(ks_session)
    if not details:
        return None
    uid, _ = details
    user = db.get(User, uid)
    if not user or not user.is_active:
        return None
    return user


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
    ks_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    ks_csrf: str | None = Cookie(default=None, alias=CSRF_COOKIE_NAME),
    x_csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
) -> User:
    if not ks_session:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    details = decode_session_details(ks_session)
    if not details:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    uid, sid = details
    user = db.get(User, uid)
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    # Enforce Origin + double-submit + signed session-bound CSRF on mutating cookie-authenticated requests
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        verify_mutating_csrf(request, ks_csrf, x_csrf_token, session_id=sid)
    return user
