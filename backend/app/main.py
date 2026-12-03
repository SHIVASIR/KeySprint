from contextlib import asynccontextmanager
import logging
from fastapi import Depends, FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1.router import api_v1_router
from app.core.config import settings
from app.core.database import Base, engine, get_db

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Ensure schema exists in local SQLite dev/test environments; production uses Alembic
    if settings.DATABASE_URL.startswith("sqlite"):
        if settings.ENVIRONMENT.strip().lower() == "production":
            logger.warning(
                "ENVIRONMENT=production is configured with SQLite DATABASE_URL; use PostgreSQL for persistent production deployments."
            )
        Base.metadata.create_all(bind=engine)
    if settings.ENVIRONMENT.strip().lower() == "production" and all(
        "localhost" in o or "127.0.0.1" in o for o in settings.cors_origin_list
    ):
        logger.warning(
            "ENVIRONMENT=production still uses localhost-only CORS_ORIGINS; set CORS_ORIGINS to your deployed frontend origin."
        )
    yield


app = FastAPI(
    title=settings.APP_NAME,
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-CSRF-Token"],
    expose_headers=["X-CSRF-Token"],
)

app.include_router(api_v1_router)


@app.get("/health", tags=["health"])
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception:
        logger.exception("Database health check failed")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "degraded",
                "service": "keysprint-api",
                "environment": settings.ENVIRONMENT,
                "database": "error",
            },
        )
    return {
        "status": "ok",
        "service": "keysprint-api",
        "environment": settings.ENVIRONMENT,
        "database": db_status,
    }
