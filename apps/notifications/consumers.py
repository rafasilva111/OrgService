"""WebSocket endpoint for live notifications: ``/ws/notifications/``."""

from __future__ import annotations

import json

from channels.generic.websocket import AsyncWebsocketConsumer

from apps.notifications.live import notifications_group

FORBIDDEN = 4403


class NotificationConsumer(AsyncWebsocketConsumer):
    """WebSocket consumer that tells a page its user's notifications changed.

    Any signed-in user may listen, and only to their own group: the socket says
    *that* something changed; the page then fetches the unread count / the bell
    over normal, permission-checked HTTP.

    Attributes:
        group: Channels group of the user's notifications, set once connected.
    """

    group = None

    async def connect(self):
        """Accept the socket for a signed-in user; close with 4403 otherwise."""
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close(code=FORBIDDEN)
            return
        self.group = notifications_group(user.pk)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        """Leave the user's group.

        Args:
            code: WebSocket close code (unused).
        """
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        """Ignore client messages: clients only listen.

        Args:
            text_data: Text frame sent by the client (ignored).
            bytes_data: Binary frame sent by the client (ignored).
        """

    async def notifications_changed(self, event):
        """Forward a ``notifications.changed`` group event to the browser.

        Args:
            event: The Channels event (its content is not used).
        """
        await self.send(text_data=json.dumps({"type": "notifications"}))
