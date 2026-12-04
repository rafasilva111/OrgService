from django.urls import path

from . import views

app_name = "documents"

urlpatterns = [
    path("", views.DocumentTypeListView.as_view(), name="index"),
    path("new/", views.DocumentTypeEditView.as_view(), name="create"),
    path("<int:pk>/", views.DocumentTypeDetailView.as_view(), name="detail"),
    path("<int:pk>/edit/", views.DocumentTypeEditView.as_view(), name="edit"),
    path("templates/<slug:code>/", views.DocumentTemplateView.as_view(), name="template"),
]
