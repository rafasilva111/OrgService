"""Small UI template helpers (self-contained).

Provides:
  * ``icon``        — inline SVG icons (stroke-based);
  * ``pill_class``  — Tailwind classes for status/priority badges;
  * ``fieldvalue``  — dotted-path attribute access inside table cells;
  * ``form_field``  — consistent form-field rendering;
  * ``initials``    — avatar initials from a User;
  * ``minutes``     — whole minutes as a compact duration ("1d", "2h 30min").
"""

from django import forms
from django.template import Library
from django.template.defaultfilters import title
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

register = Library()


# Inline SVG bodies (heroicons-outline style, 24x24 stroke).
ICONS = {
    # File upload dropzone (Lucide).
    "upload-cloud": '<path d="M4 14.899A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.242"/><path d="M12 12v9"/><path d="m16 16-4-4-4 4"/>',
    "file-text": '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
    "dashboard": '<path d="M4 6a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6zm10 0a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2h-2a2 2 0 0 1-2-2V6zM4 16a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-2zm10 0a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v2a2 2 0 0 1-2 2h-2a2 2 0 0 1-2-2v-2z"/>',
    "orgs": '<path d="M19 21V5a2 2 0 0 0-2-2H7a2 2 0 0 0-2 2v16m14 0h2m-2 0h-5m-9 0H3m2 0h5M9 7h1m-1 4h1m4-4h1m-1 4h1m-5 10v-5a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v5m-4 0h4"/>',
    "memberships": '<path d="M17 20h5v-2a3 3 0 0 0-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 0 1 5.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 0 1 9.288 0M15 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm6 3a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM7 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0z"/>',
    "services": '<path d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0 1 12 2.944a11.955 11.955 0 0 1-8.618 3.04A12.02 12.02 0 0 0 3 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z"/>',
    "requests": '<path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2M9 5a2 2 0 0 0 2 2h2a2 2 0 0 0 2-2M9 5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2m-6 9 2 2 4-4"/>',
    "files": '<path d="M7 21h10a2 2 0 0 0 2-2V9.414a1 1 0 0 0-.293-.707l-5.414-5.414A1 1 0 0 0 12.586 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2z"/><path d="M13 3v5a1 1 0 0 0 1 1h5"/>',
    "incidents": '<path d="M13 10V3L4 14h7v7l9-11h-7z"/>',
    "problems": '<path d="M8.228 9c.549-1.165 2.03-2 3.772-2 2.21 0 4 1.343 4 3 0 1.4-1.278 2.575-3.006 2.907-.542.104-.994.54-.994 1.093m0 3h.01M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"/>',
    "changes": '<path d="M4 4v5h.582m15.356 2A8.001 8.001 0 0 0 4.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 0 1-15.357-2m15.357 2H15"/>',
    "offerings": '<path d="M8.684 13.342C8.886 12.938 9 12.482 9 12c0-.482-.114-.938-.316-1.342m0 2.684a3 3 0 1 1 0-2.684m0 2.684 6.632 3.316m-6.632-6 6.632-3.316m0 0a3 3 0 1 0 5.367-2.684 3 3 0 0 0-5.367 2.684zm0 9.316a3 3 0 1 0 5.368 2.684 3 3 0 0 0-5.368-2.684z"/>',
    "executions": '<path d="M14.752 11.168l-3.197-2.132A1 1 0 0 0 10 9.87v4.263a1 1 0 0 0 1.555.832l3.197-2.132a1 1 0 0 0 0-1.664zM21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"/>',
    "resources": '<path d="M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4"/>',
    "people": '<path d="M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0zM12 14a7 7 0 0 0-7 7h14a7 7 0 0 0-7-7z"/>',
    "skills": '<path d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 1 1 7.072 0l-.548.547A3.374 3.374 0 0 0 9.38 17.96l-.548-.547a5 5 0 0 1 .548-.547z"/>',
    "events": '<path d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2z"/>',
    "metrics": '<path d="M9 19v-6a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v6a2 2 0 0 0 2 2h2a2 2 0 0 0 2-2zm0 0V9a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v10m-6 0a2 2 0 0 0 2 2h2a2 2 0 0 0 2-2m0 0V5a2 2 0 0 1 2-2h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-2a2 2 0 0 1-2-2z"/>',
    "kpis": '<path d="M13 7h8m0 0v8m0-8l-8 8-4-4-6 6"/>',
    "roles": '<path d="M15 7a2 2 0 0 1 2 2m4 0a6 6 0 0 1-7.743 5.743L11 17H9v2H7v2H4a1 1 0 0 1-1-1v-2.586a1 1 0 0 1 .293-.707l5.964-5.964A6 6 0 1 1 21 9z"/>',
    "audit": '<path d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0 1 12 2.944a11.955 11.955 0 0 1-8.618 3.04A12.02 12.02 0 0 0 3 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z"/>',
    # Resource types
    "vehicle": '<path d="M3 6h11v9H3zM14 9h4l3 3v3h-7"/><path d="M7.5 18a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3zm10 0a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3z"/>',
    "equipment": '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4 2.5-2.5z"/>',
    "material": '<path d="M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4"/>',
    "facility": '<path d="M3 21h18M5 21V9l7-5 7 5v12M9 21v-6h6v6"/>',
    "supplier": '<path d="M3 9l1.5-5h15L21 9M3 9h18M3 9v11h18V9M8 20v-6h8v6"/>',
    # Utility icons
    "menu": '<path d="M4 6h16M4 12h16M4 18h16"/>',
    "search": '<path d="M21 21l-4.35-4.35M17 11a6 6 0 1 1-12 0 6 6 0 0 1 12 0z"/>',
    "user": '<path d="M5.121 17.804A13.937 13.937 0 0 1 12 16c2.5 0 4.847.655 6.879 1.804M15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm6 2a9 9 0 1 1-18 0 9 9 0 0 1 18 0z"/>',
    "settings": '<path d="M10.343 3.94c.09-.542.56-.94 1.11-.94h1.093c.55 0 1.02.398 1.11.94l.149.894c.07.424.384.764.78.93.398.164.855.142 1.205-.108l.737-.527a1.125 1.125 0 0 1 1.45.12l.773.774c.39.389.44 1.002.12 1.45l-.527.737c-.25.35-.272.806-.108 1.205.166.395.506.71.93.78l.893.149c.543.09.94.56.94 1.11v1.093c0 .55-.397 1.02-.94 1.11l-.893.149c-.424.07-.764.384-.78.93-.164.398-.142.855.108 1.205l.527.737c.32.447.269 1.06-.12 1.45l-.773.774a1.125 1.125 0 0 1-1.45.12l-.737-.527c-.35-.25-.807-.272-1.205-.108-.395.166-.71.506-.78.93l-.149.893c-.09.543-.56.94-1.11.94h-1.093c-.55 0-1.02-.397-1.11-.94l-.149-.893c-.07-.424-.384-.764-.78-.93-.398-.164-.855-.142-1.205.108l-.737.527a1.125 1.125 0 0 1-1.45-.12l-.773-.774a1.125 1.125 0 0 1-.12-1.45l.527-.737c.25-.35.273-.806.108-1.205-.166-.395-.506-.71-.93-.78l-.893-.149c-.543-.09-.94-.56-.94-1.11v-1.093c0-.55.397-1.02.94-1.11l.893-.149c.424-.07.764-.384.78-.93.164-.398.142-.855-.108-1.205l-.527-.737a1.125 1.125 0 0 1 .12-1.45l.773-.774a1.125 1.125 0 0 1 1.45-.12l.737.527c.35.25.807.272 1.205.108.395-.166.71-.506.78-.93l.149-.893zM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z"/>',
    "logout": '<path d="M17 16l4-4m0 0-4-4m4 4H7m6 4v1a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3h4a3 3 0 0 1 3 3v1"/>',
    "bell": '<path d="M14.857 17H9.143M5.429 17h13.142c-.884-.96-1.571-2.297-1.571-5a5 5 0 0 0-10 0c0 2.703-.687 4.04-1.571 5zM10 19a2 2 0 0 0 4 0"/>',
    "plus": '<path d="M12 4v16m8-8H4"/>',
    "x": '<path d="M6 18L18 6M6 6l12 12"/>',
    "filter": '<path d="M3 4a1 1 0 0 1 1-1h16a1 1 0 0 1 .7 1.7L15 11.4v6.6a1 1 0 0 1-.4.8l-4 3A1 1 0 0 1 9 21v-9.6L2.3 4.7A1 1 0 0 1 3 4z"/>',
    "chevron-right": '<path d="M9 5l7 7-7 7"/>',
    "chevron-down": '<path d="M19 9l-7 7-7-7"/>',
    "check": '<path d="M5 13l4 4L19 7"/>',
    "users": '<path d="M17 20h5v-2a3 3 0 0 0-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 0 1 5.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 0 1 9.288 0M15 7a3 3 0 1 1-6 0 3 3 0 0 1 6 0zm6 3a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM7 10a2 2 0 1 1-4 0 2 2 0 0 1 4 0z"/>',
    "trash": '<path d="M4 7h16M10 11v6M14 11v6M5 7l1 12a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/>',
    "list-form": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 9h10M7 13h10M7 17h6"/>',
    "flowchart": '<rect x="3" y="3" width="6" height="5" rx="1"/><rect x="15" y="9.5" width="6" height="5" rx="1"/><rect x="3" y="16" width="6" height="5" rx="1"/><path d="M9 5.5h3a2 2 0 0 1 2 2V12h1M9 18.5h3a2 2 0 0 0 2-2V12"/>',
}


