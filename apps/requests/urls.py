"""Requests: demand intake into services."""

from django.urls import path

from . import edit_views, task_views, views

app_name = "requests"

urlpatterns = [
    path("", views.RequestListView.as_view(), name="index"),
    path("new/", views.RequestCreateView.as_view(), name="create"),
    path("new/offerings/", views.RequestOfferingOptionsView.as_view(), name="offering_options"),
    path("new/steps/", views.RequestOfferingStepsView.as_view(), name="offering_steps"),
    path("<int:pk>/", views.RequestDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", edit_views.RequestEditView.as_view(), name="edit"),
    path(
        "<int:pk>/change-offering/",
        edit_views.RequestChangeOfferingView.as_view(),
        name="change_offering",
    ),
    path("files/", views.FileListView.as_view(), name="files"),
    path("attachments/<int:pk>/", views.RequestAttachmentView.as_view(), name="attachment"),
    path(
        "appointments/<int:pk>/<str:action>/",
        task_views.AppointmentActionView.as_view(),
        name="appointment_action",
    ),
    path("file-versions/<int:pk>/", task_views.FileVersionView.as_view(), name="file_version"),
    path("generated/<int:pk>/", task_views.GeneratedDocumentView.as_view(), name="generated"),
    path(
        "generated/<int:pk>/preview/",
        task_views.GeneratedDocumentPreviewView.as_view(),
        name="generated_preview",
    ),
    path("<int:pk>/validate/", task_views.RequestValidateRedirectView.as_view(), name="validate"),
    path(
        "<int:pk>/<int:task_pk>/validate/",
        task_views.RequestTaskValidateView.as_view(),
        name="task_validate",
    ),
    path(
        "<int:pk>/<int:task_pk>/schedule/",
        task_views.RequestTaskScheduleView.as_view(),
        name="task_schedule",
    ),
]
