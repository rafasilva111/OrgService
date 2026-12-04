"""Requests: demands entering an organization/service.

A request asks for one ``ServiceOffering`` of its service; its type is the
offering's ``ServiceOfferingType``. Running the offering produces an
``OfferingExecution`` whose generic ``subject`` points back at the request.
"""

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.models import TimeStampedModel


class RequestStatus(models.TextChoices):
    # Created ahead for a recurring offering's date; its run starts on that date.
    SCHEDULED = "SCHEDULED", _("Planned")
    NEW = "NEW", _("New")
    # From here on the status follows the current step's task (request_link.request_status).
    PENDING = "PENDING", _("Pending")  # nobody is working on it yet
    IN_PROGRESS = "IN_PROGRESS", _("In Progress")
    WAITING = "WAITING", _("Waiting")
    FAILED = "FAILED", _("Failed")
    DONE = "DONE", _("Done")
    CLOSED = "CLOSED", _("Closed")
    CANCELLED = "CANCELLED", _("Cancelled")


class Priority(models.TextChoices):
    VERY_LOW = "VERY_LOW", _("Very low")
    LOW = "LOW", _("Low")
    MEDIUM = "MEDIUM", _("Medium")
    HIGH = "HIGH", _("High")
    URGENT = "URGENT", _("Urgent")
    CRITICAL = "CRITICAL", _("Critical")


class Request(TimeStampedModel):
    """A demand entering the service (new equipment, citizen complaint, …)."""

    _AUTH_ORG_FIELD = "service__organization"
    _AUTH_SERVICE_FIELD = "service"

    service = models.ForeignKey(
        "services.Service", on_delete=models.PROTECT, related_name="requests"
    )
    title = models.CharField(_("title"), max_length=255)
    description = models.TextField(_("description"), blank=True, default="")
    requester = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requests_requested",
    )
    created_by = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requests_created",
    )
    status = models.CharField(
        _("status"), max_length=16, choices=RequestStatus.choices, default=RequestStatus.NEW
    )
    priority = models.CharField(
        _("priority"), max_length=16, choices=Priority.choices, default=Priority.MEDIUM
    )
    assigned_to = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requests_assigned",
    )
    # What is being asked for; the request's type is ``offering.offering_type``.
    # Required in forms (blank=False); nullable in the DB only for legacy rows.
    offering = models.ForeignKey(
        "offerings.ServiceOffering",
        on_delete=models.PROTECT,
        null=True,
        related_name="requests",
        verbose_name=_("service offering"),
    )
    # Answers to the offering's request form (``OfferingFormField.key`` → value).
    # Attachments are ``RequestAttachment`` rows; their entry here holds the
    # attachment id and file name.
    form_data = models.JSONField(_("form answers"), default=dict, blank=True)

    class Meta:
        verbose_name = _("request")
        verbose_name_plural = _("requests")
        indexes = [
            models.Index(fields=["service", "status"]),
            models.Index(fields=["assigned_to", "status"]),
            models.Index(fields=["requester", "status"]),
            models.Index(fields=["priority", "status"]),
        ]

    def __str__(self):
        return f"#{self.pk} {self.title}"


class RequestComment(TimeStampedModel):
    """Communication/history attached to a request."""

    request = models.ForeignKey(Request, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="request_comments",
    )
    body = models.TextField(_("body"))

    class Meta:
        verbose_name = _("request comment")
        verbose_name_plural = _("request comments")
        indexes = [models.Index(fields=["request", "created_at"])]

    def __str__(self):
        return f"Comment on #{self.request_id} by {self.author}"


def attachment_path(instance, filename):
    # Outside any public URL: files are served by a permission-checked view.
    return f"requests/{instance.request_id}/{filename}"


class RequestAttachment(TimeStampedModel):
    """A file uploaded for a request form question of type Attachment."""

    request = models.ForeignKey(Request, on_delete=models.CASCADE, related_name="attachments")
    field_key = models.SlugField(_("form field"), max_length=64)
    file = models.FileField(_("file"), upload_to=attachment_path, max_length=255)
    original_name = models.CharField(_("file name"), max_length=255)
    size = models.PositiveIntegerField(_("size (bytes)"), default=0)
    content_type = models.CharField(_("content type"), max_length=128, blank=True, default="")
    sha256 = models.CharField(_("SHA-256"), max_length=64, blank=True, default="")
    # The version now in use; ``file`` above always holds that version's file.
    current_version = models.ForeignKey(
        "FileVersion",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("current version"),
    )

    class Meta:
        verbose_name = _("request attachment")
        verbose_name_plural = _("request attachments")

    def __str__(self):
        return self.original_name


