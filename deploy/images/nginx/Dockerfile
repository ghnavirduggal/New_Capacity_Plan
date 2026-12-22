# nginx front door (docker-compose.nginx.yml, docker-compose.pilot-nginx.yml; README "Front door
# without Caddy"). The base is pinned by digest on a literal FROM line, which Dependabot keeps
# current (RA8-5); a registry mirror can be given with --build-arg NGINX_IMAGE=... (or NGINX_IMAGE
# in .env); empty means the pinned base.
ARG NGINX_IMAGE=
FROM nginx/nginx-unprivileged:1.31.10-alpine@sha256:0b6e0a5899ea3f5f9cb08ffa346501ffce05bc2e7b88f45e1289386667eaaf97 AS pinned
FROM ${NGINX_IMAGE:-pinned}
USER root
RUN apk upgrade --no-cache
USER 101
