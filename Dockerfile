# syntax=docker/dockerfile:1
# Bbox report API (rocktalk/api). Build from the repo root:
#   docker build -t rocktalk-api .
# Runs with the same env vars as the scripts (.env.example); see docs/deploy.md.

FROM python:3.13-slim

# Same uv as the lockfile (uv.lock is written by 0.13.1).
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 1000 app
WORKDIR /app

# Only the API's dependencies (pyproject.toml's `api` group), not the
# pipeline's: the venv is 186 MB instead of 1 GB.
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --only-group api

# Install DuckDB's extensions now, into the app user's ~/.duckdb, so startup's
# INSTALL statements are no-ops and the API needn't reach extensions.duckdb.org.
USER app
RUN python -c "import duckdb; con = duckdb.connect(); [con.install_extension(e) for e in ('httpfs', 'spatial', 'aws')]"

# Only the API's code. `rocktalk` is a namespace package here, as it is at the
# repo root; the source stays root-owned and read-only.
COPY rocktalk/duckdb_s3.py rocktalk/duckdb_s3.py
COPY rocktalk/api rocktalk/api

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

# Behind Caddy (compose.yaml): trust its X-Forwarded-* headers. The port is
# only reachable on the compose network.
CMD ["uvicorn", "rocktalk.api.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