# ------------------------------------------------------------------ file reading
class FileStage(models.TextChoices):
    """Where one version of a file is: read → (warning) → validated by a person."""

    TO_READ = "to_read", _("To be read")
    WARNING = "warning", _("Warning")
    TO_VALIDATE = "to_validate", _("To validate")
    VALIDATED = "validated", _("Validated")


class FileVersion(TimeStampedModel):
    """One upload of a request's file. Replacing the file adds a version; none is
    ever deleted, so what was read and validated always points at the right file.

    ``stage``: ``to_read`` until it is read; ``warning`` when the automatic checks
    found a problem or could not confirm something; ``to_validate`` when they
    passed; ``validated`` once a person validated every value (or the document).
    """

    attachment = models.ForeignKey(
        RequestAttachment, on_delete=models.CASCADE, related_name="versions"
    )
    number = models.PositiveIntegerField(_("version"))
    file = models.FileField(_("file"), upload_to=attachment_path, max_length=255)
    original_name = models.CharField(_("file name"), max_length=255)
    size = models.PositiveIntegerField(_("size (bytes)"), default=0)
    content_type = models.CharField(_("content type"), max_length=128, blank=True, default="")
    sha256 = models.CharField(_("SHA-256"), max_length=64, blank=True, default="")
    uploaded_by = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("uploaded by"),
    )
    stage = models.CharField(
        _("stage"), max_length=20, choices=FileStage.choices, default=FileStage.TO_READ
    )
    validated_by = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("validated by"),
    )
    validated_at = models.DateTimeField(_("validated at"), null=True, blank=True)

    class Meta:
        verbose_name = _("file version")
        verbose_name_plural = _("file versions")
        ordering = ("attachment", "-number")
        constraints = [
            models.UniqueConstraint(fields=["attachment", "number"], name="file_version_number"),
        ]

    def __str__(self):
        return f"{self.original_name} · v{self.number}"

    @property
    def is_current(self) -> bool:
        return self.attachment.current_version_id == self.pk

    def latest_reading(self):
        """The most recent reading of this version, or ``None``."""
        return self.readings.order_by("-created_at", "-pk").first()


class ReadingState(models.TextChoices):
    """The automatic verdict of one reading (worst of its checks)."""

    OK = "ok", _("Checks passed")
    UNVERIFIED = "unverified", _("Not confirmed")
    PROBLEM = "problem", _("Problem")


class ExtractionStatus(models.TextChoices):
    NONE = "", "—"
    AUTO_ACCEPTED = "auto_accepted", _("Accepted automatically")
    REVIEW_REQUIRED = "review_required", _("Review required")
    FAILED = "failed", _("Failed")


class FileReading(TimeStampedModel):
    """One reading of a file version: the generic checks (file_reader_service),
    the document-type check, and the fields the extraction service read.
    Readings are never edited: reading again adds one, the newest counts."""

    version = models.ForeignKey(FileVersion, on_delete=models.CASCADE, related_name="readings")
    document_type = models.ForeignKey(
        "documents.DocumentType",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="readings",
    )
    schema = models.ForeignKey(
        "documents.SchemaSnapshot",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="readings",
        help_text=_("The exact fields that were asked of the file."),
    )
    task = models.ForeignKey(
        "offerings.OfferingTask",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="readings",
    )
    state = models.CharField(_("state"), max_length=20, choices=ReadingState.choices)
    format = models.CharField(_("format"), max_length=32, blank=True, default="")
    text = models.TextField(_("text read"), blank=True, default="")
    ocr = models.BooleanField(_("read by OCR"), default=False)
    ocr_confidence = models.FloatField(_("OCR confidence"), null=True, blank=True)
    checks = models.JSONField(_("checks"), default=list, blank=True)
    # One row per schema field: code, label, value, confidence, candidates,
    # decision, reasons.
    fields = models.JSONField(_("fields"), default=list, blank=True)
    extraction_status = models.CharField(
        _("extraction"),
        max_length=20,
        blank=True,
        default="",
        choices=ExtractionStatus.choices,
    )
    model = models.CharField(_("model"), max_length=128, blank=True, default="")
    error = models.TextField(_("error"), blank=True, default="")
    # The extraction service's whole answer. Personal data: shown only to who
    # sees the request.
    report = models.JSONField(_("report"), null=True, blank=True)

    class Meta:
        verbose_name = _("file reading")
        verbose_name_plural = _("file readings")
        ordering = ("-created_at", "-pk")

    def __str__(self):
        return f"{self.version} · {self.get_state_display()}"

    def field_codes(self) -> list[str]:
        return [f.get("code") for f in self.fields if f.get("code")]

    def current_validations(self) -> dict:
        """The latest validation of each field: ``{code: FieldValidation}``."""
        out = {}
        for v in self.validations.select_related("validated_by").order_by("created_at", "pk"):
            out[v.field_code] = v
        return out


