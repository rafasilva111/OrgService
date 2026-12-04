"""In-app notifications: the bell, the list, and the actions on one notification."""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.notifications import live
from apps.notifications.models import Notification

NOTIFICATION_DROPDOWN_SIZE = 8


def _mine(request):
    return Notification.objects.filter(recipient__user=request.user).select_related("task")


class NotificationListView(LoginRequiredMixin, BreadcrumbsMixin, View):
    def get(self, request):
        return render(
            request,
            "notifications/notifications.html",
            {
                "notifications": _mine(request),
                "breadcrumbs": [(_("Notifications"), None)],
            },
        )


def render_notification_dropdown(request):
    """The header bell's panel: latest notifications + the badge (out of band)."""
    mine = _mine(request)
    return render(
        request,
        "notifications/_notifications_dropdown.html",
        {
            "notifications": mine[:NOTIFICATION_DROPDOWN_SIZE],
            "unread_count": mine.filter(read_at__isnull=True).count(),
        },
    )


def _notification_redirect(request):
    """HTMX gets the refreshed panel; a plain POST goes back to ``next`` (same host)."""
    if request.headers.get("HX-Request"):
        return render_notification_dropdown(request)
    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("notifications:list")


class NotificationDropdownView(LoginRequiredMixin, View):
    def get(self, request):
        return render_notification_dropdown(request)


class NotificationCountView(LoginRequiredMixin, View):
    """The unread count, for the pages that refresh it when a notification arrives."""

    def get(self, request):
        unread = Notification.objects.filter(
            recipient__user=request.user, read_at__isnull=True
        ).count()
        return JsonResponse({"unread": unread})


class NotificationReadView(LoginRequiredMixin, View):
    def post(self, request, pk):
        notification = get_object_or_404(Notification, pk=pk, recipient__user=request.user)
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=["read_at", "updated_at"])
        return _notification_redirect(request)


class NotificationDeleteView(LoginRequiredMixin, View):
    """Remove one of your notifications once you have seen it (unread ones stay)."""

    def post(self, request, pk):
        notification = get_object_or_404(
            Notification, pk=pk, recipient__user=request.user, read_at__isnull=False
        )
        notification.delete()
        return _notification_redirect(request)


class NotificationOpenView(LoginRequiredMixin, View):
    """Mark as read and go to what the notification is about (or the list)."""

    def get(self, request, pk):
        notification = get_object_or_404(Notification, pk=pk, recipient__user=request.user)
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=["read_at", "updated_at"])
        target = notification.target_url
        if target and url_has_allowed_host_and_scheme(
            target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(target)
        if request.GET.get("back") == "citizen":
            return redirect("citizen:notifications")
        return redirect("notifications:list")


class NotificationReadAllView(LoginRequiredMixin, View):
    def post(self, request):
        now = timezone.now()
        Notification.objects.filter(recipient__user=request.user, read_at__isnull=True).update(
            read_at=now, updated_at=now
        )
        live.user_notifications_changed(request.user.pk)  # their other open pages
        return _notification_redirect(request)
