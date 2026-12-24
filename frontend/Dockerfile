# syntax=docker/dockerfile:1
# Base images are pinned by digest (tag kept for readers; Dependabot updates both).
FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
# Public (browser) configuration is baked in at build time.
ARG NEXT_PUBLIC_AUTH_DISABLED=false
ARG NEXT_PUBLIC_OIDC_AUTHORITY
ARG NEXT_PUBLIC_OIDC_CLIENT_ID
ARG NEXT_PUBLIC_OIDC_SCOPE
ARG NEXT_PUBLIC_ORG_NAME
ARG NEXT_PUBLIC_ORG_LOGO
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS run
# Patch OS packages; drop npm/npx/corepack (and their bundled dependencies),
# which the runtime does not need: it only runs `node server.js`.
RUN apk upgrade --no-cache \
    && rm -rf /usr/local/lib/node_modules /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack \
              /opt/yarn* /usr/local/bin/yarn /usr/local/bin/yarnpkg
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3000 HOSTNAME=0.0.0.0
# Standalone output: only the server bundle and static assets, no dev deps.
COPY --from=build --chown=1000:1000 /app/.next/standalone ./
COPY --from=build --chown=1000:1000 /app/.next/static ./.next/static
COPY --from=build --chown=1000:1000 /app/public ./public
USER 1000:1000
EXPOSE 3000
# BACKEND_URL (private address of the API) is read at runtime by the /api route.
CMD ["node", "server.js"]
