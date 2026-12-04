"""Resources: generic abstraction over vehicles, equipment, materials, facilities.

Class hierarchy (multi-table inheritance keeps every subtype a real
``Resource`` so generic assignments/visibility keep working):
    Resource (generic)
      ├── Asset            (persistent, identifiable)
      │     ├── Equipment  (specialized asset — container, compactor, …)
      │     └── Vehicle    (licence plate, make, fuel, mileage, …)
      ├── Material         (consumable — bags, gloves, fuel, …)
      ├── Facility         (building or space — address, area, capacity)
      └── Supplier         (external provider — NIF, contacts)

Each concrete subtype declares its ``TYPE`` (a ``ResourceType``) and sets
``resource_type`` itself on save; ``RESOURCE_TYPE_MODELS`` maps a type to its
model and ``Resource.concrete()`` returns the subtype instance of a row.

``ResourceAssignment`` points at any assignable target (service, person,
offering task, organization,…) through a ``GenericForeignKey`` to avoid import
cycles between apps.
"""

import re

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.common.models import ActiveModel, SoftDeleteModel, TimeStampedModel


class ResourceType(models.TextChoices):
    VEHICLE = "VEHICLE", _("Vehicle")
    EQUIPMENT = "EQUIPMENT", _("Equipment")
    MATERIAL = "MATERIAL", _("Material")
    FACILITY = "FACILITY", _("Facility")
    SUPPLIER = "SUPPLIER", _("Supplier")


class Resource(SoftDeleteModel, ActiveModel):
    """Generic resource abstraction."""

    # Set on concrete subtypes; saved into ``resource_type``.
    TYPE = None

    _AUTH_ORG_FIELD = "organization"
    _AUTH_SERVICE_FIELD = "service"
    _AUTH_FALLBACK_ORG_FIELD = "organization"

    resource_type = models.CharField(
        _("resource type"),
        max_length=16,
        choices=ResourceType.choices,
        db_index=True,
    )
    name = models.CharField(_("name"), max_length=255)
    code = models.SlugField(_("code"), max_length=64, null=True, blank=True)
    description = models.TextField(_("description"), blank=True, default="")
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="resources",
        null=True,
        blank=True,
    )
    service = models.ForeignKey(
        "services.Service",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resources",
    )

    class Meta:
        verbose_name = _("resource")
        verbose_name_plural = _("resources")
        indexes = [
            models.Index(fields=["organization", "resource_type"]),
            models.Index(fields=["resource_type", "active"]),
        ]

    def __str__(self):
        return f"{self.name} ({self.resource_type})"

    def save(self, *args, **kwargs):
        if self.TYPE:
            self.resource_type = self.TYPE
        super().save(*args, **kwargs)

    def concrete(self):
        """This row as its subtype (e.g. a ``Vehicle``), or itself if it has none."""
        model = RESOURCE_TYPE_MODELS.get(self.resource_type)
        if model is None or isinstance(self, model):
            return self
        return model.objects.filter(pk=self.pk).first() or self

    def specs(self):
        """``(label, value)`` of the subtype's own fields, for display."""
        obj = self.concrete()
        base = {f.name for f in Resource._meta.concrete_fields}
        rows = []
        for field in obj._meta.concrete_fields:
            if field.name in base or field.one_to_one:
                continue
            value = getattr(obj, field.name)
            if field.choices:
                value = getattr(obj, f"get_{field.name}_display")()
            if value in (None, ""):
                continue
            rows.append((field.verbose_name, value))
        return rows


class AssetStatus(models.TextChoices):
    AVAILABLE = "AVAILABLE", _("Available")
    ASSIGNED = "ASSIGNED", _("Assigned")
    MAINTENANCE = "MAINTENANCE", _("In Maintenance")
    RETIRED = "RETIRED", _("Retired")


class Asset(Resource):
    """A persistent, identifiable resource (e.g. vehicle plate RS-023)."""

    serial_number = models.CharField(
        _("serial number"), max_length=64, null=True, blank=True, db_index=True
    )
    purchase_date = models.DateField(_("purchase date"), null=True, blank=True)
    status = models.CharField(
        _("status"), max_length=16, choices=AssetStatus.choices, default=AssetStatus.AVAILABLE
    )

    class Meta:
        verbose_name = _("asset")
        verbose_name_plural = _("assets")

    def __str__(self):
        ident = self.serial_number or self.code or self.pk
        return f"{self.name} ({ident})"


class Equipment(Asset):
    """Specialized equipment (container, compactor, protective gear, …)."""

    TYPE = ResourceType.EQUIPMENT

    equipment_type = models.CharField(_("equipment type"), max_length=128, blank=True, default="")
    capacity = models.CharField(_("capacity"), max_length=64, blank=True, default="")

    class Meta:
        verbose_name = _("equipment")
        verbose_name_plural = _("equipment")

    def __str__(self):
        return f"Equipment: {super().__str__()}"


class Material(Resource):
    """Consumable resource tracked by stock level."""

    TYPE = ResourceType.MATERIAL

    quantity_on_hand = models.DecimalField(
        _("quantity on hand"), max_digits=14, decimal_places=2, default=0
    )
    unit = models.CharField(_("unit"), max_length=32, blank=True, default="")
    reorder_level = models.DecimalField(
        _("reorder level"), max_digits=14, decimal_places=2, null=True, blank=True
    )

    class Meta:
        verbose_name = _("material")
        verbose_name_plural = _("materials")

    def __str__(self):
        return f"Material: {self.name} ({self.quantity_on_hand} {self.unit})"


