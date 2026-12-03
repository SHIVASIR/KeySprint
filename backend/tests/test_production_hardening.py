from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading
import time
from itsdangerous import TimestampSigner
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from starlette.requests import Request

import app.api.v1.races as races_module
from app.api.v1.races import process_race_finish
from app.core.config import Settings, settings
from app.core.rate_limit import get_client_ip, rate_limiter
from app.core.security import (
    _csrf_serializer,
    decode_session_details,
    generate_csrf_token,
    verify_csrf_token,
)
from app.models.entities import LeaderboardEntry, RaceParticipant, RaceRoom, TestResult, User


def _register_user(client, username: str, email: str, password: str = "StrongPass123!"):
    res = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": password},
    )
    assert res.status_code == 201
    return res


def test_cross_origin_csrf_header_delivery_and_origin_enforcement(client):
    # Cross-origin registration from trusted origin exposes X-CSRF-Token header & sets CORS headers
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "username": "cors_user",
            "email": "cors@example.com",
            "password": "StrongPass123!",
        },
        headers={"Origin": "http://localhost:5173"},
    )
    assert reg.status_code == 201
    assert reg.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert reg.headers.get("access-control-allow-credentials") == "true"
    assert "X-CSRF-Token" in reg.headers.get("access-control-expose-headers", "")

    header_csrf = reg.headers.get("X-CSRF-Token")
    assert header_csrf

    # Use X-CSRF-Token header obtained purely from HTTP response headers (simulating split origin without document.cookie)
    ok_patch = client.patch(
        "/api/v1/profile",
        json={"bio": "Cross-origin verified"},
        headers={
            "Origin": "http://localhost:5173",
            "X-CSRF-Token": header_csrf,
        },
    )
    assert ok_patch.status_code == 200
    assert ok_patch.json()["bio"] == "Cross-origin verified"

    # GET /auth/csrf refreshes/returns the same session-bound token
    csrf_res = client.get(
        "/api/v1/auth/csrf",
        headers={"Origin": "http://localhost:5173"},
    )
    assert csrf_res.status_code == 200
    assert csrf_res.json()["csrf_token"] == header_csrf

    # Untrusted Origin rejected even with valid CSRF token
    evil_patch = client.patch(
        "/api/v1/profile",
        json={"bio": "Evil origin"},
        headers={
            "Origin": "https://evil.example",
            "X-CSRF-Token": header_csrf,
        },
    )
    assert evil_patch.status_code == 403
    assert evil_patch.headers.get("access-control-allow-origin") is None

    # Authenticated logout rejects missing CSRF & untrusted origin
    bad_logout = client.post("/api/v1/auth/logout")
    assert bad_logout.status_code == 403

    good_logout = client.post(
        "/api/v1/auth/logout",
        headers={
            "Origin": "http://localhost:5173",
            "X-CSRF-Token": header_csrf,
        },
    )
    assert good_logout.status_code == 204

    # Guest unauthenticated logout succeeds cleanly
    guest_logout = client.post("/api/v1/auth/logout")
    assert guest_logout.status_code == 204


def test_cross_session_csrf_substitution_rejected(client):
    reg_a = _register_user(client, "user_alpha", "alpha@example.com")
    csrf_a = reg_a.headers["X-CSRF-Token"]
    client.cookies.clear()

    reg_b = _register_user(client, "user_beta", "beta@example.com")
    csrf_b = reg_b.headers["X-CSRF-Token"]
    assert csrf_a != csrf_b

    # Supplying User A's signed CSRF token (both header & mismatched cookie) under User B's session fails
    client.cookies.set("ks_csrf", csrf_a)
    forged = client.patch(
        "/api/v1/profile",
        json={"bio": "Cross-session token"},
        headers={"X-CSRF-Token": csrf_a},
    )
    assert forged.status_code == 403


