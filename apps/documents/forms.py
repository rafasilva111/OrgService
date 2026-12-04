"""Forms of the document type catalogue: the type and its fields, each with its
reading template (printed labels, where the value is, its format)."""

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.documents.models import DocumentField, DocumentType, ValuePosition

INPUT = (
    "block w-full rounded-lg border border-zinc-300 bg-white px-3 py-2 text-sm text-zinc-900 "
    "shadow-sm outline-none focus:border-indigo-600 focus:ring-2 focus:ring-indigo-600/20"
)


class LinesField(forms.CharField):
    """A list typed one item per line."""

    widget = forms.Textarea(attrs={"rows": 3})

    def prepare_value(self, value):
        if isinstance(value, list | tuple):
            return "\n".join(str(v) for v in value)
        return value

    def to_python(self, value):
        if isinstance(value, list | tuple):
            return [str(v).strip() for v in value if str(v).strip()]
        text = super().to_python(value) or ""
        return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip()))


def _style(form):
    for field in form.fields.values():
        if not isinstance(field.widget, forms.CheckboxInput):
            field.widget.attrs.setdefault("class", INPUT)


class DocumentTypeForm(forms.ModelForm):
    keywords = LinesField(
        label=_("Recognition phrases"),
        required=False,
        help_text=_(
            "One per line: text that shows a file is of this type (accents and case are "
            "ignored). Empty: the content is not checked."
        ),
    )

    class Meta:
        model = DocumentType
        fields = ("label", "code", "description", "machine_readable", "keywords")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        if self.instance.pk:
            # Readings, snapshots and the extraction service's own rules refer to it.
            self.fields["code"].disabled = True


class DocumentFieldForm(forms.ModelForm):
    labels = LinesField(
        label=_("Printed labels"),
        required=False,
        help_text=_("One per line, every way it is printed. Empty: the field name."),
    )

    class Meta:
        model = DocumentField
        fields = (
            "label",
            "code",
            "labels",
            "position",
            "anchor",
            "value_format",
            "occurrence",
            "multiline",
            "validator",
            "description",
            "order",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _style(self)
        self.fields["labels"].widget.attrs["rows"] = 2

    def clean(self):
        data = super().clean()
        if (
            data.get("position") == ValuePosition.AFTER_TEXT
            and not (data.get("anchor") or "").strip()
        ):
            self.add_error("anchor", _("Write the text printed on the line before the value."))
        return data


DocumentFieldFormSet = forms.inlineformset_factory(
    DocumentType,
    DocumentField,
    form=DocumentFieldForm,
    extra=1,
    can_delete=True,
)


class SampleForm(forms.Form):
    """A sample file to try the reading template on (nothing is saved)."""

    sample = forms.FileField(label=_("Sample document"))

    def clean_sample(self):
        from django.conf import settings

        upload = self.cleaned_data["sample"]
        if upload.size > settings.REQUEST_ATTACHMENT_MAX_BYTES:
            raise forms.ValidationError(_("The file is too large."))
        return upload
