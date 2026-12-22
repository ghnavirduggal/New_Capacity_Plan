# Third-party runtime images, patched

The stack's three third-party images (PostgreSQL, Caddy, nginx) are built from these Dockerfiles
rather than pulled as they are. Upstream images are often rebuilt weeks after a fix ships, and
CI's Trivy scan (`.github/workflows/ci.yml`, job `images`) fails on any fixed HIGH or CRITICAL
issue (review RA7-3). Each Dockerfile starts from the upstream image, pinned by digest, and:

| Image | Changes |
|---|---|
| `postgres` | Alpine packages upgraded; `gosu` removed and the server runs as `postgres` (gosu is only used to drop root, and was built with an old Go release) |
| `caddy` | Alpine packages upgraded; the `caddy` binary rebuilt from the same release with patched libraries (`go.mod` / `go.sum` pin every module, checked by hash) |
| `nginx` | Alpine packages upgraded; still runs as user 101 |

Each base is pinned by digest on a literal `FROM … AS pinned` line, which Dependabot reads and
updates (`.github/dependabot.yml`; a PostgreSQL major version is moved by hand, since it needs a dump
and restore). CI runs the Trivy scan on every change and weekly, so a newly published issue fails a
run without a commit.

Each base image can be pointed at your organisation's registry mirror with a build argument
(`POSTGRES_IMAGE`, `CADDY_IMAGE`, `GOLANG_IMAGE`, `NGINX_IMAGE`, also read from `.env`). Left empty
(the default), the pinned base is used; a mirror build never contacts Docker Hub.
Building needs the Alpine package repositories (as the app images do); the Caddy build also needs
the Go module proxy.
