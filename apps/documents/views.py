"""Document types (the catalogue of what request files can be, with the reading
template of each field) and the Word templates step functions fill."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View

from apps.common.breadcrumbs import BreadcrumbsMixin
from apps.common.mixins import PermissionRequiredMixin, user_has_permission_code
from apps.common.tables.config import Column, Filter, FilterKind, TableConfig
from apps.common.tables.views import TableView
from apps.documents.forms import DocumentFieldFormSet, DocumentTypeForm, SampleForm
from apps.documents.models import DocumentType
from apps.documents.templating import template_path


class DocumentTemplateView(LoginRequiredMixin, View):
    """The ``.docx`` of a template (to review it or edit it in Word)."""

    def get(self, request, code):
        if not user_has_permission_code(request.user, "offering.view"):
            raise PermissionDenied
        try:
            path = template_path(code)
        except FileNotFoundError as exc:
            raise Http404 from exc
        return FileResponse(path.open("rb"), as_attachment=True, filename=f"{code}.docx")



# ----------------------------------------------------------------- catalogue
VIEW, MANAGE = "offering.view", "document.manage"


def can_manage(user) -> bool:
    return user_has_permission_code(user, MANAGE)


class DocumentTypeListView(BreadcrumbsMixin, PermissionRequiredMixin, TableView):
    """The document types files can be, with how each is read."""

    model = DocumentType
    template_name = "documents/index.html"
    platform_codes = (VIEW,)
    use_header_scope = False
    table_config = TableConfig(
        key="document_types",
        columns=[
            Column("label", _("Document type"), sortable=True, searchable=True),
            Column("code", _("Code"), sortable=True, searchable=True),
            Column(
                "machine_readable",
                _("Read automatically"),
                sortable=True,
                filter=Filter(
                    FilterKind.CHOICE, choices=[("True", _("Yes")), ("False", _("No"))]
                ),
                template="partials/bool.html",
            ),
            Column("field_count", _("Fields"), sortable=True),
            Column("question_count", _("Questions using it"), sortable=True),
            Column("reading_count", _("Files read"), sortable=True),
        ],
        default_sort="label",
        caption="Document types",
        empty_headline="No document types",
        empty_body="Create one, or run seed_default_data to load the catalogue.",
        row_url_name="documents:detail",
    )
    breadcrumb_title = _("Document types")
    breadcrumb_parent = (_("Files"), "requests:files")

    def get_base_queryset(self):
        return DocumentType.objects.annotate(
            field_count=Count("fields", distinct=True),
            question_count=Count("form_fields", distinct=True),
            reading_count=Count("readings__version__attachment", distinct=True),
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_manage"] = can_manage(self.request.user)
        return ctx


class DocumentTypeDetailView(BreadcrumbsMixin, PermissionRequiredMixin, TemplateView):
    """One document type: its fields and reading template, the request-form
    questions that ask for it, the latest files read, and a place to try the
    template on a sample document (nothing is saved)."""

    template_name = "documents/detail.html"
    platform_codes = (VIEW,)
    breadcrumb_parent = (_("Document types"), "documents:index")

    def get_breadcrumb_title(self):
        return self.document_type.label

    def dispatch(self, request, *args, **kwargs):
        self.document_type = get_object_or_404(DocumentType, pk=kwargs["pk"])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from apps.common.mixins import visible_services
        from apps.offerings.models import OfferingFormField
        from apps.requests.models import FileReading
        from apps.requests.views import visible_requests

        ctx = super().get_context_data(**kwargs)
        doc_type = self.document_type
        readings = (
            FileReading.objects.filter(
                document_type=doc_type,
                version__attachment__request__in=visible_requests(self.request.user),
            )
            .select_related("version__attachment__request")
            .order_by("-created_at", "-pk")
        )
        latest, seen = [], set()
        for reading in readings[:50]:
            if reading.version.attachment_id not in seen:
                seen.add(reading.version.attachment_id)
                latest.append(reading)
            if len(latest) == 10:
                break
        ctx.update(
            document_type=doc_type,
            fields=doc_type.fields.order_by("order", "pk"),
            questions=OfferingFormField.objects.filter(
                document_type=doc_type,
                offering__service__in=visible_services(self.request.user),
            ).select_related("offering__service").order_by("offering__name", "-offering__version"),
            latest=latest,
            can_manage=can_manage(self.request.user),
            sample_form=kwargs.get("sample_form") or SampleForm(),
            sample=kwargs.get("sample"),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        """Try the reading template on a sample document."""
        from apps.documents.extractor import ExtractorClient, ExtractorError
        from apps.documents.recognition import can_recognise, looks_like

        form = SampleForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(sample_form=form), status=400)
        upload = form.cleaned_data["sample"]
        data = upload.read()
        sample = {"name": upload.name}
        try:
            report = ExtractorClient().extract(data, upload.name, self.document_type)
        except ExtractorError as exc:
            sample["error"] = str(exc)
        else:
            sample["fields"] = [
                {
                    "label": next(
                        (f.label for f in self.document_type.fields.all() if f.code == row["name"]),
                        row["name"],
                    ),
                    "value": row.get("value"),
                    "confidence": row.get("confidence"),
                }
                for row in report.get("fields", [])
            ]
            sample["text"] = (report.get("ocr_text") or "")[:5000]
            if can_recognise(self.document_type):
                sample["recognised"] = looks_like(self.document_type, sample["text"])
                sample["checked"] = True
        return self.render_to_response(self.get_context_data(sample=sample))


class DocumentTypeEditView(BreadcrumbsMixin, PermissionRequiredMixin, TemplateView):
    """Create (no ``pk``) or edit a document type and its fields' reading templates."""

    template_name = "documents/form.html"
    platform_codes = (MANAGE,)
    breadcrumb_parent = (_("Document types"), "documents:index")

    def dispatch(self, request, *args, **kwargs):
        pk = kwargs.get("pk")
        self.object = get_object_or_404(DocumentType, pk=pk) if pk else None
        return super().dispatch(request, *args, **kwargs)

    def get_breadcrumb_title(self):
        return self.object.label if self.object else _("New document type")

    def forms(self, data=None):
        instance = self.object or DocumentType()
        return (
            DocumentTypeForm(data, instance=instance),
            DocumentFieldFormSet(data, instance=instance, prefix="fields"),
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        form, formset = kwargs.get("forms") or self.forms()
        ctx.update(object=self.object, form=form, formset=formset)
        return ctx

    def post(self, request, *args, **kwargs):
        form, formset = self.forms(request.POST)
        if not (form.is_valid() and formset.is_valid()):
            return self.render_to_response(
                self.get_context_data(forms=(form, formset)), status=400
            )
        with transaction.atomic():
            doc_type = form.save()
            formset.instance = doc_type
            formset.save()
        messages.success(request, _("Document type saved."))
        return redirect("documents:detail", pk=doc_type.pk)
