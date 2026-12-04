"""Per-request memo of permission checks (apps.common.permission_cache)."""

from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.common.authorization import authorization_scope_q
from apps.common.mixins import user_has_permission_code
from apps.common.permission_cache import PermissionCacheMiddleware
from apps.services.models import Service


def _in_request(fn):
    """Run ``fn`` the way a view would: inside the middleware."""
    result = {}

    def view(_request):
        result["value"] = fn()

    PermissionCacheMiddleware(view)(object())
    return result["value"]


def _member(org_tree, make_user, make_person, make_role, make_membership, *codes):
    user = make_user("cached")
    make_membership(make_person(user=user), org_tree["parish_a"], make_role(permissions=codes))
    return user


def test_repeated_checks_hit_the_database_once_per_request(
    org_tree, make_user, make_person, make_role, make_membership
):
    user = _member(org_tree, make_user, make_person, make_role, make_membership, "service.view")

    def twice():
        with CaptureQueriesContext(connection) as first:
            authorization_scope_q(Service, user, "service.view")
            user_has_permission_code(user, "service.view")
        with CaptureQueriesContext(connection) as second:
            authorization_scope_q(Service, user, "service.view")
            user_has_permission_code(user, "service.view")
        return len(first), len(second)

    first, second = _in_request(twice)
    assert first > 0
    assert second == 0


def test_no_cache_outside_a_request(org_tree, make_user, make_person, make_role, make_membership):
    """Tests and commands always see the current grants."""
    user = _member(org_tree, make_user, make_person, make_role, make_membership)
    assert user_has_permission_code(user, "service.manage") is False

    make_membership(user.person, org_tree["parish_b"], make_role(permissions=("service.manage",)))

    assert user_has_permission_code(user, "service.manage") is True


def test_each_request_starts_with_an_empty_cache(
    org_tree, make_user, make_person, make_role, make_membership
):
    user = _member(org_tree, make_user, make_person, make_role, make_membership)
    assert _in_request(lambda: user_has_permission_code(user, "service.manage")) is False

    make_membership(user.person, org_tree["parish_b"], make_role(permissions=("service.manage",)))

    assert _in_request(lambda: user_has_permission_code(user, "service.manage")) is True
