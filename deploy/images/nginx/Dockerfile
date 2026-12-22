# nginx front door (docker-compose.nginx.yml, docker-compose.pilot-nginx.yml; README "Front door
# without Caddy"). The base is pinned by digest on a literal FROM line, which Dependabot keeps
# current (RA8-5); a registry mirror can be given with --build-arg NGINX_IMAGE=... (or NGINX_IMAGE
# in .env); empty means the pinned base.
ARG NGINX_IMAGE=
FROM nginx/nginx-unprivileged:1.30.9-alpine@sha256:4d4a6da0f8f556d28219a23cf9560936a6c340575989adb5446e56847bf74829 AS pinned
FROM ${NGINX_IMAGE:-pinned}
USER root
RUN apk upgrade --no-cache
USER 101
