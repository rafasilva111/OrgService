"""Settings shared by every environment configuration.

This module holds everything that is identical in development, production and
tests: installed apps, middleware, templates, database wiring, i18n, static
files, auth and logging.

Environment-specific values live in ``dev.py``, ``prod.py`` and ``test.py``.
Those modules import everything from here, so this module must not depend on
``DEBUG`` — each configuration decides its own value.

Values are read from the process environment. A ``.env`` file at the repository
root is loaded by :mod:`config.settings` before this module is imported, and real
environment variables always take precedence over ``.env`` entries.
"""

import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .env import get_bool, get_str

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CELERY_BROKER_URL = get_str("CELERY_BROKER_URL", "redis://localhost:6379/0")
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
# Long jobs (OCR): acknowledged only once finished, so a worker that dies
# mid-task does not lose it; each process takes one task at a time.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BROKER_TRANSPORT_OPTIONS = {"visibility_timeout": 3600}
# Queuing must not hold up a web request: with Redis unreachable, give up after
# ~1 s (the engine records it on the task) instead of retrying for long.
CELERY_TASK_PUBLISH_RETRY_POLICY = {
    "max_retries": 2,
    "interval_start": 0,
    "interval_step": 0.5,
    "interval_max": 0.5,
}
CELERY_TASK_SOFT_TIME_LIMIT = 10 * 60
CELERY_TASK_TIME_LIMIT = 11 * 60
# --- Live refresh (Django Channels over WebSockets) ---------------------------
# Daphne serves HTTP and WebSockets. The channel layer carries «execution
# changed» events from web processes and Celery workers to the browsers
# watching; same Redis as Celery, database 1.
ASGI_APPLICATION = "config.asgi.application"
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [
                {
                    "address": get_str("CHANNEL_LAYER_URL", "redis://localhost:6379/1"),
                    # The read timeout must be longer than channels_redis's
                    # blocking pop (5 s), or idle sockets time out.
                    "socket_timeout": 15,
                    "socket_connect_timeout": 5,
                },
            ],
        },
    },
}

# Document extraction for step functions: ocr_service in-process (RapidOCR +
# label rules, no AI). EXTRACTOR_ENABLED=0 leaves scans unread and blocks the
# «Extrair dados dos documentos» step until it is restarted.
EXTRACTOR_ENABLED = get_bool("EXTRACTOR_ENABLED", True)
# Run tasks inside the web process instead (no Redis/worker needed).
CELERY_TASK_ALWAYS_EAGER = get_bool("CELERY_TASK_ALWAYS_EAGER", False)
CELERY_BEAT_SCHEDULE = {
    "process-recurring-offerings": {
        "task": "apps.offerings.tasks.process_recurring_offerings",
        "schedule": 60.0,
    },
}

# --- Application definition -------------------------------------------------

INSTALLED_APPS = [
    # Daphne first: ``runserver`` then serves HTTP and WebSockets (config/asgi.py).
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.postgres",
    "django.contrib.staticfiles",
    # Third party
    "django_extensions",
    "channels",
    # Domain apps
    "apps.access",
    "apps.audit",
    "apps.changes",
    "apps.citizen",
    "apps.common",
    "apps.dashboard",
    "apps.events",
    "apps.incidents",
    "apps.metrics",
    "apps.organizations",
    "apps.people",
    "apps.problems",
    "apps.profiles",
    "apps.requests",
    "apps.resources",
    "apps.services",
    "apps.offerings",
    "apps.notifications",
    "apps.documents",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.common.permission_cache.PermissionCacheMiddleware",
    "apps.audit.middleware.AuditRequestMiddleware",
    "apps.profiles.middleware.UserLanguageMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

# --- Serving under a path prefix (ProjDashboard) -----------------------------
# URL_PREFIX=/orgservice serves the whole site under /orgservice/ behind the
# ProjDashboard proxy (docker-compose.projdash.yml), which forwards the full
# path. Unset (the default): the site lives at / exactly as before.
#
# FORCE_SCRIPT_NAME makes reverse() and {% url %} add the prefix (also in Celery
# and management commands); relative STATIC_URL/MEDIA_URL get it automatically;
# config/asgi.py sets the ASGI root_path so the WebSocket routes still match;
# the cookie paths keep this site's session apart from the other projects on
# the same host.
#
# The cookie names carry the prefix too (orgservice_sessionid…): a browser
# sends every cookie whose path matches, so a plain `sessionid` set for `/`
# (by another project, or by this one before it moved under the prefix) would
# arrive next to ours and Django would read the wrong one, logging the user
# straight back out after a successful login.
URL_PREFIX = get_str("URL_PREFIX", "").rstrip("/")
if URL_PREFIX and not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9_-]*", URL_PREFIX):
    raise ImproperlyConfigured(
        f"URL_PREFIX={URL_PREFIX!r}: use a single path segment such as /orgservice."
    )
