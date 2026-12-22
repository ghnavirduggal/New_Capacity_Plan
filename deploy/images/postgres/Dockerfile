# PostgreSQL for the compose stacks (deploy/images/README.md). The base is pinned by digest on a
# literal FROM line, which Dependabot keeps current (RA8-5); a registry mirror can be given with
# --build-arg POSTGRES_IMAGE=... (or POSTGRES_IMAGE in .env); empty means the pinned base.
ARG POSTGRES_IMAGE=
FROM postgres:16-alpine@sha256:7f634ea2234cfa863bbc86534c76263ad759af36bd36c1354d486f512efd279d AS pinned
FROM ${POSTGRES_IMAGE:-pinned}
# Patch OS packages. gosu only drops root at start-up; the server runs as postgres from the
# start instead, so gosu (built with an old Go release, flagged by the scan) is removed.
RUN apk upgrade --no-cache && rm -f /usr/local/bin/gosu
USER postgres
