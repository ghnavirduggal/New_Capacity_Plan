# Caddy front door (docker-compose.yml, docker-compose.pilot.yml). The release's own binary is
# rebuilt with patched libraries (go.mod / go.sum here); see deploy/images/README.md.
# Bases pinned by digest; mirrors can be given with --build-arg GOLANG_IMAGE=... CADDY_IMAGE=...
ARG GOLANG_IMAGE=golang:1.27.5-alpine@sha256:e721a25341dede69b3663852da9a94e5e0fba7441ec4408b562b50aff5a41523
ARG CADDY_IMAGE=caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0

FROM ${GOLANG_IMAGE} AS build
WORKDIR /src
COPY go.mod go.sum main.go ./
RUN CGO_ENABLED=0 go build -mod=readonly -trimpath -ldflags="-s -w" -o /caddy .

FROM ${CADDY_IMAGE}
RUN apk upgrade --no-cache
COPY --from=build /caddy /usr/bin/caddy