@register.simple_tag
def icon(name: str, class_name: str = "size-5"):
    body = ICONS.get(name)
    if not body:
        return ""
    return format_html(
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" '
        'class="{}" aria-hidden="true">{}</svg>',
        class_name or "size-5",
        mark_safe(body),
    )


@register.simple_tag
def unread_notifications(user):
    from apps.notifications.models import Notification

    return Notification.objects.filter(recipient__user=user, read_at__isnull=True).count()


_PILL_CLASSES = {
    "OPERATIONAL": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "DEGRADED": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "DISRUPTED": "bg-red-50 text-red-700 ring-red-600/20",
    "PAUSED": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "RETIRED": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "NEW": "bg-blue-50 text-blue-700 ring-blue-600/20",
    "IN_PROGRESS": "bg-blue-50 text-blue-700 ring-blue-600/20",
    "INVESTIGATING": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "WAITING": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "RESOLVED": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "CLOSED": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "CANCELLED": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "OPEN": "bg-red-50 text-red-700 ring-red-600/20",
    "DIAGNOSED": "bg-violet-50 text-violet-700 ring-violet-600/20",
    "DRAFT": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "PROPOSED": "bg-violet-50 text-violet-700 ring-violet-600/20",
    "APPROVED": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "IMPLEMENTED": "bg-blue-50 text-blue-700 ring-blue-600/20",
    "VERIFIED": "bg-teal-50 text-teal-700 ring-teal-600/20",
    "REJECTED": "bg-red-50 text-red-700 ring-red-600/20",
    "ROLLED_BACK": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "ACTIVE": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "DEPRECATED": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "AVAILABLE": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "ASSIGNED": "bg-blue-50 text-blue-700 ring-blue-600/20",
    "MAINTENANCE": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "PENDING": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "RUNNING": "bg-blue-50 text-blue-700 ring-blue-600/20",
    "COMPLETED": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "FAILED": "bg-red-50 text-red-700 ring-red-600/20",
    "DONE": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "SCHEDULED": "bg-indigo-50 text-indigo-700 ring-indigo-600/20",
    "RECURRING": "bg-violet-50 text-violet-700 ring-violet-600/20",
    "LOW": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "VERY_LOW": "bg-zinc-100 text-zinc-600 ring-zinc-500/20",
    "MEDIUM": "bg-blue-50 text-blue-700 ring-blue-600/20",
    "HIGH": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "MAJOR": "bg-red-50 text-red-700 ring-red-600/20",
    "URGENT": "bg-orange-50 text-orange-700 ring-orange-600/20",
    "CRITICAL": "bg-red-50 text-red-700 ring-red-600/20",
    "IMMEDIATE": "bg-red-50 text-red-700 ring-red-600/20",
}

