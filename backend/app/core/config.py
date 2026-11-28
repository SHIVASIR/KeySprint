import ipaddress
from typing import Literal
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_SECRET_KEYS = {
    "",
    "dev-insecure-change-me-in-production-keysprint-secret",
    "replace-with-a-secure-random-secret-in-production",
    "change-me-in-production",
    "change-me-to-a-64-char-random-secret-key",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "KeySprint API"
    ENVIRONMENT: str = "development"
    SECRET_KEY: str = "dev-insecure-change-me-in-production-keysprint-secret"
    DATABASE_URL: str = "sqlite:///./keysprint.db"
    REDIS_URL: str | None = None
    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"
    COOKIE_SECURE: bool = False
    COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"
    COOKIE_DOMAIN: str | None = None
    TRUSTED_PROXY_CIDRS: str = "127.0.0.1/32,::1/128"
    SESSION_MAX_AGE_SECONDS: int = 60 * 60 * 24 * 14  # 14 days
    RATE_LIMIT_REQUESTS: int = 120
    RATE_LIMIT_WINDOW_SECONDS: int = 60

    @model_validator(mode="before")
    @classmethod
    def normalize_cookie_fields(cls, values: object) -> object:
        if isinstance(values, dict):
            samesite = values.get("COOKIE_SAMESITE")
            if isinstance(samesite, str):
                values["COOKIE_SAMESITE"] = samesite.strip().lower()
            domain = values.get("COOKIE_DOMAIN")
            if isinstance(domain, str) and not domain.strip():
                values["COOKIE_DOMAIN"] = None
        return values

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        if "*" in self.cors_origin_list:
            raise ValueError(
                "Wildcard '*' cannot be used in CORS_ORIGINS with credentialed session authentication."
            )

        # Validate trusted proxy CIDRs eagerly at startup
        _ = self.trusted_proxy_networks

        if self.COOKIE_SAMESITE == "none" and not self.COOKIE_SECURE:
            raise ValueError(
                "COOKIE_SECURE must be True when COOKIE_SAMESITE=none."
            )

        if self.ENVIRONMENT.strip().lower() == "production":
            if self.SECRET_KEY.strip() in INSECURE_SECRET_KEYS or len(self.SECRET_KEY.strip()) < 32:
                raise ValueError(
                    "SECRET_KEY must be set to a strong random value (at least 32 characters) in production."
                )
            if not self.COOKIE_SECURE:
                raise ValueError(
                    "COOKIE_SECURE must be True when ENVIRONMENT=production."
                )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def trusted_proxy_networks(
        self,
    ) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for entry in self.TRUSTED_PROXY_CIDRS.split(","):
            raw = entry.strip()
            if not raw:
                continue
            nets.append(ipaddress.ip_network(raw, strict=False))
        return tuple(nets)


settings = Settings()
