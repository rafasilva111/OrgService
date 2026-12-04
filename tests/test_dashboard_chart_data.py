"""Dashboard chart configs are embedded with json_script, never as raw JS."""

from django.contrib.auth.models import User
from django.urls import reverse


def test_dashboard_charts_use_json_script(client, db):
    client.force_login(User.objects.create_superuser("chart-admin", password="x"))

    body = client.get(reverse("dashboard")).content.decode()

    assert '<script id="requests-chart-data" type="application/json">' in body
    assert '<script id="trend-chart-data" type="application/json">' in body
    assert "new Chart(canvas, {" not in body
    assert '<canvas id="chart-requests-status">' in body
