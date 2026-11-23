# Enterprise Brain Cloud: website + dashboard + API + hosted MCP in one container.
# Supply chain: base image pinned by digest; every Python dependency installed from a
# hash-locked file (pip --require-hashes), so a tampered package fails the build.
FROM python:3.15-slim@sha256:65a65fc7b30b06cb6df4930fd4650697cb23f4c2698ab81fc87e4b031bc36928

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements/cloud.lock /app/requirements/cloud.lock
RUN pip install --require-hashes --no-deps -r /app/requirements/cloud.lock \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin brain \
 && mkdir -p /data && chown brain /data \
 && printf '#!/bin/sh\nexec python -m brain_cloud "$@"\n' > /usr/local/bin/brain-cloud \
 && printf '#!/bin/sh\nexec python -m brain "$@"\n' > /usr/local/bin/brain \
 && chmod 0755 /usr/local/bin/brain-cloud /usr/local/bin/brain

COPY src ./src
COPY docs ./docs
COPY README.md ./

ENV PYTHONPATH=/app/src \
    ENVIRONMENT=production \
    DATA_DIR=/data \
    DOCS_DIR=/app/docs \
    README_PATH=/app/README.md \
    PORT=8000 \
    WEB_CONCURRENCY=2

# The root filesystem can be mounted read-only: the app writes only to /data and /tmp.
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/livez',timeout=4)"
# Applies pending database migrations (under a lock), then serves.
CMD ["python", "-m", "brain_cloud", "serve"]