_DEFAULT_PILL = "bg-zinc-100 text-zinc-600 ring-zinc-500/20"


# Colours of the execution log's action badges: green done, red failed, amber waiting,
# teal in motion, warm grey for who-does-what, zinc for the rest. No blue or purple.
_ACTIVITY_PILLS = {
    "completed": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "function_succeeded": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "validated": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "form_saved": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "notified": "bg-emerald-50 text-emerald-700 ring-emerald-600/20",
    "failed": "bg-red-50 text-red-700 ring-red-600/20",
    "function_failed": "bg-red-50 text-red-700 ring-red-600/20",
    "rejected": "bg-red-50 text-red-700 ring-red-600/20",
    "queue_failed": "bg-red-50 text-red-700 ring-red-600/20",
    "offering_changed": "bg-red-50 text-red-700 ring-red-600/20",
    "paused": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "pause_edited": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "awaiting_validation": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "retry": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "branch": "bg-amber-50 text-amber-700 ring-amber-600/20",
    "started": "bg-teal-50 text-teal-700 ring-teal-600/20",
    "resumed": "bg-teal-50 text-teal-700 ring-teal-600/20",
    "function_started": "bg-teal-50 text-teal-700 ring-teal-600/20",
    "assigned": "bg-stone-100 text-stone-700 ring-stone-500/20",
    "claimed": "bg-stone-100 text-stone-700 ring-stone-500/20",
}


