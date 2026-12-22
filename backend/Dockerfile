# AgentPilot backend: FastAPI + Playwright Chromium (spec 15.3).
# Build context is the repository root (see docker-compose.yml).
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DATA_DIR=/data \
    BROWSER_HEADLESS=true

WORKDIR /app/backend
COPY backend/pyproject.toml backend/alembic.ini backend/README.md /app/backend/
COPY backend/alembic /app/backend/alembic
COPY backend/app /app/backend/app

# Editable install: the app runs from /app/backend, where alembic/ lives. Chromium and its system libraries are
# installed by Playwright itself, matching the installed Playwright version (its Node driver needs libatomic1).
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && pip install -e . \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 agentpilot \
    && mkdir -p /data && chown -R agentpilot:agentpilot /data /ms-playwright
USER agentpilot
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"

# 0.0.0.0 inside the container only: the port is not published to the host (frontend proxies /api).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
