"""New resource forms: one per resource type, sharing the owner fields.

``RESOURCE_FORMS`` maps a ``ResourceType`` to its form; each form's model sets
``resource_type`` itself, so the type is never picked inside the form.
"""

from datetime import date

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.organizations.models import Organization
from apps.resources.models import (
    AssetStatus,
    Equipment,
    Facility,
    Material,
    ResourceType,
    Supplier,
    Vehicle,
    normalize_plate,
)
from apps.services.models import Service

COMMON_FIELDS = ("organization", "service", "name", "code", "description")


class ResourceBaseForm(forms.ModelForm):
    """Owner + identification fields shared by every resource type.

    ``context_service`` / ``context_organization`` (the header's pick) fill in
    and lock the owner: a selected service also fixes its organization; a
    selected organization only narrows the services to its own.

    Subclasses set ``Meta.model``/``Meta.fields`` and ``details_title``; the
    fields beyond ``COMMON_FIELDS`` form the type's own block.
    """

    details_title = _("Details")

    def __init__(self, *args, user=None, context_service=None, context_organization=None,
                 **kwargs):
        super().__init__(*args, **kwargs)
        if getattr(user, "is_superuser", False):
            orgs = Organization.objects.all()
            services = Service.objects.all()
        else:
            # Only where the user may create resources, not everywhere they can view.
            orgs = Organization.objects.visible_to(user, "resource.create")
            services = Service.objects.visible_to(user, "resource.create")
        self.fields["organization"].queryset = orgs
        self.fields["service"].queryset = services
        self.fields["service"].required = False
        self.fields["organization"].label_from_instance = lambda o: o.name
        self.fields["service"].label_from_instance = lambda s: s.name
        if "status" in self.fields:
            # Assets start available unless said otherwise.
            self.fields["status"].required = False
            self.fields["status"].initial = AssetStatus.AVAILABLE
        for field in self.fields.values():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
        locked = _("Set by the organization/service selected at the top of the page.")
        if context_service is not None and services.filter(pk=context_service.pk).exists():
            self._lock("service", context_service, locked)
            # The service's own organization, even if resource.create is only
            # granted on the service: the owner must match the service.
            self.fields["organization"].queryset = Organization.objects.filter(
                pk=context_service.organization_id
            )
            self._lock("organization", context_service.organization, locked)
        elif context_organization is not None and orgs.filter(
            pk=context_organization.pk
        ).exists():
            self._lock("organization", context_organization, locked)
            self.fields["service"].queryset = services.filter(organization=context_organization)

    def clean_status(self):
        return self.cleaned_data.get("status") or AssetStatus.AVAILABLE

    def _lock(self, name, value, help_text):
        """Pre-fill a field and make it read-only (disabled fields ignore POST)."""
        field = self.fields[name]
        field.initial = value.pk
        field.disabled = True
        field.help_text = help_text

    def fieldsets(self):
        """``(title, [bound fields])`` blocks: owner/identification, then the type's own."""
        common = [self[name] for name in COMMON_FIELDS if name in self.fields]
        details = [self[name] for name in self.fields if name not in COMMON_FIELDS]
        blocks = [(_("Owner and identification"), common)]
        if details:
            blocks.append((self.details_title, details))
        return blocks


ASSET_FIELDS = ("serial_number", "purchase_date", "status")


class VehicleForm(ResourceBaseForm):
    details_title = _("Vehicle details")

    class Meta:
        model = Vehicle
        fields = (
            *COMMON_FIELDS,
            "license_plate",
            "make",
            "model",
            "year",
            "fuel_type",
            "mileage_km",
            "next_inspection",
            *ASSET_FIELDS,
        )

    def clean_license_plate(self):
        plate = self.cleaned_data.get("license_plate")
        return normalize_plate(plate) if plate else None

    def clean_year(self):
        year = self.cleaned_data.get("year")
        if year and year > date.today().year + 1:
            raise forms.ValidationError(_("The year cannot be in the future."))
        return year


class EquipmentForm(ResourceBaseForm):
    details_title = _("Equipment details")

    class Meta:
        model = Equipment
        fields = (*COMMON_FIELDS, "equipment_type", "capacity", *ASSET_FIELDS)


class MaterialForm(ResourceBaseForm):
    details_title = _("Stock")

    class Meta:
        model = Material
        fields = (*COMMON_FIELDS, "quantity_on_hand", "unit", "reorder_level")


class FacilityForm(ResourceBaseForm):
    details_title = _("Facility details")

    class Meta:
        model = Facility
        fields = (
            *COMMON_FIELDS,
            "address",
            "postal_code",
            "area_m2",
            "capacity",
            "opening_hours",
        )


class SupplierForm(ResourceBaseForm):
    details_title = _("Supplier details")

    class Meta:
        model = Supplier
        fields = (
            *COMMON_FIELDS,
            "vat_number",
            "contact_name",
            "email",
            "phone",
            "website",
            "category",
        )


RESOURCE_FORMS = {
    ResourceType.VEHICLE: VehicleForm,
    ResourceType.EQUIPMENT: EquipmentForm,
    ResourceType.MATERIAL: MaterialForm,
    ResourceType.FACILITY: FacilityForm,
    ResourceType.SUPPLIER: SupplierForm,
}

# Type picker cards: (type, icon, description).
RESOURCE_TYPE_CARDS = [
    (ResourceType.VEHICLE, "vehicle", _("Trucks, vans and cars: plate, make, fuel, mileage.")),
    (ResourceType.EQUIPMENT, "equipment", _("Machines and tools: serial number, capacity.")),
    (ResourceType.MATERIAL, "material", _("Consumables tracked by stock: quantity, unit.")),
    (ResourceType.FACILITY, "facility", _("Buildings and spaces: address, area, capacity.")),
    (ResourceType.SUPPLIER, "supplier", _("External providers: NIF, contact, category.")),
]
