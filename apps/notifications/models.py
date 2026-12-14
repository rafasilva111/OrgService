"""In-app notifications: what a person should know about, and where to go.

A ``Notification`` belongs to one recipient (a ``Person``). Who gets what, and
when, is decided in :mod:`apps.notifications.notify`; open pages are told over
WebSockets (:mod:`apps.notifications.live`). The only link to another app is the
optional ``task`` (an offering task a step's message came from), kept as a
string reference so this app never imports ``apps.offerings`` at import time.
"""

from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.models import TimeStampedModel


class NotificationKind(models.TextChoices):
    MESSAGE = "MESSAGE", _("Message")
    NEW = "NEW", _("New item in your service")
    ASSIGNED = "ASSIGNED", _("Assigned to you")
    RECEIVED = "RECEIVED", _("Received")
    STATUS = "STATUS", _("Status changed")


class NotificationSubject(models.TextChoices):
    REQUEST = "REQUEST", _("Request")
    INCIDENT = "INCIDENT", _("Incident")
    PROBLEM = "PROBLEM", _("Problem")
    CHANGE = "CHANGE", _("Change")


# Shown text per (kind, subject), translated when displayed so each reader gets
# their own language; MESSAGE notifications show ``message`` as written.
NOTIFICATION_TEXTS = {
    (NotificationKind.NEW, NotificationSubject.REQUEST): _("New request: %(title)s"),
    (NotificationKind.NEW, NotificationSubject.INCIDENT): _("New incident: %(title)s"),
    (NotificationKind.NEW, NotificationSubject.PROBLEM): _("New problem: %(title)s"),
    (NotificationKind.NEW, NotificationSubject.CHANGE): _("New change: %(title)s"),
    (NotificationKind.ASSIGNED, NotificationSubject.REQUEST): _(
        "Request assigned to you: %(title)s"
    ),
    (NotificationKind.ASSIGNED, NotificationSubject.INCIDENT): _(
        "Incident assigned to you: %(title)s"
    ),
    (NotificationKind.ASSIGNED, NotificationSubject.PROBLEM): _(
        "Problem assigned to you: %(title)s"
    ),
    (NotificationKind.RECEIVED, NotificationSubject.REQUEST): _(
        "We received your request: %(title)s"
    ),
    (NotificationKind.RECEIVED, NotificationSubject.INCIDENT): _(
        "We received your incident report: %(title)s"
    ),
    (NotificationKind.RECEIVED, NotificationSubject.CHANGE): _(
        "We received your change request: %(title)s"
    ),
    (NotificationKind.STATUS, NotificationSubject.REQUEST): _(
        "%(title)s: status changed to %(status)s"
    ),
}


def with_url_prefix(path):
    """``path`` under ``settings.URL_PREFIX``, if it is a site path without it yet.

    Links are stored as paths. The ones made by reverse() already carry the
    prefix; links stored before the site moved under one (and the ones typed
    into ``notify_all``) do not.
    """
    from django.conf import settings

    prefix = settings.URL_PREFIX
    if (
        prefix
        and path.startswith("/")
        and not path.startswith("//")
        and path != prefix
        and not path.startswith(prefix + "/")
    ):
        return prefix + path
    return path


class Notification(TimeStampedModel):
    """Something a person should know about: a step's message to them, or a new
    or newly assigned request/incident/problem/change (``apps.offerings.notify``)."""

    recipient = models.ForeignKey(
        "people.Person", on_delete=models.CASCADE, related_name="notifications"
    )
    task = models.ForeignKey(
        "offerings.OfferingTask",
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    kind = models.CharField(
        _("kind"), max_length=16, choices=NotificationKind.choices, default=NotificationKind.MESSAGE
    )
    subject = models.CharField(
        _("subject"), max_length=16, choices=NotificationSubject.choices, blank=True, default=""
    )
    title = models.CharField(_("title"), max_length=255, blank=True, default="")
    message = models.TextField(_("message"), blank=True, default="")
    # The status the item moved to (``STATUS`` notifications): a code, shown translated.
    status = models.CharField(_("status"), max_length=16, blank=True, default="")
    # Where opening the notification goes (a path on this site), if anywhere.
    url = models.CharField(_("link"), max_length=500, blank=True, default="")
    read_at = models.DateTimeField(_("read at"), null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["recipient", "read_at"])]

    @property
    def target_url(self):
        """Where opening it goes: its own link, else the execution its task belongs to."""
        if self.url:
            return with_url_prefix(self.url)
        if self.task_id:
            from django.urls import reverse

            return reverse("offerings:execution_detail", args=[self.task.execution_id])
        return ""

    @property
    def status_label(self):
        from apps.requests.models import RequestStatus

        return dict(RequestStatus.choices).get(self.status, self.status)

    @property
    def text(self):
        template = NOTIFICATION_TEXTS.get((self.kind, self.subject))
        if template is None:
            return self.message
        return template % {"title": self.title, "status": self.status_label}
