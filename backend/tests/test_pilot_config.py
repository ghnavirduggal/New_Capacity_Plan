"""Regression tests for review RA6-8: sign-in cannot be half-configured, and the pilot
compose override really enforces sign-in, TLS and non-default passwords."""

from __future__ import annotations

import logging
import re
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


# nginx in place of Caddy (organisations where Caddy is not allowed): same guarantees.
NGINX = ROOT / "deploy" / "nginx"


def _no_tags(name):
    text = (ROOT / name).read_text()
    return text, yaml.safe_load(text.replace("!override", "").replace("!reset", ""))["services"]["proxy"]


def test_nginx_replaces_the_client_address_instead_of_trusting_it():
    proxy = (NGINX / "proxy_web.conf").read_text()
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in proxy
    assert "proxy_add_x_forwarded_for" not in proxy           # would keep the client's own entries
    assert "proxy_pass $web;" in proxy and "set $web http://web:3000;" in proxy


def test_nginx_body_cap_matches_the_web_tier_and_streams():
    web_cap = int(_compose("docker-compose.yml")["web"]["environment"]["MAX_BODY_BYTES"])
    for site in ("local", "pilot"):
        conf = (NGINX / site / "cap.conf.template").read_text()
        assert "client_max_body_size 25m;" in conf and 25 * 1024 * 1024 == web_cap, site
        assert "include /etc/nginx/locations.conf;" in conf, site
    proxy = (NGINX / "proxy_web.conf").read_text()
    # /tmp is memory inside the container's limit: uploads and downloads are not spooled there.
    assert "proxy_request_buffering off;" in proxy and "proxy_max_temp_file_size 0;" in proxy


def test_nginx_pilot_is_tls_only_for_the_pilot_host():
    conf = (NGINX / "pilot" / "cap.conf.template").read_text()
    assert "return 301 https://${CAP_HOST}$request_uri;" in conf
    assert "ssl_reject_handshake on;" in conf and "server_name ${CAP_HOST};" in conf
    assert "ssl_protocols TLSv1.2 TLSv1.3;" in conf
    text, proxy = _no_tags("docker-compose.pilot-nginx.yml")
    assert proxy["ports"] == ["80:8080", "443:8443"] and "ports: !override" in text
    assert "cap_add: !reset []" in text                         # no privileged ports inside
    assert "cap_certs:/etc/nginx/certs:ro" in proxy["volumes"]     # owner 101, mode 400 (RC7-2)
    # A key kept in the checkout is never committed: also the recipe's $PWD/private.key (B10-2).
    assert {"deploy/certs/", "*.pem", "*.key"} <= set((ROOT / ".gitignore").read_text().splitlines())


def test_nginx_local_stays_local_and_images_are_pinned():
    text, proxy = _no_tags("docker-compose.nginx.yml")
    assert "ports" not in proxy                                  # keeps 127.0.0.1:3000 from the base file
    assert "8443" not in (NGINX / "local" / "cap.conf.template").read_text()
    for name in ("docker-compose.nginx.yml", "docker-compose.pilot-nginx.yml"):
        text, proxy = _no_tags(name)
        assert proxy["build"]["context"] == "./deploy/images/nginx" and "build: !override" in text, name
        # Empty default: the base pinned in the Dockerfile (RA8-5), from the maintained namespace
        # (RA7-3: nginxinc/nginx-unprivileged is archived).
        assert proxy["build"]["args"]["NGINX_IMAGE"] == "${NGINX_IMAGE:-}", name
        assert "FROM nginx/nginx-unprivileged:" in (ROOT / "deploy" / "images" / "nginx" / "Dockerfile").read_text()
        assert "./deploy/nginx/locations.conf:/etc/nginx/locations.conf:ro" in proxy["volumes"], name
        assert proxy["tmpfs"] == ["/tmp", "/etc/nginx/conf.d"], name


def test_nginx_api_errors_are_json():
    """nginx's own 413/502/503/504 answers to API calls are JSON {detail} (RC7-1); pages keep HTML."""
    loc = (NGINX / "locations.conf").read_text()
    api = loc[loc.index("location /api/ {"):loc.index("}", loc.index("location /api/ {"))]
    assert "error_page 413 @too_large;" in api and "error_page 502 503 504 @unavailable;" in api
    for name in ("@too_large", "@unavailable"):
        block = loc[loc.index(f"location {name} {{"):]
        block = block[:block.index("}")]
        assert "default_type application/json;" in block and '{"detail":' in block, name
    assert "Retry-After" in loc


def test_front_doors_take_the_client_address_from_a_trusted_balancer_only():
    """A balancer in front (RA7-6): only its range is trusted, the default trusts nobody, and the
    web tier still receives exactly one address."""
    nginx = (NGINX / "pilot" / "cap.conf.template").read_text()
    assert "set_real_ip_from ${TRUSTED_LB_CIDR};" in nginx and "real_ip_recursive on;" in nginx
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in (NGINX / "proxy_web.conf").read_text()
    caddy = (ROOT / "deploy" / "Caddyfile.pilot").read_text()
    assert "trusted_proxies static {$TRUSTED_LB_CIDR:127.0.0.1/32}" in caddy
    assert "header_up X-Forwarded-For {client_ip}" in caddy
    assert "trusted_proxies_strict" in caddy      # right-most untrusted entry, not the client's own
    for name in ("docker-compose.pilot.yml", "docker-compose.pilot-nginx.yml"):
        assert "TRUSTED_LB_CIDR: ${TRUSTED_LB_CIDR:-127.0.0.1/32}" in (ROOT / name).read_text(), name


