"""Resources: multi-table inheritance (Asset/Equipment/Material <- Resource)."""

import pytest
from django.contrib.contenttypes.models import ContentType

from apps.resources.models import (
    Asset,
    Equipment,
    Material,
    Resource,
    ResourceAssignment,
)


@pytest.fixture
def resource_graph(db, org_tree, make_service):
    service = make_service(org_tree["parish_a"])
    asset = Asset.objects.create(
        organization=org_tree["parish_a"],
        code="AST-1",
        name="Fire hydrant",
        resource_type="ASSET",
        serial_number="SN-001",
    )
    equip = Equipment.objects.create(
        organization=org_tree["parish_a"],
        code="EQP-1",
        name="Excavator",
        resource_type="EQUIPMENT",
        equipment_type="excavator",
        capacity="10t",
    )
    material = Material.objects.create(
        organization=org_tree["parish_a"],
        code="MAT-1",
        name="Cement",
        resource_type="MATERIAL",
        unit="bag",
        quantity_on_hand=120,
    )
    return {"service": service, "asset": asset, "equip": equip, "material": material}


@pytest.mark.django_db
def test_multi_table_inheritance(resource_graph):
    g = resource_graph
    assert g["equip"].organization_id == g["asset"].organization_id
    assert g["equip"].equipment_type == "excavator"
    assert g["equip"].capacity == "10t"
    assert g["material"].quantity_on_hand == 120
    # The base table contains every subtype.
    assert Resource.objects.count() == 3
    base = Resource.objects.get(pk=g["equip"].pk)
    assert base.asset.pk == g["equip"].pk
    assert base.asset.equipment.pk == g["equip"].pk


@pytest.mark.django_db
def test_asset_defaults(resource_graph):
    asset = Asset.objects.create(
        organization=resource_graph["asset"].organization,
        name="Truck",
        resource_type="ASSET",
    )
    assert asset.status == "AVAILABLE"
    assert asset.code is None


@pytest.mark.django_db
def test_resource_assignment_generic_target(
    resource_graph, make_person, make_role, make_membership
):
    person = make_person()
    role = make_role()
    membership = make_membership(person, resource_graph["asset"].organization, role)
    assignment = ResourceAssignment.objects.create(
        resource=resource_graph["equip"],
        target_type=ContentType.objects.get_for_model(membership),
        target_id=membership.pk,
        label="driver",
    )
    assert assignment.target == membership
    assert assignment.label == "driver"
    assert resource_graph["equip"].assignments.count() == 1

    assignment.ended_at = None
    assignment.save()
    assert ResourceAssignment.objects.get(pk=assignment.pk).label == "driver"


# ------------------------------------------------------------ one form per type
from django.contrib.auth import get_user_model  # noqa: E402
from django.urls import reverse  # noqa: E402

from apps.resources.models import (  # noqa: E402
    Facility,
    ResourceType,
    Supplier,
    Vehicle,
    normalize_plate,
)


@pytest.fixture
def admin_client(client, db):
    user = get_user_model().objects.create_superuser(username="res_admin", password="x")
    client.force_login(user)
    return client


def _create(client, rtype, data):
    return client.post(reverse("resources:create_type", args=[rtype]), data)


def test_type_picker_links_every_type(admin_client):
    body = admin_client.get(reverse("resources:create")).content.decode()
    for rtype in ResourceType:
        assert reverse("resources:create_type", args=[rtype.value.lower()]) in body


@pytest.mark.parametrize(
    "rtype, own_field",
    [
        ("vehicle", "license_plate"),
        ("equipment", "equipment_type"),
        ("material", "quantity_on_hand"),
        ("facility", "postal_code"),
        ("supplier", "vat_number"),
    ],
)
def test_each_type_has_its_own_fields(admin_client, rtype, own_field):
    form = admin_client.get(reverse("resources:create_type", args=[rtype])).context["form"]
    assert list(form.fields)[:2] == ["organization", "service"]
    assert own_field in form.fields
    assert "resource_type" not in form.fields
    titles = [title for title, _fields in form.fieldsets()]
    assert len(titles) == 2


def test_unknown_type_is_404(admin_client):
    assert admin_client.get(reverse("resources:create_type", args=["boat"])).status_code == 404


