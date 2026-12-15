"""Regression tests for review RA6-8: sign-in cannot be half-configured, and the pilot
compose override really enforces sign-in, TLS and non-default passwords."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
import yaml

from app.config import load_settings

ROOT = Path(__file__).resolve().parents[2]


def _env(monkeypatch, **kv):
    for k in ("APP_ENV", "AUTH_DISABLED", "OIDC_ISSUER", "OIDC_AUDIENCE", "TENANT_KEY", "DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DATABASE_URL", "host=db dbname=capacity user=capacity_app")
    for k, v in kv.items():
        monkeypatch.setenv(k, v)


def test_auth_disabled_is_refused_with_an_oidc_issuer(monkeypatch):
    _env(monkeypatch, APP_ENV="development", AUTH_DISABLED="true", OIDC_ISSUER="https://idp.example.test/", TENANT_KEY="t")
    with pytest.raises(RuntimeError, match="cannot be combined with OIDC_ISSUER"):
        load_settings()


def test_auth_disabled_logs_a_loud_warning(monkeypatch, caplog):
    _env(monkeypatch, APP_ENV="development", AUTH_DISABLED="true", TENANT_KEY="t")
    with caplog.at_level(logging.WARNING, logger="capacity"):
        assert load_settings().auth_disabled
    assert "SIGN-IN IS DISABLED" in caplog.text


def _compose(name):
    return yaml.safe_load((ROOT / name).read_text())["services"]


def test_pilot_override_enforces_sign_in_tls_and_passwords():
    text = (ROOT / "docker-compose.pilot.yml").read_text()
    pilot = yaml.safe_load(text.replace("!override", "").replace("!reset", ""))["services"]
    api = pilot["api"]["environment"]
    assert api["APP_ENV"] == "production" and str(api["AUTH_DISABLED"]).lower() == "false"
    for var in ("OIDC_ISSUER", "OIDC_AUDIENCE", "CAP_HOST", "POSTGRES_PASSWORD", "CAPACITY_APP_PASSWORD"):
        assert "${" + var + ":?" in text, var          # compose refuses to start until set
    assert "local-only-change-me" not in text and "local-app-only" not in text
    assert pilot["web"]["build"]["args"]["NEXT_PUBLIC_AUTH_DISABLED"] == "false"
    assert pilot["worker"]["environment"]["APP_ENV"] == "production"
    ports = pilot["proxy"]["ports"]
    assert "443:443" in ports and "80:80" in ports and "ports: !override" in text
    assert "caddy_data:/data" in pilot["proxy"]["volumes"]
    caddy = (ROOT / "deploy" / "Caddyfile.pilot").read_text()
    assert "auto_https off" not in caddy and "{$CAP_HOST}" in caddy


def test_local_stack_stays_local_and_says_how_to_pilot():
    local = _compose("docker-compose.yml")
    assert local["proxy"]["ports"] == ["127.0.0.1:3000:8080"]
    readme = (ROOT / "README.md").read_text()
    caddy = (ROOT / "deploy" / "Caddyfile").read_text()
    assert "docker-compose.pilot.yml" in readme and "docker-compose.pilot.yml" in caddy
    assert "replace \":8080\" with the host name" not in caddy
