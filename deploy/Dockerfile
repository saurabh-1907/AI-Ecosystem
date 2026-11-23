# Hosted Enterprise Brain MCP server (streamable HTTP).
# The brain repository is mounted read-only at /brain (or synced by an init container / git-sync sidecar).
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd --uid 10001 --create-home brain
ENV BRAIN_ROOT=/brain \
    BRAIN_INDEX_DIR=/tmp/brain-index
USER 10001
EXPOSE 8765
HEALTHCHECK CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8765/healthz',timeout=3)"
# BRAIN_MCP_TOKEN is required when listening on 0.0.0.0. Put SSO/OAuth in front for per-user identity.
CMD ["brain", "--root", "/brain", "mcp", "--http", "0.0.0.0:8765", "--readonly"]
