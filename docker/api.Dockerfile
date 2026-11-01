# cron runner for the purge service: one stage per architecture, each pinned to its release
# checksum; TARGETARCH picks one, and only that one is downloaded
FROM scratch AS supercronic-amd64
ADD --checksum=sha256:cc232108374e8e2b537045f2d5eaa1229f619db314c3ba6a14d38b35dc0aa123 --chmod=755 \
    https://github.com/aptible/supercronic/releases/download/v0.2.51/supercronic-linux-amd64 /supercronic

FROM scratch AS supercronic-arm64
ADD --checksum=sha256:4ae22576a78223d8ccdf5f3b3660a5cbb5288416bf0ca96afc4a36d195932b94 --chmod=755 \
    https://github.com/aptible/supercronic/releases/download/v0.2.51/supercronic-linux-arm64 /supercronic

FROM supercronic-${TARGETARCH} AS supercronic

FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim AS build

# precompile .pyc for faster startup, copy files out of cache mount instead of
# hardlinking, use base image python so venv works in run stage
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# deps only (no project, no dev group), cached across builds
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev

FROM python:3.14-slim-bookworm AS run

RUN useradd --system --no-create-home app

WORKDIR /app

COPY --from=build /app/.venv /app/.venv
COPY src ./src
# same image runs migrations: `alembic upgrade head`
COPY migrations ./migrations
COPY alembic.ini ./
# the purge service runs `supercronic /app/crontab`
COPY --from=supercronic /supercronic /usr/local/bin/supercronic
COPY docker/crontab ./crontab

# PYTHONPATH rather than installing project as package
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

# set by CI with --build-arg, reported by /utility/healthcheck; after the COPY lines so a
# new value only changes the layers after it
ARG GIT_COMMIT
ENV GIT_COMMIT=$GIT_COMMIT

USER app

EXPOSE 8000

CMD ["uvicorn", "endless_moe.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
