"""Prototyping configuration (``ENVIRONMENT=proto-dev``).

Identical to :mod:`config.settings.dev` except for the database: a local SQLite
file instead of PostgreSQL, so the app runs with no database server at all.

The file defaults to ``db.sqlite3`` in the project root (gitignored) and can be
moved with ``SQLITE_PATH``. PostgreSQL-only features degrade gracefully: the
ltree lookups fall back to string comparisons and the GiST indexes become plain
indexes (see ``apps.common.fields``).
"""

from .base import *  # noqa: F403
from .env import BASE_DIR, get_str

print("Running in prototype development mode (SQLite)")

DEBUG = True

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": get_str("SQLITE_PATH", str(BASE_DIR / "db.sqlite3")),
    }
}

# SQLite cannot enforce GrantScope's NULLS NOT DISTINCT unique constraint, so
# Django skips it. Acceptable for prototyping; PostgreSQL environments keep it.
SILENCED_SYSTEM_CHECKS = ["models.W047"]
