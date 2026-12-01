# Image of the "web" service: Django + uWSGI (see docker-compose.yml).
#
# Two stages: the builder compiles mysqlclient and uWSGI and the translations,
# the final image keeps only the runtime libraries.
#
# SAML2 login (djangosaml2) is always installed and turned on with
# SAML_ENABLED=1, configured by the mounted saml/settings.py (see
# app/saml_config.py): one image for every environment, no git clone at build.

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
RUN uv sync --frozen --no-dev --no-install-project --extra mysql --extra server --extra saml

COPY . .
# Compiled translations (.mo files are not in git).
RUN DJANGO_LOG_TO_FILE=0 /opt/venv/bin/python manage.py compilemessages --ignore=.venv -v0

# --------------------------------------------------------------------------
# Final image
# --------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim

# Fixed ids of the user uWSGI runs as: files mounted from the host that it
# must read (the SAML private key) can be given to this uid/gid.
ARG APP_UID=10001
ARG APP_GID=10001

# xmlsec1: signatures and encryption of pysaml2 (SAML2).
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmariadb3 tzdata xmlsec1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid ${APP_GID} app \
    && useradd --system --uid ${APP_UID} --gid app --home-dir /app --no-create-home app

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
    # Fails the build if uWSGI misses a shared library or xmlsec1 is missing.
    && uwsgi --version \
    && xmlsec1 --version

EXPOSE 8000

ENTRYPOINT ["/app/docker/web/entrypoint.sh"]
CMD ["uwsgi", "--ini", "/app/docker/web/uwsgi.ini"]
