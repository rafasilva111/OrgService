from django.contrib import admin

from apps.documents.models import DocumentField, DocumentType, SchemaSnapshot


class DocumentFieldInline(admin.TabularInline):
    model = DocumentField
    extra = 0


@admin.register(DocumentType)
class DocumentTypeAdmin(admin.ModelAdmin):
    list_display = ("label", "code", "machine_readable")
    search_fields = ("label", "code")
    inlines = [DocumentFieldInline]


@admin.register(SchemaSnapshot)
class SchemaSnapshotAdmin(admin.ModelAdmin):
    list_display = ("document_type", "version", "created_at")
    readonly_fields = ("document_type", "version", "schema", "created_at")
