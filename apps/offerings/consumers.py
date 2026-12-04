"""WebSocket endpoint for live updates: ``/ws/executions/<pk>/``.

Only people who may see the execution (the same rule as its page, or its
request's page) can listen. The socket only says *that* something changed; the
page then fetches the new HTML over normal, permission-checked HTTP.
"""

from __future__ import annotations

import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from apps.offerings.live import group_name

FORBIDDEN = 4403


class ExecutionConsumer(AsyncWebsocketConsumer):
    """WebSocket consumer that tells a page its execution changed.

    Attributes:
        group: Channels group of the watched execution, set once connected.
    """

    group = None

    async def connect(self):
        """Accept the socket if the user may watch the execution.

        Closes with code 4403 when the URL has no valid execution id, the user is
        anonymous, or the user may not see the execution.
        """
        user = self.scope.get("user")
        try:
            execution_id = int(self.scope["url_route"]["kwargs"]["pk"])
        except (KeyError, TypeError, ValueError):
            await self.close(code=FORBIDDEN)
            return
        if user is None or not user.is_authenticated or not await can_watch(user, execution_id):
            await self.close(code=FORBIDDEN)
            return
        self.group = group_name(execution_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()

    async def disconnect(self, code):
        """Leave the execution's group.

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

    async def execution_changed(self, event):
        """Forward an ``execution.changed`` group event to the browser.

        Args:
            event: The Channels event (its content is not used).
        """
        await self.send(text_data=json.dumps({"type": "changed"}))


@database_sync_to_async
def can_watch(user, execution_id: int) -> bool:
    """Check whether a user may receive live updates for an execution.

    Uses the same rules as the pages: the execution page itself, or the page of
    the request the execution belongs to.

    Args:
        user: The connected user.
        execution_id: Primary key of the ``OfferingExecution``.

    Returns:
        ``True`` if the user may see the execution or its request.
    """
    from django.contrib.contenttypes.models import ContentType

    from apps.offerings.models import OfferingExecution
    from apps.offerings.selectors import visible_executions
    from apps.requests.models import Request
    from apps.requests.views import visible_requests

    if visible_executions(user).filter(pk=execution_id).exists():
        return True
    execution = OfferingExecution.objects.filter(
        pk=execution_id, subject_type=ContentType.objects.get_for_model(Request)
    ).first()
    return bool(execution and visible_requests(user).filter(pk=execution.subject_id).exists())