@register.filter
def activity_pill(action):
    """Classes of the badge of a task history action (``created`` and unknown ones: zinc)."""
    return _ACTIVITY_PILLS.get(str(action), _DEFAULT_PILL)


@register.filter
def pill_class(value):
    return _PILL_CLASSES.get(str(value).strip().upper(), _DEFAULT_PILL)


@register.filter
def fieldvalue(obj, path: str):
    """Resolve a dotted attribute path (e.g. ``service.organization.name``)."""
    current = obj
    for part in str(path).split("."):
        if current is None:
            return ""
        if isinstance(current, dict):
            current = current.get(part)
        else:
            current = getattr(current, part, None)
    return current or ""


@register.filter
def field_display(obj, path: str):
    """Resolve a model choice label, falling back to the existing cell value."""
    parts = str(path).split(".")
    current = obj
    for part in parts[:-1]:
        if current is None:
            return ""
        current = current.get(part) if isinstance(current, dict) else getattr(current, part, None)
    if current is None:
        return ""
    display = getattr(current, f"get_{parts[-1]}_display", None)
    if callable(display):
        return display()
    return title(fieldvalue(obj, path))


@register.filter
def person_services(person):
    """Service names from a person's active service assignments."""
    links = getattr(person, "active_service_actor_links", ())
    return tuple(dict.fromkeys(link.service.name for link in links))


@register.filter
def person_roles(person):
    """Unique active roles from a person's memberships and service assignments."""
    memberships = getattr(person, "active_memberships", ())
    service_links = getattr(person, "active_service_actor_links", ())
    roles = {
        role.pk: role.name
        for role in (
            *(membership.role for membership in memberships),
            *(link.role for link in service_links),
        )
    }
    return tuple(sorted(roles.values(), key=str.casefold))


@register.filter
def elapsed(value, end=None):
    """Timedelta between ``value`` and ``end`` (defaults to now), as "1h 2m 3s"."""
    if not value:
        return "—"
    if end:
        current = end
    else:
        from django.utils import timezone

        current = timezone.now()
    return format_duration(current - value)


@register.filter
def format_duration(value):
    """Render a timedelta in the same format as elapsed time."""
    if value is None:
        return "—"
    seconds = max(int(value.total_seconds()), 0)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


SLA_WARNING_RATIO = 0.8


@register.filter
def sla_level(duration, sla_minutes):
    """``"danger"`` above the SLA (whole minutes), ``"warning"`` from 80% of it.

    Returns ``""`` when there is no duration or SLA to compare.
    """
    from datetime import timedelta

    if duration is None or sla_minutes in (None, ""):
        return ""
    sla = timedelta(minutes=int(sla_minutes))
    if duration > sla:
        return "danger"
    if sla and duration >= sla * SLA_WARNING_RATIO:
        return "warning"
    return ""


@register.filter
def minutes(value, max_parts=2):
    """Whole minutes as a human-readable duration (see ``humanize_minutes``)."""
    from apps.common.durations import humanize_minutes

    return humanize_minutes(value, max_parts=int(max_parts))


@register.filter
def display_name(user):
    from apps.people.models import user_display_name

    return user_display_name(user)


@register.filter
def initials(user):
    if not user:
        return "?"
    name = display_name(user)
    parts = [p for p in name.split() if p][:2]
    return "".join(p[0].upper() for p in parts) if parts else "?"


