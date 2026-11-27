# Image of the "web" service: Django + uWSGI (see docker-compose.yml).
#
# Two stages: the builder compiles mysqlclient and uWSGI and the translations,
# the final image keeps only the runtime libraries.

ARG PYTHON_VERSION=3.13

# --------------------------------------------------------------------------
# Builder
# --------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.9.22 /uv /usr/local/bin/uv

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential pkg-config libmariadb-dev gettext \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app

# Dependencies first: this layer is rebuilt only when they change.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --extra mysql --extra server

COPY . .
# Compiled translations (.mo files are not in git).
RUN DJANGO_LOG_TO_FILE=0 /opt/venv/bin/python manage.py compilemessages --ignore=.venv -v0

# --------------------------------------------------------------------------
# Final image
# --------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libmariadb3 tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system app \
    && useradd --system --gid app --home-dir /app --no-create-home app

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=app.settings \
    TZ=Europe/Rome

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /app /app

WORKDIR /app

# Static files are collected at start-up into the volume shared with nginx;
# the directory belongs to the user uWSGI runs as.
RUN mkdir -p /app/static /var/log/uwsgi \
    && chown app:app /app/static \
    && chmod +x /app/docker/web/entrypoint.sh \
    # Fails the build if uWSGI misses a shared library.
    && uwsgi --version

EXPOSE 8000

ENTRYPOINT ["/app/docker/web/entrypoint.sh"]
CMD ["uwsgi", "--ini", "/app/docker/web/uwsgi.ini"]
