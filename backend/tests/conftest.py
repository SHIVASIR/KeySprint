import os
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

test_db_url = os.environ.get("TEST_DATABASE_URL", "sqlite://")
os.environ["DATABASE_URL"] = test_db_url
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-suite"

from app.core.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402

if test_db_url.startswith("sqlite"):
    TEST_ENGINE = create_engine(
        test_db_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
else:
    TEST_ENGINE = create_engine(test_db_url, pool_pre_ping=True)

TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=TEST_ENGINE)


@pytest.fixture(autouse=True)
def setup_test_db():
    Base.metadata.drop_all(bind=TEST_ENGINE)
    Base.metadata.create_all(bind=TEST_ENGINE)

    def _override_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    import app.api.v1.races as races_module
    from app.core.rate_limit import rate_limiter

    races_module.SessionLocal = TestingSessionLocal
    rate_limiter._buckets.clear()
    if rate_limiter._redis is not None:
        try:
            for key in rate_limiter._redis.scan_iter("ks:rl:*"):
                rate_limiter._redis.delete(key)
        except Exception:
            pass

    yield
    app.dependency_overrides.clear()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def auth_headers(client: TestClient) -> dict[str, str]:
    csrf = client.cookies.get("ks_csrf", "")
    return {"X-CSRF-Token": csrf} if csrf else {}