@register.simple_tag
def form_field(bound_field, size: str = "md", bare: bool = False, **attrs):
    """Consistent stacked form-field rendering.

    Extra ``key=value`` string arguments are forwarded as widget attributes
    (e.g. ``{% form_field form.title autocomplete="off" %}``). ``bare=True``
    leaves out the label and help text (shown elsewhere, e.g. in a column of
    their own); errors are still shown.
    """
    base = (
        "block w-full rounded-lg border border-zinc-300 bg-white px-3 py-2 "
        "text-sm text-zinc-900 shadow-sm outline-none transition "
        "focus:border-indigo-600 focus:ring-2 focus:ring-indigo-600/20 "
        "placeholder:text-zinc-400"
    )
    if size == "sm":
        base = base.replace("px-3 py-2", "px-2.5 py-1.5")
    if size == "lg":
        base = base.replace("px-3 py-2", "px-3.5 py-2.5")

    widget = bound_field.field.widget

    def _as_widget(overrides):
        merged = {**attrs, **overrides}
        return bound_field.as_widget(attrs=merged)

    require = marked_required(bound_field)

    if isinstance(widget, forms.CheckboxInput):
        rendered = bound_field
    elif isinstance(widget, forms.SelectMultiple):
        rendered = _as_widget({"class": base.replace("px-3 py-2", "px-3 py-2.5")})
    elif isinstance(widget, forms.Select):
        rendered = _as_widget({"class": base})
    elif isinstance(widget, forms.Textarea):
        rendered = _as_widget({"class": base + " resize-y min-h-24", "rows": 4})
    else:
        rendered = _as_widget({"class": base})

    html = format_html(
        '<div class="grid gap-1.5">{}{}{}{}</div>',
        (
            format_html(
                '<label class="text-sm font-medium text-zinc-700">{}{}</label>',
                bound_field.label,
                require,
            )
            if bound_field.label and not bare
            else ""
        ),
        rendered,
        # format_html_join keeps the result safe; a plain "".join() would be
        # escaped by the outer format_html and show the <p> tags as text.
        format_html_join(
            "", '<p class="text-xs text-red-600">{}</p>', ((err,) for err in bound_field.errors)
        )
        if bound_field.errors
        else "",
        format_html('<p class="text-xs text-zinc-500">{}</p>', bound_field.help_text)
        if bound_field.help_text and not bare
        else "",
    )
    return html


def marked_required(bound_field):
    if bound_field.field.required:
        return mark_safe(' <span class="text-red-500">*</span>')
    return ""


@register.filter
def has_perm(user, code):
    """``True`` when ``user`` holds ``code`` through an active membership."""
    from apps.common.mixins import user_has_permission_code

    return user_has_permission_code(user, code)


@register.filter
def get_item(mapping, key):
    """Dictionary lookup by key (``{{ dict|get_item:key }}``)."""
    if not mapping:
        return ""
    return mapping.get(key) or ""


# --------------------------------------------------------- step functions
@register.filter
def function_label(code: str) -> str:
    """Display name of an offering step function (``apps.offerings.functions``)."""
    from apps.offerings.functions import function_label as label

    return label(code) if code else ""


@register.filter
def function_description(code: str) -> str:
    """What an offering step function does (its builder description)."""
    from apps.offerings.functions import get_function

    fn = get_function(code) if code else None
    return str(fn.description) if fn else ""


@register.filter
def function_settings(step) -> list[dict]:
    """A FUNCTION step's answers to its function's form (e.g. which template),
    as rows ``{"label", "value", "code", "links"}``; empty for other steps."""
    from apps.offerings.functions import get_function

    fn = get_function(step.function) if getattr(step, "function", "") else None
    return fn.settings(getattr(step, "function_config", None)) if fn else []


@register.filter
def function_validation_url(task) -> str:
    """The page where a person finishes a FUNCTION task that awaits them, or ""
    when it does not wait for anyone."""
    from apps.offerings.execution import awaiting_validation
    from apps.offerings.functions import get_function

    if task is None or not getattr(task, "pk", None) or not awaiting_validation(task):
        return ""
    fn = get_function(task.step.function)
    return fn.validation_url(task) if fn else ""


@register.filter
def function_requires_assignee(task) -> bool:
    """Whether a waiting FUNCTION task must be claimed or assigned to one person
    who finishes it (e.g. «Criar agendamento»)."""
    from apps.offerings.functions import get_function

    fn = get_function(task.step.function)
    return bool(fn and fn.requires_assignee)


@register.simple_tag
def function_card(task, result):
    """How a step function's result is drawn on its task: ``{"template", "tone",
    "icon", "primary"}``. The template is the function's ``card_template``
    (extends ``offerings/functions/_card.html``); ``primary`` its
    ``primary_action`` (a ``CardAction`` or ``None``). Waiting for a person or
    values missing: amber ⏸. Failed: red ✕. Done: green ✓."""
    from apps.offerings.functions import StepFunction, get_function

    result = result or {}
    fn = get_function(result.get("function") or "")
    waiting = getattr(task, "status", "") == "WAITING"  # e.g. for an approval
    if waiting or function_validation_url(task) or (result.get("ok") and result.get("missing")):
        tone, icon = "amber", "⏸"
    elif not result.get("ok"):
        tone, icon = "red", "✕"
    else:
        tone, icon = "green", "✓"
    has_task = task is not None and getattr(task, "pk", None)
    primary = fn.primary_action(task, result) if fn and has_task else None
    if primary is not None and primary.box_tone:  # the function knows better (e.g. running)
        tone, icon = primary.box_tone, {"blue": "▶"}.get(primary.box_tone, icon)
    return {
        "template": fn.card_template if fn else StepFunction.card_template,
        "tone": tone,
        "icon": icon,
        "primary": primary,
    }


