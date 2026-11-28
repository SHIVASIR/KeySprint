import secrets
from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, is_trusted_request_origin, verify_mutating_csrf
from app.core.config import settings
from app.core.database import get_db
from app.core.rate_limit import enforce_rate_limit
from app.core.security import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    create_session_token,
    decode_session_details,
    generate_csrf_token,
    hash_password,
    verify_csrf_token,
    verify_password,
)
from app.models.entities import Profile, User, UserPreference
from app.schemas.api import LoginRequest, RegisterRequest, UserResponse

router = APIRouter(prefix="/auth", tags=["auth"])


def _cookie_kwargs() -> dict:
    kwargs: dict = {
        "samesite": settings.COOKIE_SAMESITE,
        "secure": settings.COOKIE_SECURE,
        "path": "/",
    }
    if settings.COOKIE_DOMAIN:
        kwargs["domain"] = settings.COOKIE_DOMAIN
    return kwargs


def clear_auth_cookies(response: Response) -> None:
    kwargs = _cookie_kwargs()
    response.delete_cookie(SESSION_COOKIE_NAME, **kwargs)
    response.delete_cookie(CSRF_COOKIE_NAME, **kwargs)


def _set_csrf_cookie_and_header(response: Response, csrf_token: str) -> str:
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        max_age=settings.SESSION_MAX_AGE_SECONDS,
        **_cookie_kwargs(),
    )
    response.headers["X-CSRF-Token"] = csrf_token
    return csrf_token


def _set_auth_cookies(response: Response, user_id: str) -> str:
    sid = secrets.token_hex(16)
    session_token = create_session_token(user_id, session_id=sid)
    csrf_token = generate_csrf_token(session_id=sid)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session_token,
        httponly=True,
        max_age=settings.SESSION_MAX_AGE_SECONDS,
        **_cookie_kwargs(),
    )
    return _set_csrf_cookie_and_header(response, csrf_token)


def _to_user_response(user: User) -> UserResponse:
    p = user.profile
    return UserResponse(
        id=user.id,
        username=user.username,
        email=user.email,
        display_name=p.display_name if p else user.username,
        bio=p.bio if p else "",
        preferred_layout=p.preferred_layout if p else "qwerty-ansi",
        is_public=p.is_public if p else True,
        show_stats=p.show_stats if p else True,
        show_achievements=p.show_achievements if p else True,
        show_race_history=p.show_race_history if p else True,
        created_at=user.created_at,
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(enforce_rate_limit("auth_register", limit=15, window_seconds=60))],
)
def register(
    request: Request,
    payload: RegisterRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> UserResponse:
    if not is_trusted_request_origin(request):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Untrusted request origin.")

    normalized_username = payload.username.strip().lower()
    normalized_email = payload.email.strip().lower()

    existing = db.scalar(
        select(User).where(
            or_(User.username == normalized_username, User.email == normalized_email)
        )
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email is already registered.",
        )

    user = User(
        username=normalized_username,
        email=normalized_email,
        password_hash=hash_password(payload.password),
    )
    user.profile = Profile(display_name=(payload.display_name or payload.username).strip())
    user.preferences = UserPreference(theme="dark", settings_json={})

    db.add(user)
    db.commit()
    db.refresh(user)

    _set_auth_cookies(response, user.id)
    return _to_user_response(user)


@router.post(
    "/login",
    response_model=UserResponse,
    dependencies=[Depends(enforce_rate_limit("auth_login", limit=20, window_seconds=60))],
)
def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> UserResponse:
    if not is_trusted_request_origin(request):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Untrusted request origin.")

    ident = payload.identifier.strip().lower()
    user = db.scalar(
        select(User).where(or_(User.username == ident, User.email == ident))
    )
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password.",
        )

    _set_auth_cookies(response, user.id)
    return _to_user_response(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    ks_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    ks_csrf: str | None = Cookie(default=None, alias=CSRF_COOKIE_NAME),
    x_csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
) -> None:
    if ks_session:
        details = decode_session_details(ks_session)
        sid = details[1] if details else None
        verify_mutating_csrf(request, ks_csrf, x_csrf_token, session_id=sid)
    clear_auth_cookies(response)


@router.get("/csrf")
def get_csrf_token(
    response: Response,
    ks_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    ks_csrf: str | None = Cookie(default=None, alias=CSRF_COOKIE_NAME),
) -> dict[str, str]:
    details = decode_session_details(ks_session) if ks_session else None
    sid = details[1] if details else None
    if ks_csrf and verify_csrf_token(ks_csrf, expected_sid=sid):
        response.headers["X-CSRF-Token"] = ks_csrf
        return {"csrf_token": ks_csrf}
    token = _set_csrf_cookie_and_header(response, generate_csrf_token(session_id=sid))
    return {"csrf_token": token}


@router.get("/me", response_model=UserResponse)
def me(
    response: Response,
    current_user: User = Depends(get_current_user),
    ks_session: str | None = Cookie(default=None, alias=SESSION_COOKIE_NAME),
    ks_csrf: str | None = Cookie(default=None, alias=CSRF_COOKIE_NAME),
) -> UserResponse:
    details = decode_session_details(ks_session) if ks_session else None
    sid = details[1] if details else None
    if ks_csrf and verify_csrf_token(ks_csrf, expected_sid=sid):
        response.headers["X-CSRF-Token"] = ks_csrf
    else:
        _set_csrf_cookie_and_header(response, generate_csrf_token(session_id=sid))
    return _to_user_response(current_user)
