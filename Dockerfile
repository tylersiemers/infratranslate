# InfraTranslate: web UI + API on one port, plus the `infratranslate` CLI.
#
#   docker run --rm -p 127.0.0.1:8000:8000 -v infratranslate-data:/data infratranslate
#
# Publish to 127.0.0.1 only: the API has no authentication. The image holds no
# NED or customer data; uploads live in the /data volume.

# ---- web UI: static export -> /ui/out
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- runtime
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    INFRATRANSLATE_DATA=/data \
    INFRATRANSLATE_UI_DIR=/app/ui

RUN python -m pip install --upgrade pip "setuptools>=84.1" \
 && useradd --create-home --uid 10001 --shell /usr/sbin/nologin app \
 && mkdir /data && chown app:app /data

WORKDIR /app
COPY backend/ /app/backend/
RUN pip install "/app/backend[api]" && rm -rf /app/backend
COPY --from=ui /ui/out /app/ui

USER app
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"]

# 0.0.0.0 inside the container; the host decides exposure with -p 127.0.0.1:...
CMD ["uvicorn", "infratranslate.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