@register.simple_tag
def appointments_scheduled_by(task):
    """The appointments a «Criar agendamento» task set, also those handed to the
    «Executar agendamento» task after it (``{% appointments_scheduled_by task as a %}``)."""
    from apps.offerings.functions.create_appointment import scheduled_by

    return scheduled_by(task).select_related("created_by").prefetch_related("participants__person")


@register.filter
def validation_progress(task):
    """For a FUNCTION task with a page where a person finishes it:
    ``{"url", "action", "done", "total"}``, else ``None``."""
    from apps.offerings.functions import get_function

    if task is None or not getattr(task, "pk", None) or not task.step.function:
        return None
    fn = get_function(task.step.function)
    if fn is None or not fn.validation_url_name:
        return None
    progress = fn.progress(task)
    return {**progress, "url": fn.validation_url(task)} if progress else None


@register.filter
def fn_message(item, key: str = "message") -> str:
    """A step-function message, translated now and filled with its params.

    ``item`` is a dict holding ``item[key]`` (English source text) and
    ``params``; text that is not in the catalogue passes through unchanged."""
    from django.utils.translation import gettext

    if not isinstance(item, dict):
        return ""
    text = gettext(str(item.get(key) or ""))
    params = item.get("params") or {}
    try:
        return text % params if params else text
    except (KeyError, ValueError, TypeError):
        return text


# The task card's status box: a step function's report («Formulário preenchido»…),
# a paused task, the pause form. One place for its look; tone = amber | red | green.
STATUS_BOX = {
    "amber": ("border-amber-300 bg-amber-50/50", "text-amber-800"),
    "red": ("border-red-300 bg-red-50/50", "text-red-800"),
    "green": ("border-emerald-200 bg-emerald-50/50", "text-emerald-800"),
    # Running (an appointment in progress…): the blue of the «Em curso» pill.
    "blue": ("border-blue-300 bg-blue-50/50", "text-blue-700"),
}


# Action buttons of a task card (Assumir, Iniciar, Concluir…): one base, one colour
# per meaning. neutral = white with grey border (the default secondary button).
TASK_BUTTON = {
    "neutral": "border-zinc-300 bg-white text-zinc-700 hover:bg-zinc-50",
    "indigo": "border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50",
    "green": "border-emerald-300 bg-white text-emerald-700 hover:bg-emerald-50",
    "red": "border-red-300 bg-white text-red-700 hover:bg-red-50",
    "amber": "border-amber-300 bg-white text-amber-800 hover:bg-amber-50",
    # A toggle that is on (a person or team picked): the active-tab indigo.
    "selected": "border-indigo-600 bg-indigo-50 text-indigo-700 hover:bg-indigo-100",
    # Read-only value (like the read-only inputs: light grey).
    "readonly": "border-zinc-200 bg-zinc-50 text-zinc-600",
    # Read-only and not picked: faded.
    "muted": "border-zinc-100 bg-white text-zinc-300",
}


@register.simple_tag
def task_button(tone="neutral"):
    """Classes of a task card's action button (``<button class="{% task_button 'green' %}">``)."""
    colours = TASK_BUTTON.get(tone, TASK_BUTTON["neutral"])
    return f"rounded border px-2 py-1 text-xs font-medium transition {colours}"


@register.simple_tag
def task_select():
    """Classes of a ``<select>`` among a task card's buttons (same size as ``task_button``)."""
    return (
        "rounded border border-zinc-300 bg-white px-2 py-1 text-xs text-zinc-700 outline-none "
        "focus:border-indigo-600 focus:ring-2 focus:ring-indigo-600/20"
    )


# Tabs (Service tasks scopes, the calendar's Team/Mine): selected and not selected.
TAB_CLASSES = {
    True: "border-indigo-600 bg-indigo-50 text-indigo-700",
    False: "border-zinc-300 bg-white text-zinc-600 hover:bg-zinc-50",
}


# «Linha de dados»: grey «Label: value» pairs (under a step's name, under «Local»…).
DATA_LINE = "flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs text-zinc-500"
DATA_ITEM = "inline-flex whitespace-nowrap"