class FieldValidation(models.Model):
    """A person validated one value read from a file (possibly correcting it).
    Never edited: validating again adds a row and the newest counts."""

    reading = models.ForeignKey(FileReading, on_delete=models.CASCADE, related_name="validations")
    field_code = models.CharField(_("field"), max_length=64)
    field_label = models.CharField(_("field name"), max_length=255, blank=True, default="")
    estimated_value = models.TextField(_("estimated value"), blank=True, default="")
    value = models.TextField(_("value"), blank=True, default="")
    validated_by = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("validated by"),
    )
    created_at = models.DateTimeField(_("validated at"), auto_now_add=True)

    class Meta:
        verbose_name = _("field validation")
        verbose_name_plural = _("field validations")
        ordering = ("-created_at", "-pk")
        indexes = [models.Index(fields=["reading", "field_code"])]

    def __str__(self):
        return f"{self.field_code} = {self.value}"


def generated_path(instance, filename):
    # Next to the request's uploads, never public: served by a permission-checked view.
    return f"requests/{instance.request_id}/generated/{filename}"


class GeneratedDocument(TimeStampedModel):
    """A document the platform wrote for a request (e.g. «Auto de inumação»).

    Kept apart from ``RequestAttachment``: those are the requester's uploads.
    ``values`` holds what a person completed or corrected on the step's
    «Completar» page; they win over what was read when it is written again.
    """

    request = models.ForeignKey(
        Request, on_delete=models.CASCADE, related_name="generated_documents"
    )
    task = models.ForeignKey(
        "offerings.OfferingTask",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="generated_documents",
    )
    template = models.SlugField(_("template"), max_length=64)
    file = models.FileField(_("file"), upload_to=generated_path, max_length=255)
    name = models.CharField(_("file name"), max_length=255)
    filled = models.JSONField(_("filled variables"), default=list, blank=True)
    missing = models.JSONField(_("missing variables"), default=list, blank=True)
    values = models.JSONField(_("completed values"), default=dict, blank=True)

    class Meta:
        verbose_name = _("generated document")
        verbose_name_plural = _("generated documents")
        ordering = ["-created_at"]

    def __str__(self):
        return self.name


# ------------------------------------------------------------------ appointments
class AppointmentStatus(models.TextChoices):
    """Where an appointment is. ``SCHEDULED`` and ``CANCELLED`` are the original ones
    (existing rows keep them); ``IN_PROGRESS`` and ``DONE`` are set by «Start» and «Stop».
    One made on «Agendar» starts ``PENDING_APPROVAL``: a manager of the service approves
    it (and may change its participants) before it is ``SCHEDULED``."""

    PENDING_APPROVAL = "PENDING_APPROVAL", _("Awaiting approval")
    SCHEDULED = "SCHEDULED", _("Scheduled")
    IN_PROGRESS = "IN_PROGRESS", _("In progress")
    DONE = "DONE", _("Done")
    CANCELLED = "CANCELLED", _("Cancelled")


