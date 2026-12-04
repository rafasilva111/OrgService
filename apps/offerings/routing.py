"""WebSocket routes of the offerings app (mounted by config/asgi.py)."""

from django.urls import path

from apps.offerings.consumers import ExecutionConsumer

websocket_urlpatterns = [
    path("ws/executions/<int:pk>/", ExecutionConsumer.as_asgi()),
]