@register.simple_tag
def data_line():
    """Classes of a «Linha de dados» ``<dl>``; each pair is a ``<div class="{% data_item %}">``
    with ``<dt class="font-medium">Label:</dt><dd class="ml-1">value</dd>``."""
    return DATA_LINE


@register.simple_tag
def data_item():
    """Classes of one «Label: value» pair in a «Linha de dados» (see ``data_line``)."""
    return DATA_ITEM


@register.simple_tag
def tab_class(active=False, size="md"):
    """Classes of a tab (``<a class="{% tab_class scope == 'mine' %}">``)."""
    padding = "px-3 py-1.5" if size == "sm" else "px-3 py-2"
    return f"rounded-lg border {padding} text-sm font-medium {TAB_CLASSES[bool(active)]}"


@register.simple_tag
def status_box(tone="amber"):
    """Classes of the status box (``<div class="{% status_box 'amber' %}">``)."""
    return f"rounded-lg border {STATUS_BOX.get(tone, STATUS_BOX['amber'])[0]} px-4 py-3 text-xs"


@register.simple_tag
def status_box_title(tone="amber"):
    """Classes of the status box's first line (icon and summary)."""
    return f"font-medium {STATUS_BOX.get(tone, STATUS_BOX['amber'])[1]}"


STATUS_BOX_BUTTON = {
    "amber": "bg-amber-700 hover:bg-amber-800",
    "green": "bg-emerald-600 hover:bg-emerald-700",
    "indigo": "bg-indigo-600 hover:bg-indigo-700",
    "blue": "bg-blue-600 hover:bg-blue-700",
}


@register.simple_tag
def status_box_button(tone="amber"):
    """Classes of the solid button on a status box's first line («Preencher», «Guardar»…)."""
    colours = STATUS_BOX_BUTTON.get(tone, STATUS_BOX_BUTTON["amber"])
    return (
        "inline-flex shrink-0 items-center gap-2 rounded-md px-2.5 py-1 font-medium "
        f"text-white shadow-sm {colours}"
    )


@register.filter
def scheduled_appointments(task) -> int:
    """How many appointments a «Criar agendamento» task has (cancelled ones do not count)."""
    from apps.requests.models import AppointmentStatus

    if task is None or not getattr(task, "pk", None):
        return 0
    return task.appointments.exclude(status=AppointmentStatus.CANCELLED).count()


@register.simple_tag
def appointment_actions(appointment, user) -> list:
    """The menu actions of an appointment for ``user`` (``apps.requests.appointments``)."""
    from apps.requests.appointments import available_actions

    return available_actions(appointment, user)


@register.simple_tag
def appointment_edit_form(appointment) -> dict:
    """The «Novo agendamento» form filled with this appointment: ``{"form", "externals"}``."""
    from apps.requests.appointments import edit_form

    form, externals = edit_form(appointment)
    return {"form": form, "externals": externals}


@register.simple_tag
def appointment_approval(appointment) -> dict:
    """For an appointment's «Aprovar» form: ``{"people", "chosen"}``, the team that
    attends and the pks of those already taking part."""
    from apps.requests.appointments import approval_people, approval_teams

    chosen = set(
        appointment.participants.filter(person__isnull=False).values_list("person_id", flat=True)
    )
    return {
        "people": approval_people(appointment),
        "chosen": chosen,
        "chosen_ids": [str(pk) for pk in sorted(chosen)],  # for the toggles' state
        "dom_id": f"attendees-{appointment.pk}",
        "teams": approval_teams(appointment),
    }


@register.filter
def file_validated(attachment_pk) -> bool:
    """Whether a request file's current version was validated by a person."""
    from apps.requests.models import FileStage, RequestAttachment

    if not attachment_pk:
        return False
    return RequestAttachment.objects.filter(
        pk=attachment_pk, current_version__stage=FileStage.VALIDATED
    ).exists()


@register.filter
def file_validations(attachment_pk) -> dict:
    """What a person validated for a request file (its current version, newest
    reading): ``{field code: FieldValidation}``; empty when nothing was."""
    from apps.requests.models import RequestAttachment

    attachment = (
        RequestAttachment.objects.filter(pk=attachment_pk).select_related("current_version").first()
        if attachment_pk
        else None
    )
    if attachment is None or attachment.current_version is None:
        return {}
    reading = attachment.current_version.latest_reading()
    return reading.current_validations() if reading else {}


