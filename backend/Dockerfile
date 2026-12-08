# syntax=docker/dockerfile:1
# Build from the repository root:  docker build -f backend/Dockerfile .
# Base images are pinned by digest (tag kept for readers; Dependabot updates both).
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
WORKDIR /build
# requirements.txt is a hash-locked file compiled from requirements.in (see README
# "Dependencies"): every package and version is fixed and verified by SHA-256.
COPY backend/requirements.txt .
RUN pip install --no-cache-dir --require-hashes --no-deps --prefix=/install -r requirements.txt

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    # Only trust X-Forwarded-For from these proxy addresses: the web tier's address on
    # the private network. The web proxy sends a single entry chosen with TRUSTED_PROXY_HOPS.
    FORWARDED_ALLOW_IPS=127.0.0.1
# Patch OS packages; remove pip/setuptools (and the packages pip vendors) from
# the runtime image, since nothing installs packages at runtime; add an
# unprivileged user with no login shell.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
RUN python -m pip uninstall -y pip setuptools wheel; \
    rm -rf /usr/local/lib/python3*/site-packages/pip* /usr/local/lib/python3*/site-packages/setuptools* \
           /usr/local/lib/python3*/site-packages/pkg_resources /usr/local/lib/python3*/ensurepip /usr/local/bin/pip*
RUN groupadd --system app && useradd --system --gid app --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /install /usr/local
WORKDIR /srv
COPY --chown=root:root backend/app ./app
COPY --chown=root:root backend/scripts ./scripts
COPY --chown=root:root db/migrations /db/migrations
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--proxy-headers"]