def test_vehicle_form_saves_a_vehicle_with_normalised_plate(admin_client, org_tree):
    resp = _create(
        admin_client,
        "vehicle",
        {
            "organization": org_tree["parish_a"].pk,
            "name": "Van",
            "license_plate": "ab 12 cd",
            "make": "Renault",
            "year": 2020,
            "fuel_type": "DIESEL",
            "status": "AVAILABLE",
        },
    )
    assert resp.status_code == 302
    vehicle = Vehicle.objects.get(name="Van")
    assert vehicle.license_plate == "AB-12-CD"
    assert vehicle.resource_type == ResourceType.VEHICLE
    base = Resource.objects.get(pk=vehicle.pk)
    assert base.concrete() == vehicle
    assert ("licence plate", "AB-12-CD") in [(str(k), v) for k, v in base.specs()]
    detail = admin_client.get(resp.headers["Location"]).content.decode()
    assert "AB-12-CD" in detail and "Renault" in detail


def test_vehicle_plate_must_be_valid_and_unique(admin_client, org_tree):
    data = {"organization": org_tree["parish_a"].pk, "name": "Van", "status": "AVAILABLE"}
    resp = _create(admin_client, "vehicle", {**data, "license_plate": "ABC-123"})
    assert resp.status_code == 200 and "license_plate" in resp.context["form"].errors
    assert (
        _create(admin_client, "vehicle", {**data, "license_plate": "AA-00-AA"}).status_code == 302
    )
    resp = _create(admin_client, "vehicle", {**data, "name": "Other", "license_plate": "aa00aa"})
    assert "license_plate" in resp.context["form"].errors
    # Several vehicles without a plate are fine.
    for name in ("No plate 1", "No plate 2"):
        assert _create(admin_client, "vehicle", {**data, "name": name}).status_code == 302


def test_supplier_nif_and_facility_postal_code_are_validated(admin_client, org_tree):
    org = org_tree["parish_a"].pk
    resp = _create(
        admin_client, "supplier", {"organization": org, "name": "S", "vat_number": "123456780"}
    )
    assert "vat_number" in resp.context["form"].errors
    resp = _create(
        admin_client, "supplier", {"organization": org, "name": "S", "vat_number": "123456789"}
    )
    assert resp.status_code == 302 and Supplier.objects.get(name="S").resource_type == "SUPPLIER"
    resp = _create(
        admin_client, "facility", {"organization": org, "name": "F", "postal_code": "2560"}
    )
    assert "postal_code" in resp.context["form"].errors
    resp = _create(
        admin_client, "facility", {"organization": org, "name": "F", "postal_code": "2560-300"}
    )
    assert resp.status_code == 302 and Facility.objects.filter(name="F").exists()


def test_typed_form_keeps_header_context_lock(admin_client, org_tree, make_service):
    svc = make_service(org_tree["parish_a"], "Parks")
    session = admin_client.session
    session["service_context"] = {"pk": svc.pk}
    session.save()
    form = admin_client.get(reverse("resources:create_type", args=["facility"])).context["form"]
    assert form.fields["service"].disabled and form.fields["organization"].disabled
    assert form["service"].value() == svc.pk


def test_normalize_plate():
    assert normalize_plate("aa 00 aa") == "AA-00-AA"
    assert normalize_plate("00-AA-00") == "00-AA-00"


def test_backfill_gives_old_rows_their_subtype(org_tree):
    from importlib import import_module

    from django.apps import apps

    backfill = import_module("apps.resources.migrations.0004_backfill_resource_subtypes").backfill
    truck = Resource.objects.create(
        name="Old truck", resource_type=ResourceType.VEHICLE, organization=org_tree["parish_a"]
    )
    hall = Resource.objects.create(
        name="Old hall", resource_type=ResourceType.FACILITY, organization=org_tree["parish_a"]
    )
    backfill(apps, None)
    backfill(apps, None)  # idempotent
    assert Vehicle.objects.get(pk=truck.pk).name == "Old truck"
    assert Facility.objects.get(pk=hall.pk).name == "Old hall"
    assert Resource.objects.count() == 2