def test_csrf_session_binding_edge_cases_and_signatures(client, monkeypatch):
    sid = "session-id-alpha"
    bound_token = generate_csrf_token(sid)
    assert verify_csrf_token(bound_token, expected_sid=sid) is True

    # Missing, empty, and mismatched session IDs must all fail when expected_sid is present
    missing_sid_token = _csrf_serializer.dumps({"nonce": "missing-sid-nonce"})
    empty_sid_token = generate_csrf_token(None)
    mismatched_sid_token = generate_csrf_token("session-id-other")

    assert verify_csrf_token(missing_sid_token, expected_sid=sid) is False
    assert verify_csrf_token(empty_sid_token, expected_sid=sid) is False
    assert verify_csrf_token(generate_csrf_token(""), expected_sid=sid) is False
    assert verify_csrf_token(mismatched_sid_token, expected_sid=sid) is False

    # Invalid signatures and expired tokens must fail
    assert verify_csrf_token(f"{bound_token}tamper", expected_sid=sid) is False
    assert verify_csrf_token("not-a-valid-token", expected_sid=sid) is False
    assert verify_csrf_token(f"{empty_sid_token}tamper", expected_sid=None) is False

    # Valid pre-authentication/guest CSRF token works when no session is expected
    preauth_res = client.get("/api/v1/auth/csrf")
    assert preauth_res.status_code == 200
    preauth_token = preauth_res.headers["X-CSRF-Token"]
    assert preauth_res.json()["csrf_token"] == preauth_token
    assert verify_csrf_token(preauth_token, expected_sid=None) is True

    # Register authenticates and binds session ID in ks_session + ks_csrf
    reg = _register_user(client, "csrf_bind_user", "csrfbind@example.com")
    bound_http_csrf = reg.headers["X-CSRF-Token"]
    details = decode_session_details(client.cookies.get("ks_session", ""))
    assert details and details[1]
    assert verify_csrf_token(bound_http_csrf, expected_sid=details[1]) is True

    # Pre-auth (empty sid) & missing-sid CSRF tokens are rejected once authenticated
    for forged_token in (preauth_token, missing_sid_token, f"{bound_http_csrf}bad"):
        client.cookies.set("ks_csrf", forged_token)
        rejected = client.patch(
            "/api/v1/profile",
            json={"bio": "Should not pass"},
            headers={"X-CSRF-Token": forged_token},
        )
        assert rejected.status_code == 403

    # Expired CSRF token is rejected both directly and over HTTP while session stays valid
    with monkeypatch.context() as m:
        m.setattr(
            TimestampSigner,
            "get_timestamp",
            lambda _self: int(time.time()) - settings.SESSION_MAX_AGE_SECONDS - 10,
        )
        expired_csrf = generate_csrf_token(details[1])

    assert verify_csrf_token(expired_csrf, expected_sid=details[1]) is False
    client.cookies.set("ks_csrf", expired_csrf)
    expired_res = client.patch(
        "/api/v1/profile",
        json={"bio": "Expired CSRF"},
        headers={"X-CSRF-Token": expired_csrf},
    )
    assert expired_res.status_code == 403

    # Restoring the valid session-bound CSRF token succeeds
    client.cookies.set("ks_csrf", bound_http_csrf)
    valid_res = client.patch(
        "/api/v1/profile",
        json={"bio": "Verified bound CSRF"},
        headers={"X-CSRF-Token": bound_http_csrf},
    )
    assert valid_res.status_code == 200
    assert valid_res.json()["bio"] == "Verified bound CSRF"


def test_settings_reject_wildcard_cors_and_insecure_samesite_none():
    with pytest.raises(ValidationError):
        Settings(ENVIRONMENT="development", CORS_ORIGINS="*")

    with pytest.raises(ValidationError):
        Settings(
            ENVIRONMENT="development",
            COOKIE_SAMESITE="none",
            COOKIE_SECURE=False,
        )

    prod_cross_origin = Settings(
        ENVIRONMENT="production",
        SECRET_KEY="s" * 48,
        COOKIE_SECURE=True,
        COOKIE_SAMESITE="none",
        CORS_ORIGINS="https://keysprint-web.example.com",
    )
    assert prod_cross_origin.COOKIE_SAMESITE == "none"


