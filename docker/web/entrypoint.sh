#!/bin/sh
# Start-up of the "web" container: prepares the application, then runs the
# command (uWSGI by default). Runs as root: uWSGI drops to the "app" user
# itself (uid/gid in uwsgi.ini) after opening its log file.
set -e

cd /app

# Log directory (bind mount from the host) writable by uWSGI.
mkdir -p /var/log/uwsgi

echo "Collecting static files..."
python manage.py collectstatic --noinput --clear -v0
chown -R app:app /app/static

echo "Applying migrations..."
python manage.py migrate --noinput

# Optional first administrator: created only if DJANGO_SUPERUSER_USERNAME
# is set (with DJANGO_SUPERUSER_PASSWORD and DJANGO_SUPERUSER_EMAIL) and the
# user does not exist yet.
if [ -n "${DJANGO_SUPERUSER_USERNAME}" ]; then
    python manage.py createsuperuser --noinput 2>/dev/null \
        && echo "Superuser ${DJANGO_SUPERUSER_USERNAME} created." \
        || echo "Superuser ${DJANGO_SUPERUSER_USERNAME} already exists, skipping creation."
fi

# Defaults for uwsgi.ini ($(VAR) placeholders).
export UWSGI_PROCESSES="${UWSGI_PROCESSES:-4}"
export UWSGI_THREADS="${UWSGI_THREADS:-2}"
export NOTIFICATIONS_HOUR="${NOTIFICATIONS_HOUR:-18}"
export NOTIFICATIONS_MINUTE="${NOTIFICATIONS_MINUTE:-0}"

exec "$@"
