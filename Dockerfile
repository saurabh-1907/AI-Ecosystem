# Enterprise Brain Cloud: website + dashboard + API + hosted MCP, in one stateless container.
# Needs PostgreSQL (DATABASE_URL). All configuration is environment variables; see docs/06-cloud-deployment.md.
FROM python:3.12-slim AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install ".[cloud]" \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin brain \
 && mkdir -p /data && chown brain /data
COPY docs ./docs

ENV ENVIRONMENT=production \
    DATA_DIR=/data \
    DOCS_DIR=/app/docs \
    README_PATH=/app/README.md \
    PORT=8000 \
    WEB_CONCURRENCY=2

USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/healthz',timeout=4)"
CMD ["brain-cloud", "serve"]