def _make_request(peer_host: str, headers: dict[str, str] | None = None) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": raw_headers,
        "client": (peer_host, 12345),
        "scheme": "https",
        "server": ("api.keysprint.test", 443),
    }
    return Request(scope)


def test_trusted_and_untrusted_proxy_ip_resolution(monkeypatch):
    monkeypatch.setattr(
        settings, "TRUSTED_PROXY_CIDRS", "127.0.0.1/32,10.0.0.0/8"
    )

    # Untrusted peer cannot spoof X-Forwarded-For
    spoofed = _make_request("198.51.100.77", {"X-Forwarded-For": "203.0.113.99"})
    assert get_client_ip(spoofed) == "198.51.100.77"

    # Trusted proxy strips right-to-left trusted hops and yields first untrusted client IP
    proxied = _make_request(
        "127.0.0.1", {"X-Forwarded-For": "1.1.1.1, 203.0.113.55, 10.2.3.4"}
    )
    assert get_client_ip(proxied) == "203.0.113.55"

    # Malformed X-Forwarded-For falls back safely to peer IP
    malformed = _make_request("127.0.0.1", {"X-Forwarded-For": "not-an-ip"})
    assert get_client_ip(malformed) == "127.0.0.1"


def test_rate_limit_isolates_clients_behind_trusted_proxy_and_blocks_spoofing(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "127.0.0.1/32,10.0.0.0/8")

    req_a = _make_request("127.0.0.1", {"X-Forwarded-For": "203.0.113.10"})
    req_b = _make_request("127.0.0.1", {"X-Forwarded-For": "203.0.113.11"})
    for _ in range(3):
        rate_limiter.check(f"login:{get_client_ip(req_a)}", limit=3, window_seconds=60)
    with pytest.raises(Exception):
        rate_limiter.check(f"login:{get_client_ip(req_a)}", limit=3, window_seconds=60)
    # Distinct proxied client still allowed
    rate_limiter.check(f"login:{get_client_ip(req_b)}", limit=3, window_seconds=60)

    # Untrusted peer spoofing header shares real IP bucket
    untrusted_1 = _make_request("198.51.100.40", {"X-Forwarded-For": "203.0.113.201"})
    untrusted_2 = _make_request("198.51.100.40", {"X-Forwarded-For": "203.0.113.202"})
    rate_limiter.check(f"login:{get_client_ip(untrusted_1)}", limit=1, window_seconds=60)
    with pytest.raises(Exception):
        rate_limiter.check(f"login:{get_client_ip(untrusted_2)}", limit=1, window_seconds=60)


