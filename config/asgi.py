"""ASGI entry point: HTTP (Django) and WebSockets (Channels).

Served by Daphne: ``manage.py runserver`` in dev (daphne is first in
INSTALLED_APPS) and ``daphne config.asgi:application`` in containers.
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Django must be set up before importing anything that touches models.
django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.security.websocket import AllowedHostsOriginValidator  # noqa: E402
from django.conf import settings  # noqa: E402

from apps.notifications.routing import websocket_urlpatterns as notification_routes  # noqa: E402
from apps.offerings.routing import websocket_urlpatterns as offering_routes  # noqa: E402

websocket_urlpatterns = [*offering_routes, *notification_routes]


class UrlPrefixMiddleware:
    """Mark ``settings.URL_PREFIX`` as the ASGI ``root_path``.

    Behind the ProjDashboard proxy the full path arrives (``/orgservice/ws/...``).
    Django already strips the prefix through ``FORCE_SCRIPT_NAME``; Channels'
    URLRouter strips ``root_path``, so the WebSocket routes keep matching
    ``ws/...``. Paths outside the prefix pass untouched.
    """

    def __init__(self, app, prefix):
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope, receive, send):
        if (
            self.prefix
            and scope["type"] in ("http", "websocket")
            and (scope["path"] == self.prefix or scope["path"].startswith(self.prefix + "/"))
        ):
            scope = {**scope, "root_path": self.prefix}
        return await self.app(scope, receive, send)


application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        # Session auth (same cookie as the pages); only this site's origins.
        "websocket": AllowedHostsOriginValidator(
            AuthMiddlewareStack(URLRouter(websocket_urlpatterns))
        ),
    }
)
application = UrlPrefixMiddleware(application, settings.URL_PREFIX)
