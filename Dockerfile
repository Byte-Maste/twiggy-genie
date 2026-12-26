# One image for the whole app: the API serves /api, /mcp and the built web app at /app.
# On start the entrypoint runs the migrations and the seed, then starts the server.
#   docker compose --profile app up -d --build        (local, with Postgres from compose.yaml)

# ---------- stage 1: build the React web app ----------
FROM node:22-alpine AS web
RUN npm install -g pnpm@12.11.2
WORKDIR /web
COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

# ---------- stage 2: the Python runtime ----------
FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Same layout as the repo, so the app finds data/ and web/dist without any extra settings.
COPY backend/ backend/
COPY data/ data/
COPY --from=web /web/dist web/dist
COPY deploy/entrypoint.sh /usr/local/bin/twiggy-entrypoint

# Run as a normal user, not root.
RUN chmod +x /usr/local/bin/twiggy-entrypoint \
    && useradd --create-home --uid 10001 twiggy \
    && chown -R twiggy:twiggy /app
USER twiggy
WORKDIR /app/backend

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/api/health', timeout=4)"

ENTRYPOINT ["twiggy-entrypoint"]
# One worker only: the order simulator, live events and chat sessions live in this one process.
# PORT is set by hosts like Render; proxy headers give the real client IP behind Caddy or Render.
CMD ["sh", "-c", "exec python -m uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips='*'"]