# Portuguese plates: three pairs, each all letters or all digits (AA-00-AA, 00-AA-00…).
_PLATE_PAIR = r"(?:[A-Z]{2}|[0-9]{2})"
PLATE_RE = re.compile(rf"^{_PLATE_PAIR}-{_PLATE_PAIR}-{_PLATE_PAIR}$")


def normalize_plate(value):
    """``aa00aa`` / ``AA 00 AA`` → ``AA-00-AA`` (unchanged if not 6 characters)."""
    compact = re.sub(r"[\s-]", "", value or "").upper()
    if len(compact) != 6:
        return (value or "").strip().upper()
    return "-".join(compact[i : i + 2] for i in range(0, 6, 2))


def validate_plate(value):
    if not PLATE_RE.match(value or ""):
        raise ValidationError(_("Enter a Portuguese licence plate, e.g. AA-00-AA."))


def validate_nif(value):
    """Portuguese NIF: 9 digits, the last one a mod-11 check digit."""
    if not re.fullmatch(r"\d{9}", value or ""):
        raise ValidationError(_("A NIF has 9 digits."))
    total = sum(int(d) * w for d, w in zip(value[:8], range(9, 1, -1)))
    check = 11 - total % 11
    if (0 if check >= 10 else check) != int(value[8]):
        raise ValidationError(_("This NIF is not valid."))


class FuelType(models.TextChoices):
    DIESEL = "DIESEL", _("Diesel")
    GASOLINE = "GASOLINE", _("Gasoline")
    ELECTRIC = "ELECTRIC", _("Electric")
    HYBRID = "HYBRID", _("Hybrid")
    LPG = "LPG", _("LPG")


class Vehicle(Asset):
    """A vehicle of the fleet (truck, van, car…)."""

    TYPE = ResourceType.VEHICLE

    license_plate = models.CharField(
        _("licence plate"),
        max_length=8,
        null=True,
        blank=True,
        unique=True,
        validators=[validate_plate],
    )
    make = models.CharField(_("make"), max_length=64, blank=True, default="")
    model = models.CharField(_("model"), max_length=64, blank=True, default="")
    year = models.PositiveSmallIntegerField(
        _("year of manufacture"),
        null=True,
        blank=True,
        validators=[MinValueValidator(1900), MaxValueValidator(2100)],
    )
    fuel_type = models.CharField(
        _("fuel"), max_length=16, choices=FuelType.choices, blank=True, default=""
    )
    mileage_km = models.PositiveIntegerField(_("mileage (km)"), null=True, blank=True)
    next_inspection = models.DateField(_("next inspection"), null=True, blank=True)

    class Meta:
        verbose_name = _("vehicle")
        verbose_name_plural = _("vehicles")

    def __str__(self):
        return f"{self.name} ({self.license_plate or self.code or self.pk})"

    def save(self, *args, **kwargs):
        if self.license_plate:
            self.license_plate = normalize_plate(self.license_plate)
        super().save(*args, **kwargs)


class Facility(Resource):
    """A building or space (chapel, hall, depot…). Its parish/municipality is
    its organization."""

    TYPE = ResourceType.FACILITY

    address = models.CharField(_("address"), max_length=255, blank=True, default="")
    postal_code = models.CharField(
        _("postal code"),
        max_length=8,
        blank=True,
        default="",
        validators=[RegexValidator(r"^\d{4}-\d{3}$", _("Use the format 0000-000."))],
    )
    area_m2 = models.DecimalField(
        _("area (m²)"), max_digits=10, decimal_places=2, null=True, blank=True
    )
    capacity = models.PositiveIntegerField(_("capacity (people)"), null=True, blank=True)
    opening_hours = models.CharField(_("opening hours"), max_length=255, blank=True, default="")

    class Meta:
        verbose_name = _("facility")
        verbose_name_plural = _("facilities")


class Supplier(Resource):
    """An external provider of goods or services."""

    TYPE = ResourceType.SUPPLIER

    vat_number = models.CharField(
        _("NIF"), max_length=9, blank=True, default="", validators=[validate_nif]
    )
    contact_name = models.CharField(_("contact person"), max_length=128, blank=True, default="")
    email = models.EmailField(_("email"), blank=True, default="")
    phone = models.CharField(_("phone"), max_length=32, blank=True, default="")
    website = models.URLField(_("website"), blank=True, default="")
    category = models.CharField(_("supply category"), max_length=128, blank=True, default="")

    class Meta:
        verbose_name = _("supplier")
        verbose_name_plural = _("suppliers")


RESOURCE_TYPE_MODELS = {
    ResourceType.VEHICLE: Vehicle,
    ResourceType.EQUIPMENT: Equipment,
    ResourceType.MATERIAL: Material,
    ResourceType.FACILITY: Facility,
    ResourceType.SUPPLIER: Supplier,
}


class ResourceAssignment(TimeStampedModel):
    """Allocation of a resource to a service/person/offering/task/org…"""

    resource = models.ForeignKey(Resource, on_delete=models.CASCADE, related_name="assignments")
    # Assignable target — generic to avoid coupling resource to every domain app.
    target_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    target_id = models.PositiveBigIntegerField()
    target = GenericForeignKey("target_type", "target_id")
    # Optional role of the assignment (driver, responsible, backup…).
    label = models.CharField(_("label"), max_length=128, blank=True, default="")
    started_at = models.DateTimeField(_("started at"), null=True, blank=True)
    ended_at = models.DateTimeField(_("ended at"), null=True, blank=True)

    class Meta:
        verbose_name = _("resource assignment")
        verbose_name_plural = _("resource assignments")

        indexes = [
            models.Index(fields=["resource", "ended_at"]),
            models.Index(fields=["target_type", "target_id"]),
        ]

    def __str__(self):
        return f"{self.resource} → {self.target}"
