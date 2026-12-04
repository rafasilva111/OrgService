"""Per-request memo for permission checks.

A single page asks ``user_has_permission_code`` about the same codes many times
(navigation, view gates, templates), and each answer is a database query. The
middleware opens a fresh cache for every request and drops it afterwards, so an
answer never outlives the request that computed it.

Outside a request (tests, management commands, Celery tasks) no cache is open
and every check hits the database, so results can never be stale there.
"""

from contextvars import ContextVar

_cache: ContextVar[dict | None] = ContextVar("permission_cache", default=None)


def get_request_cache() -> dict | None:
    """The current request's cache, or ``None`` outside a request."""
    return _cache.get()


def request_memo(key, compute):
    """``compute()`` once per request for ``key``; uncached outside a request."""
    cache = _cache.get()
    if cache is None:
        return compute()
    if key not in cache:
        cache[key] = compute()
    return cache[key]


class PermissionCacheMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _cache.set({})
        try:
            return self.get_response(request)
        finally:
            _cache.reset(token)
