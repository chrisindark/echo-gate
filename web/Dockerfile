# Echo Gate web UI — production image.
#
#   docker build -t echo-gate-web:local web/
#   docker compose --profile ui up -d   # from deploy/compose/
#
# NEXT_PUBLIC_* values are inlined at build time (Next.js bakes them into the
# client bundle), so changing them means rebuilding. NEXT_PUBLIC_API_BASE_URL
# defaults to http://localhost:8000: the browser runs on the host and reaches
# the gateway through its loopback-published port. Pass web/.env values as
# build args (or use `docker compose --env-file web/.env`) to configure Supabase
# auth in the image.
#
# syntax=docker/dockerfile:1

FROM node:22-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci --no-audit --no-fund

FROM node:22-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
ARG NEXT_PUBLIC_API_BASE_URL=http://localhost:8000
ARG NEXT_PUBLIC_APP_URL=http://localhost:3000
ARG NEXT_PUBLIC_SUPABASE_URL=
ARG NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=
ARG NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS=
ARG NEXT_PUBLIC_PRIVACY_EMAIL=
ENV NEXT_PUBLIC_API_BASE_URL=$NEXT_PUBLIC_API_BASE_URL \
    NEXT_PUBLIC_APP_URL=$NEXT_PUBLIC_APP_URL \
    NEXT_PUBLIC_SUPABASE_URL=$NEXT_PUBLIC_SUPABASE_URL \
    NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=$NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY \
    NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS=$NEXT_PUBLIC_SUPABASE_OAUTH_PROVIDERS \
    NEXT_PUBLIC_PRIVACY_EMAIL=$NEXT_PUBLIC_PRIVACY_EMAIL
ENV NEXT_TELEMETRY_DISABLED=1
RUN npm run build

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1
# next start needs the production server + built output; run as non-root.
COPY --from=deps /app/node_modules ./node_modules
COPY --from=builder /app/.next ./.next
COPY --from=builder /app/public ./public
COPY --from=builder /app/next.config.ts ./next.config.ts
COPY package.json ./
# `next` reads PORT (default 3000). Bind to 0.0.0.0 inside the container so the
# compose port mapping can reach it.
ENV HOSTNAME=0.0.0.0 PORT=3000
EXPOSE 3000
USER node
CMD ["npm", "run", "start"]