class Appointment(TimeStampedModel):
    """A scheduled date of a request, incident, problem or change (``subject``).

    Created on a «Criar agendamento» step by the person the task is assigned to
    (or by a holder of ``appointment.manage`` on their behalf), or by pausing a
    task «Waiting for a scheduled date» (``kind`` PAUSE, a single date: no
    ``ends_at``). Shown under the subject's «Process data». Never deleted: a
    cancelled one stays, marked ``CANCELLED``."""

    class Kind(models.TextChoices):
        STEP = "STEP", _("Scheduling step")
        PAUSE = "PAUSE", _("Task paused until this date")

    subject_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    subject_id = models.PositiveBigIntegerField()
    subject = GenericForeignKey("subject_type", "subject_id")
    task = models.ForeignKey(
        "offerings.OfferingTask",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointments",
    )
    kind = models.CharField(_("kind"), max_length=8, choices=Kind.choices, default=Kind.STEP)
    title = models.CharField(_("title"), max_length=255)
    description = models.TextField(_("description"), blank=True, default="")
    starts_at = models.DateTimeField(_("starts at"))
    ends_at = models.DateTimeField(_("ends at"), null=True, blank=True)
    location = models.CharField(_("location"), max_length=255, blank=True, default="")
    # A building of the attending service picked for «Local» (its name is copied into
    # ``location``); empty when the place was typed freely.
    facility = models.ForeignKey(
        "resources.Facility",
        verbose_name=_("building"),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointments",
    )
    cancellation_text = models.TextField(_("cancellation text"), blank=True, default="")
    approved_by = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("approved by"),
    )
    approved_at = models.DateTimeField(_("approved at"), null=True, blank=True)
    started_at = models.DateTimeField(_("started at"), null=True, blank=True)
    finished_at = models.DateTimeField(_("finished at"), null=True, blank=True)
    status = models.CharField(
        _("status"),
        max_length=16,
        choices=AppointmentStatus.choices,
        default=AppointmentStatus.SCHEDULED,
    )
    created_by = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("created by"),
    )

    class Meta:
        verbose_name = _("appointment")
        verbose_name_plural = _("appointments")
        ordering = ("starts_at", "pk")
        indexes = [models.Index(fields=["subject_type", "subject_id", "starts_at"])]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__isnull=True)
                | models.Q(ends_at__gt=models.F("starts_at")),
                name="appointment_ends_after_start",
            ),
        ]

    def __str__(self):
        return f"{self.title} · {self.starts_at:%Y-%m-%d %H:%M}"

    @property
    def outside_participants(self):
        """Its participants from outside the platform (no person: family, contractors…)."""
        return [p for p in self.participants.all() if p.person_id is None]

    @property
    def colour_key(self) -> str:
        """Its ``pill_class`` key: the status (the same colours as requests and tasks);
        a pause's date still to come is amber like the paused task."""
        if self.kind == self.Kind.PAUSE and self.status == AppointmentStatus.SCHEDULED:
            return "WAITING"
        if self.status == AppointmentStatus.PENDING_APPROVAL:
            return "WAITING"  # amber, like everything that waits for someone
        return self.status

    @classmethod
    def of(cls, subject):
        """The appointments of a request, incident, problem or change, by date."""
        return (
            cls.objects.filter(
                subject_type=ContentType.objects.get_for_model(subject), subject_id=subject.pk
            )
            .select_related("created_by", "task__step")
            .prefetch_related("participants__person")
        )


class AppointmentParticipant(models.Model):
    """Who takes part in an appointment: a person of the platform (the step's
    group, or its creator) or an outside party (name and contacts)."""

    appointment = models.ForeignKey(
        Appointment, on_delete=models.CASCADE, related_name="participants"
    )
    person = models.ForeignKey(
        "people.Person",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="appointment_participations",
        verbose_name=_("person"),
    )
    name = models.CharField(_("name"), max_length=255, blank=True, default="")
    email = models.EmailField(_("email"), blank=True, default="")
    phone = models.CharField(_("phone"), max_length=32, blank=True, default="")
    role_label = models.CharField(_("role"), max_length=128, blank=True, default="")
    is_creator = models.BooleanField(_("creator"), default=False)

    class Meta:
        verbose_name = _("appointment participant")
        verbose_name_plural = _("appointment participants")
        ordering = ("-is_creator", "pk")
        constraints = [
            models.UniqueConstraint(
                fields=["appointment", "person"],
                condition=models.Q(person__isnull=False),
                name="appointment_participant_person",
            ),
            models.CheckConstraint(
                condition=models.Q(person__isnull=False) | ~models.Q(name=""),
                name="appointment_participant_person_or_name",
            ),
        ]

    def __str__(self):
        return self.display_name

    @property
    def display_name(self) -> str:
        if self.person_id:
            return self.person.full_name
        return self.name
