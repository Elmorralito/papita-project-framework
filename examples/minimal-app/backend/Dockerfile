# syntax=docker/dockerfile:1
# Minimal App backend: one image, several commands (api).
# Build context is the repository root:  docker build -f backend/Dockerfile -t minimal-app-api .
# Dependencies come only from backend/requirements/ (scripts/export-requirements.sh writes them
# from poetry.lock): third-party packages are hash-checked, the framework is pinned to the commit
# poetry.lock resolved. Bump the base digest with Dependabot, never by hand to a tag.

ARG PYTHON_IMAGE=python:3.14-slim@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

FROM ${PYTHON_IMAGE} AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

# git fetches the framework at its pinned commit; Debian security updates retire exact versions.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY backend/docker/sitecustomize.py /tmp/sitecustomize.py
COPY backend/requirements/ ./requirements/

# sitecustomize goes in first so pip's own downloads get the same TLS workaround as runtime.
RUN for file in requirements/runtime.txt requirements/framework.txt; do \
        if ! grep -qv '^\s*\(#\|$\)' "$file"; then \
            echo "$file is empty: run scripts/export-requirements.sh after poetry lock" >&2; exit 1; \
        fi; \
    done \
    && python -m venv /opt/venv \
    && cp /tmp/sitecustomize.py "$(/opt/venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/" \
    && /opt/venv/bin/pip install --require-hashes --no-deps -r requirements/runtime.txt \
    && /opt/venv/bin/pip install --no-deps -r requirements/framework.txt \
    && /opt/venv/bin/pip check \
    && /opt/venv/bin/python -m compileall -q /opt/venv/lib \
    && /opt/venv/bin/pip uninstall -y pip \
    && rm -rf /opt/venv/lib/python*/site-packages/setuptools* /opt/venv/lib/python*/site-packages/wheel*

FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

# The runtime image carries no package tooling: pip, setuptools and wheel are removed.
# hadolint ignore=DL3005
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf \
        /var/lib/apt/lists/* \
        /usr/local/lib/python*/ensurepip \
        /usr/local/lib/python*/site-packages/pip* \
        /usr/local/lib/python*/site-packages/setuptools* \
        /usr/local/lib/python*/site-packages/wheel* \
        /usr/local/bin/pip* \
    && useradd --no-create-home --uid 10001 --user-group --shell /usr/sbin/nologin app

# Code and dependencies stay owned by root, so the app user cannot modify them.
COPY --from=builder /opt/venv /opt/venv
COPY backend/src /app/src

USER 10001:10001

EXPOSE 8000 9100

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3)"]

ENTRYPOINT ["python", "-m", "minimal_app"]
CMD ["api"]
