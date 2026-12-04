#!/usr/bin/env sh
# Container bootstrap: apply migrations, seed the RBAC catalogue, optionally seed
# the demo dataset, then exec the given command — or, when none is given, the
# server for $ENVIRONMENT (runserver for dev, daphne otherwise).
set -e

echo "[entrypoint] Running migrations..."
python manage.py migrate --noinput

echo "[entrypoint] Collecting static files..."
python manage.py collectstatic --noinput

# The RBAC catalogue (permissions + system roles) is required by the app and the
# command is idempotent, so it always runs — also in production.
echo "[entrypoint] Seeding RBAC catalogue..."
python manage.py seed_rbac

# The demo dataset creates accounts with well-known passwords, so it is on by
# default only in development; elsewhere it needs an explicit SEED_DATA=1.
if [ "${ENVIRONMENT:-}" = "dev" ]; then seed_default=1; else seed_default=0; fi
if [ "${SEED_DATA:-$seed_default}" != "0" ]; then
  echo "[entrypoint] Seeding default dataset..."
  python manage.py seed_default_data
fi

if [ "$#" -eq 0 ]; then
  if [ "${ENVIRONMENT:-}" = "dev" ]; then
    set -- python manage.py runserver 0.0.0.0:8000
  else
    # Daphne serves HTTP and WebSockets (live refresh of execution pages).
    set -- daphne -b 0.0.0.0 -p 8000 --proxy-headers config.asgi:application
  fi
fi

echo "[entrypoint] Executing: $*"
exec "$@"
