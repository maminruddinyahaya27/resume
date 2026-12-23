#!/bin/sh
set -e

# The API container runs migrations once; the worker waits for the API to be
# healthy before starting, so it skips them (RUN_MIGRATIONS=0).
if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  python manage.py migrate --noinput
  python manage.py ensure_admin
  python manage.py collectstatic --noinput >/dev/null
fi

exec "$@"
