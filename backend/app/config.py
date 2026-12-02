"""Runtime configuration, read from environment variables.

Secure by default: authentication is ON unless explicitly disabled, and it can
only be disabled when APP_ENV=development.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str, default: str = "") -> list[str]:
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    env: str = "production"
    auth_disabled: bool = False
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    roles_claim: str = "roles"
    name_claim: str = "name"
    email_claim: str = "email"
    tenant_claim: str | None = None
    tenant_key: str = "default"
    database_url: str | None = None
    db_pool_max: int = 10
    cors_origins: list[str] = field(default_factory=list)
    allowed_hosts: list[str] = field(default_factory=lambda: ["*"])
    max_upload_bytes: int = 10 * 1024 * 1024
    max_body_bytes: int = 25 * 1024 * 1024
    rate_limit_per_minute: int = 600

    @property
    def is_dev(self) -> bool:
        return self.env == "development"


def load_settings() -> Settings:
    env = os.environ.get("APP_ENV", "production").strip().lower()
    auth_disabled = _bool("AUTH_DISABLED", False)
    if auth_disabled and env != "development":
        raise RuntimeError("AUTH_DISABLED=true is only permitted when APP_ENV=development")

    issuer = os.environ.get("OIDC_ISSUER") or None
    if not auth_disabled and not issuer:
        raise RuntimeError(
            "OIDC_ISSUER must be set (or run with APP_ENV=development AUTH_DISABLED=true locally)"
        )

    return Settings(
        env=env,
        auth_disabled=auth_disabled,
        oidc_issuer=issuer,
        oidc_audience=os.environ.get("OIDC_AUDIENCE") or None,
        oidc_jwks_url=os.environ.get("OIDC_JWKS_URL")
        or (f"{issuer.rstrip('/')}/.well-known/jwks.json" if issuer else None),
        roles_claim=os.environ.get("OIDC_ROLES_CLAIM", "roles"),
        name_claim=os.environ.get("OIDC_NAME_CLAIM", "name"),
        email_claim=os.environ.get("OIDC_EMAIL_CLAIM", "email"),
        tenant_claim=os.environ.get("OIDC_TENANT_CLAIM") or None,
        tenant_key=os.environ.get("TENANT_KEY", "default"),
        database_url=os.environ.get("DATABASE_URL") or None,
        db_pool_max=int(os.environ.get("DB_POOL_MAX", 10)),
        cors_origins=_list("CORS_ORIGINS", ""),
        allowed_hosts=_list("ALLOWED_HOSTS", "*" if env == "development" else "localhost"),
        max_upload_bytes=int(os.environ.get("MAX_UPLOAD_BYTES", 10 * 1024 * 1024)),
        max_body_bytes=int(os.environ.get("MAX_BODY_BYTES", 25 * 1024 * 1024)),
        rate_limit_per_minute=int(os.environ.get("RATE_LIMIT_PER_MINUTE", 600)),
    )
