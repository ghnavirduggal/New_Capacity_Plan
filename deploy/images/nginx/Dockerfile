# nginx front door (docker-compose.nginx.yml, docker-compose.pilot-nginx.yml; README "Front door
# without Caddy"). Base pinned by digest; a mirror can be given with --build-arg NGINX_IMAGE=...
ARG NGINX_IMAGE=nginx/nginx-unprivileged:1.30.9-alpine@sha256:4d4a6da0f8f556d28219a23cf9560936a6c340575989adb5446e56847bf74829
FROM ${NGINX_IMAGE}
USER root
RUN apk upgrade --no-cache
USER 101