def test_cert_recipe_sets_owner_and_mode_in_one_root_step():
    """RC7-2: the old recipe ran chmod without sudo after sudo chown and left the key 0644."""
    for name in ("README.md", "docker-compose.pilot-nginx.yml"):
        text = (ROOT / name).read_text()
        assert "install -o 101 -g 101 -m 400" in text and "--user 0" in text, name
        assert "&& chmod 400" not in text, name


def test_third_party_images_are_patched_builds_and_scanned():
    """RA7-3: no compose file pulls a third-party image as is; each is built from deploy/images
    (base pinned by digest) and CI scans the result."""
    images = ROOT / "deploy" / "images"
    for name in ("docker-compose.yml", "docker-compose.nginx.yml", "docker-compose.pilot.yml", "docker-compose.pilot-nginx.yml"):
        services = yaml.safe_load((ROOT / name).read_text().replace("!override", "").replace("!reset", ""))["services"]
        assert not [s for s, v in services.items() if isinstance(v, dict) and v.get("image")], name
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    for d in ("postgres", "caddy", "nginx"):
        docker = (images / d / "Dockerfile").read_text()
        # RA8-5: every base is a literal, digest-pinned FROM line (Dependabot reads only those);
        # a mirror ARG may replace it, empty by default.
        pinned = [ln for ln in docker.splitlines() if ln.startswith("FROM ") and "${" not in ln]
        assert pinned and all(re.match(r"FROM [\w./-]+:[\w.-]+@sha256:[0-9a-f]{64} AS pinned", ln) for ln in pinned), d
        assert all(ln.endswith("=") for ln in docker.splitlines() if ln.startswith("ARG ") and "_IMAGE" in ln), d
        assert "apk upgrade --no-cache" in docker, d
        assert f"docker build -t capacity-{d}:ci deploy/images/{d}" in ci and f"capacity-{d}:ci" in ci.split("image --exit-code")[0], d
    assert "rm -f /usr/local/bin/gosu" in (images / "postgres" / "Dockerfile").read_text()
    assert "USER postgres" in (images / "postgres" / "Dockerfile").read_text()
    assert "USER 101" in (images / "nginx" / "Dockerfile").read_text()


# RA7-2: the Host check cannot stop a client who sets "Host: localhost"; the local stack is
# safe only because it listens on 127.0.0.1. Keep it that way.
def test_dev_server_binds_loopback():
    import json

    pkg = json.loads((ROOT / "frontend" / "package.json").read_text())
    dev = pkg["scripts"]["dev"]
    assert "-H 127.0.0.1" in dev or "--hostname 127.0.0.1" in dev, dev
    readme = (ROOT / "README.md").read_text()
    for line in readme.splitlines():
        if "next dev" in line:
            assert "-H 127.0.0.1" in line or "--hostname 127.0.0.1" in line, line


@pytest.mark.parametrize("name", ["docker-compose.yml", "docker-compose.nginx.yml"])
def test_local_compose_publishes_loopback_only(name):
    class Loader(yaml.SafeLoader):
        pass

    # Compose's merge tags (!override, !reset): keep the value they wrap.
    Loader.add_multi_constructor("!", lambda ld, _tag, node: (
        ld.construct_sequence(node) if isinstance(node, yaml.SequenceNode)
        else ld.construct_mapping(node) if isinstance(node, yaml.MappingNode) else ld.construct_scalar(node)))
    doc = yaml.load((ROOT / name).read_text(), Loader=Loader) or {}  # noqa: S506 - SafeLoader subclass
    for svc, spec in (doc.get("services") or {}).items():
        for port in (spec or {}).get("ports") or []:
            assert str(port).startswith("127.0.0.1:"), f"{name} {svc}: {port}"