@register.simple_tag
def attachment_accept() -> str:
    """The ``accept`` attribute for request attachments (``.pdf,.jpg,…``)."""
    from django.conf import settings

    return ",".join(f".{ext}" for ext in settings.REQUEST_ATTACHMENT_EXTENSIONS)


@register.simple_tag
def attachment_caption() -> str:
    """What a request attachment may be: «PDF, JPG, … · up to 10 MB»."""
    from django.conf import settings
    from django.template.defaultfilters import filesizeformat
    from django.utils.translation import gettext

    kinds = ", ".join(ext.upper() for ext in settings.REQUEST_ATTACHMENT_EXTENSIONS)
    return gettext("%(kinds)s · up to %(size)s") % {
        "kinds": kinds,
        "size": filesizeformat(settings.REQUEST_ATTACHMENT_MAX_BYTES),
    }


@register.simple_tag(takes_context=True)
def pause_form(context, task):
    """The task card's ``PauseForm``: bound to what was entered when the last pause
    of this task failed (once, so its errors show), otherwise empty or, for a paused
    task, filled with its current pause."""
    from apps.offerings.execution import PAUSE_DRAFT
    from apps.offerings.forms import PauseForm

    request = context.get("request")
    session = getattr(request, "session", None)
    draft = session.get(PAUSE_DRAFT) if session is not None else None
    if draft and draft.get("task") == getattr(task, "pk", None):
        del session[PAUSE_DRAFT]
        form = PauseForm(data=draft, task=task)
        form.is_valid()  # computes the errors shown under the fields
        return form
    return PauseForm(task=task)


#: Explanations from ocr_service that are always true with OCR only (no vision
#: reading, no MRZ outside identity cards): not shown.
OCR_NOISE = frozenset(
    {
        "only one reading found a value",
        "this document has no machine-readable zone",
        "no machine-readable zone found",
        "no machine-readable zone to prove the date",
        "the MRZ does not carry this field: one reading only",
    }
)


@register.filter
def ocr_reasons(reasons) -> list[str]:
    """ocr_service's explanations for a field, translated, without the noise."""
    from django.utils.translation import gettext

    return [gettext(str(r)) for r in (reasons or []) if str(r) not in OCR_NOISE]


@register.filter
def current_reading(doc) -> dict:
    """A document of «Extrair dados»'s step report, brought up to date: the
    fields of the newest reading of the file (read again, or with a corrected
    template), without the identity-card-only MRZ notes of older results."""
    from apps.requests.models import RequestAttachment

    if not isinstance(doc, dict):
        return doc
    doc = dict(doc)
    doc["stage_errors"] = [
        e for e in doc.get("stage_errors") or [] if "machine-readable zone" not in str(e)
    ]
    attachment = (
        RequestAttachment.objects.filter(pk=doc.get("attachment"))
        .select_related("current_version")
        .first()
        if doc.get("attachment")
        else None
    )
    version = attachment.current_version if attachment else None
    reading = (
        version.readings.exclude(fields=[]).order_by("-created_at", "-pk").first()
        if version
        else None
    )
    if reading is not None and reading.pk != doc.get("reading"):
        doc.update(
            reading=reading.pk,
            fields=reading.fields,
            ocr=reading.ocr,
            ocr_confidence=reading.ocr_confidence,
        )
    return doc


@register.filter
def step_form_rows(task) -> list[dict]:
    """The answers saved on a «Preencher formulário» task (``fill_form.value_rows``)."""
    from apps.offerings.functions.fill_form import value_rows

    return (
        value_rows(task, include_empty=True)
        if task is not None and getattr(task, "pk", None)
        else []
    )


@register.filter
def task_result(task) -> dict:
    """A task's function result, for the result card. A manual function's task
    created before its step became one has none yet: it gets the waiting one
    (or, once its form was filled in, the filled one)."""
    result = getattr(task, "result", None) or {}
    if result.get("function") or not getattr(task, "pk", None):
        return result
    from apps.offerings.execution import awaiting_validation
    from apps.offerings.functions import get_function

    function = get_function(task.step.function) if task.step.function else None
    if function is None or not function.manual:
        return result
    if awaiting_validation(task):
        return {
            **result,
            "function": task.step.function,
            "ok": True,
            "awaits_person": True,
            "summary": str(function.waiting_summary),
        }
    if result.get("values") is not None:  # filled in before results carried ``function``
        from apps.offerings.functions.fill_form import FILLED_SUMMARY

        return {**result, "function": task.step.function, "ok": True, "summary": FILLED_SUMMARY}
    return result
