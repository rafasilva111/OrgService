"""Live notifications: tell the pages of a user that their notifications changed.

Every notification created, read or deleted sends ``notifications.changed`` to
the group of its recipient (``notifications-<user id>``) once the transaction
commits. :class:`apps.notifications.consumers.NotificationConsumer` forwards it
to the page, which refreshes its bell / unread counter / list. The same
mechanism as the execution refresh in :mod:`apps.offerings.live`.

Sending is best effort: if the channel layer is down the notification is still
saved, only the live refresh is lost (the page shows it on the next reload).
"""

from __future__ import annotations

import logging

from asgiref.sync import async_to_sync
from django.db import transaction

logger = logging.getLogger(__name__)

NOTIFICATIONS_EVENT = "notifications.changed"


def notifications_group(user_id: int) -> str:
    """Build the Channels group name of one user's notification sockets.

    Args:
        user_id: Primary key of the user.

    Returns:
        The group name, e.g. ``"notifications-7"``.
    """
    return f"notifications-{user_id}"


def user_notifications_changed(user_id: int | None) -> None:
    """Tell a user's open pages that their notifications changed (after commit).

    Args:
        user_id: Primary key of the user. ``None`` is ignored.
    """
    if user_id:
        transaction.on_commit(lambda: _send_to_users([user_id]))


def notifications_changed(person_ids) -> None:
    """Tell the people who received (or read) notifications, once the transaction commits.

    Args:
        person_ids: Primary keys of the recipients (``Person``); people without a
            user account have no page open and are skipped.
    """
    ids = {pk for pk in person_ids if pk}
    if ids:
        transaction.on_commit(lambda: _send_to_users(_user_ids(ids)))


def _user_ids(person_ids) -> list[int]:
    from apps.people.models import Person

    return list(
        Person.objects.filter(pk__in=person_ids, user__isnull=False).values_list(
            "user_id", flat=True
        )
    )


def _send_to_users(user_ids) -> None:
    """Send ``notifications.changed`` to each user's group (best effort).

    Args:
        user_ids: Primary keys of the users to tell.
    """
    from channels.layers import get_channel_layer

    layer = get_channel_layer()
    if layer is None:
        return
    for user_id in user_ids:
        try:
            async_to_sync(layer.group_send)(
                notifications_group(user_id), {"type": NOTIFICATIONS_EVENT}
            )
        except Exception as exc:  # Redis down, etc.: never break the request/task
            logger.warning("Live update of the notifications of user %s not sent: %s", user_id, exc)


def on_notification(sender, instance, **kwargs):
    """Signal handler: a notification was created, changed (e.g. read) or deleted.

    Args:
        sender: The model class that sent the signal.
        instance: The ``Notification``.
        **kwargs: Remaining signal arguments (unused).
    """
    notifications_changed([instance.recipient_id])