def test_every_dockerfile_base_is_dependabot_visible():
    """RA8-5: a base held in an ARG ("FROM ${X}") is invisible to Dependabot. Every base image of
    every Dockerfile is a literal, digest-pinned FROM line in a directory Dependabot watches, and
    compose files hold no second copy of a digest that could fall behind."""
    dependabot = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    watched = {u["directory"].rstrip("/") for u in dependabot["updates"] if u["package-ecosystem"] == "docker"}
    files = [p for p in ROOT.rglob("Dockerfile") if "node_modules" not in p.parts]
    assert len(files) >= 5
    for path in files:
        lines = path.read_text().splitlines()
        stages = {m.group(1) for ln in lines if (m := re.search(r"\bAS\s+([\w-]+)\s*$", ln))}
        for ln in lines:
            if not ln.startswith("FROM "):
                continue
            ref = ln.split()[1]
            if ref.startswith("${"):
                assert re.fullmatch(r"\$\{\w+:-([\w-]+)\}", ref) and ref.split(":-")[1][:-1] in stages, (path, ln)
            elif ref not in stages:
                assert re.fullmatch(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", ref), (path, ln)
        assert "/" + path.parent.relative_to(ROOT).as_posix() in watched, path
    for name in ("docker-compose.yml", "docker-compose.nginx.yml", "docker-compose.pilot.yml", "docker-compose.pilot-nginx.yml"):
        assert "@sha256:" not in (ROOT / name).read_text(), name


def test_image_scan_runs_on_schedule_and_node_is_lts():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    triggers = ci.get("on") or ci.get(True)
    assert triggers["schedule"] and "workflow_dispatch" in triggers
    assert "if" not in ci["jobs"]["images"]                       # the Trivy job runs on the schedule too
    web = (ROOT / "frontend" / "Dockerfile").read_text()
    majors = {int(m) for m in re.findall(r"FROM node:(\d+)-", web)}
    assert majors and all(m % 2 == 0 for m in majors), majors     # even majors are the LTS lines (RA8-6)


def test_ci_validates_front_door_configs():
    """RA10-5: Dependabot bumps of the nginx and Caddy images passed CI with nothing loading the
    shipped configs; nginx follows mainline only with these checks (decision)."""
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "nginx -t" in ci and "caddy validate" in ci
    for site in ("local", "pilot"):
        assert (ROOT / "deploy" / "nginx" / site / "cap.conf.template").exists()
    for f in ("Caddyfile", "Caddyfile.pilot"):
        assert (ROOT / "deploy" / f).exists()


def test_dev_roles_run_the_dev_identity_as_another_role(monkeypatch):
    """RC11-3 decision: DEV_ROLES lets a developer (and the CI browser job) see the app as a
    viewer; it is refused anywhere sign-in is enforced."""
    _env(monkeypatch, APP_ENV="development", AUTH_DISABLED="true", TENANT_KEY="t",
         DEV_ROLES="capacity.viewer@Retail, capacity.recruiter@Retail")
    assert load_settings().dev_roles == ("capacity.viewer@Retail", "capacity.recruiter@Retail")
    _env(monkeypatch, APP_ENV="production", AUTH_DISABLED="false", OIDC_ISSUER="https://idp.example.test/",
         OIDC_AUDIENCE="api", TENANT_KEY="t", DEV_ROLES="capacity.admin")
    with pytest.raises(RuntimeError, match="DEV_ROLES"):
        load_settings()


def _pilot_services():
    text = (ROOT / "docker-compose.pilot.yml").read_text()
    return yaml.safe_load(text.replace("!override", "").replace("!reset", ""))["services"]


def test_pilot_links_use_cap_host():
    """RE12-2 (decision): links in e-mails and Teams cards were relative in a pilot, because no
    compose service passed APP_BASE_URL; the pilot derives it from CAP_HOST."""
    pilot = _pilot_services()
    for svc in ("api", "worker"):
        assert pilot[svc]["environment"]["APP_BASE_URL"].startswith("https://${CAP_HOST"), svc


def test_pilot_passes_and_names_the_identity_provider_settings():
    """B10-6/B10-7: Entra's signing keys are not at <issuer>/.well-known/jwks.json, and compose
    did not pass OIDC_JWKS_URL on; OIDC_SCOPE was read by compose but named nowhere."""
    pilot = _pilot_services()
    assert pilot["api"]["environment"]["OIDC_JWKS_URL"] == "${OIDC_JWKS_URL:-}"
    example = (ROOT / "deploy" / "pilot.env.example").read_text()
    readme = (ROOT / "README.md").read_text()
    for var in ("OIDC_JWKS_URL", "OIDC_SCOPE"):
        assert f"\n{var}=" in example and f"`{var}`" in readme, var


def test_pilot_passes_every_feed_and_notification_variable():
    """RE12-2: .env only fills in ${...}; a variable the feature settings read must be named in
    the api and worker service blocks, or setting it in .env does nothing."""
    import ast
    src = (ROOT / "backend" / "app" / "config.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "integration_settings")
    names = {c.args[0].value for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "get"
             and c.args and isinstance(c.args[0], ast.Constant) and isinstance(c.args[0].value, str)}
    names |= {"TEAMS_ALLOWED_HOSTS"}
    # Tuning knobs with safe defaults may stay unset in a pilot.
    optional = {"FEEDS_MAX_BYTES", "FEEDS_TIMEOUT_SECONDS", "FEEDS_TOTAL_SECONDS", "FEEDS_WORKERS", "NOTIFY_ALERTS_EVERY_MINUTES", "NOTIFY_MAX_IDLE_DAYS", "WORKER_POLL_SECONDS",
                "SMTP_TIMEOUT"}
    pilot = _pilot_services()
    for svc in ("api", "worker"):
        missing = sorted(n for n in names - optional if n not in pilot[svc]["environment"])
        assert not missing, (svc, missing)
