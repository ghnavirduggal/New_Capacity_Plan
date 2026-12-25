"""Runtime configuration, read from environment variables.

Secure by default: authentication is ON unless explicitly disabled, and it can
only be disabled when APP_ENV=development.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field


def _bool(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


DEFAULT_TEAMS_HOSTS = ("webhook.office.com", "logic.azure.com", "api.powerplatform.com", "environment.api.powerplatform.com")


def _list(name: str, default: str = "") -> list[str]:
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    env: str = "production"
    auth_disabled: bool = False
    # Development only, with AUTH_DISABLED: the dev identity's roles (RC11-3 decision), e.g.
    # "capacity.viewer@Retail" to see the app as a viewer. Empty = tenant admin.
    dev_roles: tuple[str, ...] = ()
    # Local development only (AUTH_DISABLED): which dev identity the API acts as, so a
    # second API process can play a second admin and approve the first one's plan.
    dev_user: str = "local-dev"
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
    rate_limit_per_minute: int = 600          # per client address (behind the web proxy: see TRUSTED_PROXY_HOPS)
    rate_limit_per_user_per_minute: int = 600 # per signed-in user / API key, whatever address they use
    # Ceiling for signed-in requests per (tenant, client address) per minute, counted only after
    # the caller's own limit admitted them (RA8-1). None = 10 x rate_limit_per_minute; 0 = off.
    rate_limit_signed_in_per_address_per_minute: int | None = None
    notification_tests_per_minute: int = 1    # "Send a test message" per user (RA11-11); 0 = off
    # Requests in progress at once (RA11-5: one viewer's 45 parallel computes took every worker
    # thread and pool connection; another tenant waited 15 s). Checked at sign-in, before the
    # request takes a thread or a connection. 0 = off.
    # RA12-6 (decision): 4 per user, and per tenant at most half the database pool, so one tenant
    # never holds every connection. INFLIGHT_PER_TENANT is clamped to DB_POOL_MAX // 2.
    inflight_per_user: int = 4
    inflight_per_tenant: int = 5
    db_query_seconds: int = 30                # DB_QUERY_SECONDS: longest one database statement may run; 0 = no limit
    # Feeds & notifications (all off until configured; see README "Feeds & notifications").
    secrets_key: str | None = None            # CAPACITY_SECRETS_KEY: base64 32-byte key for credentials at rest
    secrets_key_old: str | None = None        # CAPACITY_SECRETS_KEY_OLD: previous key, decrypt-only (rotation)
    app_base_url: str = ""                    # APP_BASE_URL: links in messages, e.g. https://capacity.example.com
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from: str = ""
    smtp_tls: str = "starttls"                # starttls | ssl | none (none: unauthenticated local relay; no credentials outside dev)
    smtp_timeout: float = 15.0
    teams_allowed_hosts: list[str] = field(default_factory=lambda: list(DEFAULT_TEAMS_HOSTS))
    feeds_allow_http: bool = False            # FEEDS_ALLOW_HTTP: plain http:// pulls (local testing only)
    feeds_allow_private: bool = False         # FEEDS_ALLOW_PRIVATE_HOSTS: pulls/webhooks to private IPs (local testing only)
    feeds_max_bytes: int = 20 * 1024 * 1024
    feeds_timeout: float = 30.0               # FEEDS_TIMEOUT_SECONDS: longest wait for any one read
    feeds_total_seconds: float = 120.0        # FEEDS_TOTAL_SECONDS: longest a whole fetch may take (RA12-2)
    feeds_workers: int = 2                    # FEEDS_WORKERS: pulls the worker runs at once (one per tenant)
    worker_poll_seconds: int = 30
    notify_alerts_every_minutes: int = 360
    notify_max_idle_days: int = 30            # NOTIFY_MAX_IDLE_DAYS: no messages to people not signed in for this long

    @property
    def is_dev(self) -> bool:
        return self.env == "development"


def _inflight_caps(pool_max: int) -> dict:
    """In-flight caps tied to the database pool (review RA12-6: 8 per user and 24 per tenant
    against a pool of 10 let two viewers hold every connection). Per tenant at most half the pool
    (at least 1), so other tenants always find connections; per user no more than per tenant.
    0 still switches a cap off."""
    half = max(pool_max // 2, 1)
    per_user = int(os.environ.get("INFLIGHT_PER_USER", 4))
    raw_tenant = os.environ.get("INFLIGHT_PER_TENANT", "").strip()
    per_tenant = int(raw_tenant) if raw_tenant else half
    if per_tenant > half:
        per_tenant = half
    if per_tenant and per_user > per_tenant:
        per_user = per_tenant
    return {"inflight_per_user": per_user, "inflight_per_tenant": per_tenant}


def load_settings() -> Settings:
    env = os.environ.get("APP_ENV", "production").strip().lower()
    auth_disabled = _bool("AUTH_DISABLED")
    if auth_disabled and env != "development":
        raise RuntimeError("AUTH_DISABLED=true is only permitted when APP_ENV=development")

    issuer = os.environ.get("OIDC_ISSUER") or None
    if auth_disabled and issuer:
        # Someone configured sign-in but left the local switch on: every request would be
        # a tenant admin while the operator believes sign-in is enforced (review RA6-8).
        raise RuntimeError("AUTH_DISABLED=true cannot be combined with OIDC_ISSUER: remove AUTH_DISABLED "
                           "(and set APP_ENV=production) to enforce sign-in")
    if auth_disabled:
        logging.getLogger("capacity").warning(
            "SIGN-IN IS DISABLED (AUTH_DISABLED=true): every request is a tenant admin. Local development only; "
            "never expose this API or its web server on a network.")
    if not auth_disabled and not issuer:
        raise RuntimeError(
            "OIDC_ISSUER must be set (or run with APP_ENV=development AUTH_DISABLED=true locally)"
        )
    audience = (os.environ.get("OIDC_AUDIENCE") or "").strip() or None
    if not auth_disabled and not audience:
        # Without an audience check a token the identity provider issued for ANY other
        # application would be accepted here (round-3 review RA-5).
        raise RuntimeError(
            "OIDC_AUDIENCE must be set to this API's audience (the application ID URI / client id the "
            "identity provider puts in the 'aud' claim of access tokens for CAP-CONNECT)"
        )

    dev_user = re.sub(r"[^a-z0-9-]", "", (os.environ.get("DEV_USER") or "").strip().lower())[:40] or "local-dev"
    dev_roles = tuple(r.strip() for r in (os.environ.get("DEV_ROLES") or "").split(",") if r.strip())
    if dev_roles and not auth_disabled:
        raise RuntimeError("DEV_ROLES is only permitted with APP_ENV=development AUTH_DISABLED=true")
    return Settings(
        env=env,
        auth_disabled=auth_disabled,
        dev_user=dev_user if auth_disabled else "local-dev",
        dev_roles=dev_roles,
        oidc_issuer=issuer,
        oidc_audience=audience,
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
        rate_limit_per_user_per_minute=int(os.environ.get("RATE_LIMIT_PER_USER_PER_MINUTE", 600)),
        notification_tests_per_minute=int(os.environ.get("NOTIFICATION_TESTS_PER_MINUTE", 1)),
        **_inflight_caps(int(os.environ.get("DB_POOL_MAX", 10))),
        rate_limit_signed_in_per_address_per_minute=(
            int(os.environ["RATE_LIMIT_SIGNED_IN_PER_ADDRESS_PER_MINUTE"])
            if os.environ.get("RATE_LIMIT_SIGNED_IN_PER_ADDRESS_PER_MINUTE", "").strip() else None),
        **integration_settings(env),
    )


def integration_settings(env: str) -> dict:
    """Feeds, notifications and database time limit from the environment (shared by the API and the worker)."""
    allow_http = _bool("FEEDS_ALLOW_HTTP")
    allow_private = _bool("FEEDS_ALLOW_PRIVATE_HOSTS")
    if (allow_http or allow_private) and env != "development":
        raise RuntimeError("FEEDS_ALLOW_HTTP / FEEDS_ALLOW_PRIVATE_HOSTS are only permitted when APP_ENV=development")
    tls = os.environ.get("SMTP_TLS", "starttls").strip().lower()
    if tls not in ("starttls", "ssl", "none"):
        raise RuntimeError("SMTP_TLS must be starttls, ssl or none")
    if tls == "none" and env != "development" and (os.environ.get("SMTP_USERNAME") or os.environ.get("SMTP_PASSWORD")):
        # An unauthenticated local relay is fine; credentials over plain SMTP are not (RA-12).
        raise RuntimeError("SMTP credentials need SMTP_TLS=starttls or ssl (SMTP_TLS=none is only for an "
                           "unauthenticated local relay outside development)")
    return dict(
        db_query_seconds=min(max(int(os.environ.get("DB_QUERY_SECONDS") or 30), 0), 3600),
        secrets_key=os.environ.get("CAPACITY_SECRETS_KEY") or None,
        secrets_key_old=os.environ.get("CAPACITY_SECRETS_KEY_OLD") or None,
        app_base_url=os.environ.get("APP_BASE_URL", "").rstrip("/"),
        smtp_host=os.environ.get("SMTP_HOST") or None,
        smtp_port=int(os.environ.get("SMTP_PORT", 587)),
        smtp_username=os.environ.get("SMTP_USERNAME") or None,
        smtp_password=os.environ.get("SMTP_PASSWORD") or None,
        smtp_from=os.environ.get("SMTP_FROM", ""),
        smtp_tls=tls,
        smtp_timeout=float(os.environ.get("SMTP_TIMEOUT", 15)),
        teams_allowed_hosts=_list("TEAMS_ALLOWED_HOSTS", ",".join(DEFAULT_TEAMS_HOSTS)),
        feeds_allow_http=allow_http,
        feeds_allow_private=allow_private,
        feeds_max_bytes=int(os.environ.get("FEEDS_MAX_BYTES", 20 * 1024 * 1024)),
        feeds_timeout=float(os.environ.get("FEEDS_TIMEOUT_SECONDS", 30)),
        feeds_total_seconds=min(max(float(os.environ.get("FEEDS_TOTAL_SECONDS", 120)), 5.0), 3600.0),
        feeds_workers=min(max(int(os.environ.get("FEEDS_WORKERS", 2)), 1), 16),
        worker_poll_seconds=int(os.environ.get("WORKER_POLL_SECONDS", 30)),
        notify_alerts_every_minutes=int(os.environ.get("NOTIFY_ALERTS_EVERY_MINUTES", 360)),
        notify_max_idle_days=min(max(int(os.environ.get("NOTIFY_MAX_IDLE_DAYS", 30)), 1), 3650),
    )