FORCE_SCRIPT_NAME = URL_PREFIX or None
SESSION_COOKIE_PATH = f"{URL_PREFIX}/"
CSRF_COOKIE_PATH = f"{URL_PREFIX}/"
_COOKIE_PREFIX = f"{URL_PREFIX.lstrip('/')}_" if URL_PREFIX else ""
SESSION_COOKIE_NAME = f"{_COOKIE_PREFIX}sessionid"
CSRF_COOKIE_NAME = f"{_COOKIE_PREFIX}csrftoken"

# Behind a proxy that terminates HTTPS (ProjDashboard's nginx), trust its
# X-Forwarded-Proto so request.is_secure() is true: the CSRF check compares the
# browser's https:// Origin with it. Only for a proxy that sets the header
# itself, and with no other way in (docker-compose.projdash.yml publishes no
# ports).
if get_bool("DJANGO_USE_X_FORWARDED_PROTO", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Auth entry points used by the platform (apps.dashboard provides the views).
LOGIN_URL = f"{URL_PREFIX}/login/"
LOGIN_REDIRECT_URL = f"{URL_PREFIX}/"
LOGOUT_REDIRECT_URL = f"{URL_PREFIX}/"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.common.context_processors.user_context",
                "apps.common.context_processors.navigation",
                "apps.common.context_processors.url_prefix",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# --- Database ---------------------------------------------------------------
# PostgreSQL (docker-compose.yml by default). Override via environment
# variables, which is how CI and other hosts point at their own server.

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": get_str("POSTGRES_DB", "orgplatform"),
        "USER": get_str("POSTGRES_USER", "orgplatform"),
        "PASSWORD": get_str("POSTGRES_PASSWORD", "orgplatform"),
        "HOST": get_str("POSTGRES_HOST", "127.0.0.1"),
        "PORT": get_str("POSTGRES_PORT", "5432"),
    }
}

# --- Security ---------------------------------------------------------------

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Keep the authentication identity separate from domain people info.
# We deliberately keep the built-in ``auth.User`` and link ``people.Person`` to it.
AUTH_USER_MODEL = "auth.User"

# --- Internationalization ---------------------------------------------------
# Both ``en`` (default) and ``pt`` are first-class. The active language for a
# signed-in user is persisted on ``profiles.UserProfile.language`` and applied
# by ``profiles.middleware.UserLanguageMiddleware``.

LANGUAGES = [
    ("en", "English"),
    ("pt", "Português"),
]
LANGUAGE_CODE = "en"
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- Static files -----------------------------------------------------------

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Uploaded files (request attachments). Never served from a public URL: the
# ``requests:attachment`` view checks the user can see the request first.
MEDIA_ROOT = Path(get_str("MEDIA_ROOT", str(BASE_DIR / "media")))
# Relative, so it carries URL_PREFIX like STATIC_URL.
MEDIA_URL = "media/"

# Request form attachments: size limit and accepted file types.
REQUEST_ATTACHMENT_MAX_BYTES = 10 * 1024 * 1024
REQUEST_ATTACHMENT_EXTENSIONS = ("pdf", "jpg", "jpeg", "png", "doc", "docx", "odt")

# --- Models -----------------------------------------------------------------

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Logging ----------------------------------------------------------------
# Audit/event signals write to the application logger so operational and
# mutation activity are visible in one place.

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {name} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": get_str("DJANGO_LOG_LEVEL", "INFO"),
    },
    "loggers": {
        "apps.audit": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.security": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}