def test_concurrent_race_finish_assigns_unique_placements_and_duplicate_is_idempotent(client):
    _register_user(client, "racer_one", "r1@example.com")
    client.cookies.clear()
    _register_user(client, "racer_two", "r2@example.com")

    prompt = "Deterministic typing accuracy wins races."
    started_at = datetime.now(timezone.utc) - timedelta(seconds=8)

    with races_module.SessionLocal() as db:
        u1 = db.scalar(select(User).where(User.username == "racer_one"))
        u2 = db.scalar(select(User).where(User.username == "racer_two"))
        assert u1 and u2
        room = RaceRoom(
            code="CONCROOM0001",
            invite_token="conc-invite-token-1234567890",
            host_user_id=u1.id,
            status="active",
            difficulty="easy",
            is_private=True,
            prompt_text=prompt,
            started_at=started_at,
        )
        db.add(room)
        db.flush()
        for uid in (u1.id, u2.id):
            db.add(
                RaceParticipant(
                    room_id=room.id,
                    user_id=uid,
                    is_ready=True,
                    chars_typed=len(prompt) - 5,
                    progress=90,
                    progress_updates_count=3,
                    progress_intervals_json=[
                        {"second": 3, "chars": 15, "interval_wpm": 60.0, "wpm": 60.0},
                        {"second": 6, "chars": len(prompt) - 5, "interval_wpm": 62.0, "wpm": 61.0},
                    ],
                    last_progress_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                )
            )
        db.commit()
        room_id, u1_id, u2_id = room.id, u1.id, u2.id

    barrier = threading.Barrier(2)

    def _finish_as(uid: str):
        barrier.wait(timeout=5)
        with races_module.SessionLocal() as thread_db:
            return process_race_finish(thread_db, room_id, uid, prompt)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_finish_as, u1_id)
        f2 = pool.submit(_finish_as, u2_id)
        _, err1 = f1.result(timeout=10)
        _, err2 = f2.result(timeout=10)

    assert err1 is None
    assert err2 is None

    with races_module.SessionLocal() as db:
        parts = db.scalars(
            select(RaceParticipant).where(RaceParticipant.room_id == room_id)
        ).all()
        placements = sorted(p.placement for p in parts if p.placement is not None)
        assert placements == [1, 2]
        final_room = db.get(RaceRoom, room_id)
        assert final_room and final_room.status == "finished"

    # Duplicate finish for completed race is rejected cleanly without extra records
    with races_module.SessionLocal() as db:
        _, dup_err = process_race_finish(db, room_id, u1_id, prompt)
        assert dup_err is not None
        assert db.query(TestResult).filter(TestResult.user_id == u1_id).count() == 1
        assert db.query(LeaderboardEntry).filter(LeaderboardEntry.user_id == u1_id).count() == 1


