"""Query budgets for the busiest pages, on the demo dataset.

Permission checks and table rows used to issue queries per code / per row
(92 queries on the dashboard, 282 on the task list). The per-request memo in
``apps.common.permission_cache`` and the list views' ``select_related`` bring
them down; these budgets (measured + ~30% headroom) stop a regression from
creeping back in unnoticed.
"""

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

# Measured on 2026-11-30: p.lopes (3 memberships) / superuser.
BUDGETS = {
    "dashboard": (50, 30),
    "offerings:tasks": (40, 18),
    "requests:index": (34, 14),
    "services:index": (32, 12),
    "offerings:index": (34, 14),
    "organizations:index": (34, 18),
    "people:directory": (38, 18),
}


@pytest.mark.django_db
def test_pages_stay_within_query_budget(client):
    call_command("seed_rbac", verbosity=0)
    call_command("seed_default_data", verbosity=0)
    over = []
    for column, username in enumerate(("p.lopes", "admin")):
        client.force_login(User.objects.get(username=username))
        for name, budgets in BUDGETS.items():
            with CaptureQueriesContext(connection) as queries:
                response = client.get(reverse(name))
            assert response.status_code == 200, (username, name)
            if len(queries) > budgets[column]:
                over.append(f"{username} {name}: {len(queries)} > {budgets[column]}")
    assert not over, "Query budget exceeded:\n" + "\n".join(over)