def test_race_finish_transaction_rolls_back_atomically_on_failure(client, monkeypatch):
    _register_user(client, "rollback_user", "rb@example.com")
    prompt = "Atomic transactions protect competitive state."

    with races_module.SessionLocal() as db:
        u = db.scalar(select(User).where(User.username == "rollback_user"))
        assert u
        room = RaceRoom(
            code="RBROOM0001",
            invite_token="rb-invite-token-1234567890",
            host_user_id=u.id,
            status="active",
            difficulty="easy",
            is_private=True,
            prompt_text=prompt,
            started_at=datetime.now(timezone.utc) - timedelta(seconds=6),
        )
        db.add(room)
        db.flush()
        db.add(
            RaceParticipant(
                room_id=room.id,
                user_id=u.id,
                is_ready=True,
                chars_typed=len(prompt) - 5,
                progress=90,
                progress_updates_count=3,
                progress_intervals_json=[
                    {"second": 2, "chars": 15, "interval_wpm": 55.0, "wpm": 55.0},
                    {"second": 5, "chars": len(prompt) - 5, "interval_wpm": 58.0, "wpm": 56.5},
                ],
                last_progress_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
        )
        db.commit()
        room_id, uid = room.id, u.id

    def _boom(*_args, **_kwargs):
        raise RuntimeError("Simulated DB hook failure")

    monkeypatch.setattr(races_module, "evaluate_achievements", _boom)

    with races_module.SessionLocal() as db:
        with pytest.raises(RuntimeError):
            process_race_finish(db, room_id, uid, prompt)

    with races_module.SessionLocal() as db:
        part = db.scalar(
            select(RaceParticipant).where(
                RaceParticipant.room_id == room_id,
                RaceParticipant.user_id == uid,
            )
        )
        assert part and part.finished is False and part.placement is None
        assert db.query(TestResult).filter(TestResult.user_id == uid).count() == 0
        assert db.query(LeaderboardEntry).filter(LeaderboardEntry.user_id == uid).count() == 0


def test_composite_client_record_ids_fit_schema_and_persist_without_truncation(client):
    from app.data.curriculum import DEFAULT_CHALLENGES

    col_limit = TestResult.__table__.c.client_record_id.type.length
    assert col_limit is not None and col_limit >= 160

    _register_user(client, "long_id_user", "longid@example.com")
    prompt = "Schema column widths must safely store untruncated composite identifiers."

    with races_module.SessionLocal() as db:
        u = db.scalar(select(User).where(User.username == "long_id_user"))
        assert u and len(u.id) == 36
        room = RaceRoom(
            code="LONGIDROOM0001",
            invite_token="longid-invite-token-1234567890",
            host_user_id=u.id,
            status="active",
            difficulty="easy",
            is_private=True,
            prompt_text=prompt,
            started_at=datetime.now(timezone.utc) - timedelta(seconds=8),
        )
        db.add(room)
        db.flush()
        assert len(room.id) == 36
        db.add(
            RaceParticipant(
                room_id=room.id,
                user_id=u.id,
                is_ready=True,
                chars_typed=len(prompt) - 5,
                progress=93,
                progress_updates_count=3,
                progress_intervals_json=[
                    {"second": 3, "chars": 20, "interval_wpm": 65.0, "wpm": 65.0},
                    {"second": 6, "chars": len(prompt) - 5, "interval_wpm": 66.0, "wpm": 65.5},
                ],
                last_progress_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
        )
        db.commit()
        room_id, uid = room.id, u.id

    with races_module.SessionLocal() as db:
        snapshot, err = process_race_finish(db, room_id, uid, prompt)
        assert err is None and snapshot is not None

        race_res = db.scalar(
            select(TestResult).where(TestResult.user_id == uid, TestResult.mode == "race")
        )
        assert race_res is not None
        expected_race_cid = f"race-{room_id}-{uid}"
        assert len(expected_race_cid) == 78
        assert race_res.client_record_id == expected_race_cid
        assert len(race_res.client_record_id) <= col_limit

        # Verify all default challenge composite IDs (65-71 chars) and max-width IDs (139 chars) fit cleanly
        longest_slug = max((c["slug"] for c in DEFAULT_CHALLENGES), key=len)
        max_default_challenge_cid = f"challenge-{longest_slug}-{'a' * 32}"
        worst_case_challenge_cid = f"challenge-{'s' * 64}-{'j' * 64}"
        assert len(max_default_challenge_cid) > 64
        assert len(max_default_challenge_cid) <= col_limit
        assert len(worst_case_challenge_cid) == 139 <= col_limit

        db.add(
            TestResult(
                user_id=uid,
                client_record_id=worst_case_challenge_cid,
                mode="challenge",
                category=longest_slug,
                difficulty="hard",
                duration_seconds=12.0,
                gross_wpm=80.0,
                net_wpm=80.0,
                accuracy=100.0,
                consistency=95.0,
                correct_chars=100,
                incorrect_chars=0,
                total_chars=100,
                verified_competitive=True,
                imported_from_guest=False,
            )
        )
        db.commit()

        saved_ch = db.scalar(
            select(TestResult).where(
                TestResult.user_id == uid,
                TestResult.client_record_id == worst_case_challenge_cid,
            )
        )
        assert saved_ch is not None
        assert saved_ch.client_record_id == worst_case_challenge_cid


def test_health_endpoint_verifies_database_and_fails_closed_when_unavailable(client):
    from fastapi import HTTPException
    from app.core.database import get_db
    from app.main import app

    ok = client.get("/health")
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"

    class _BrokenSession:
        def execute(self, *_args, **_kwargs):
            raise RuntimeError("Simulated DB outage")

        def close(self):
            pass

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = lambda: _BrokenSession()
    try:
        degraded = client.get("/health")
        assert degraded.status_code == 503
        assert degraded.json()["status"] == "degraded"
        assert degraded.json()["database"] == "error"
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)

    # Redis unreachable falls back cleanly to in-memory limiter without hanging
    class _FailingRedis:
        def incr(self, _key):
            raise ConnectionError("Redis unreachable")

    rate_limiter._redis = _FailingRedis()
    try:
        rate_limiter.check("fallback_scope:127.0.0.1", limit=1, window_seconds=60)
        with pytest.raises(HTTPException):
            rate_limiter.check("fallback_scope:127.0.0.1", limit=1, window_seconds=60)
    finally:
        rate_limiter._redis = None
