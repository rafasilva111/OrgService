"""Give existing resources the subtype row of their ``resource_type``.

Before 0003 the New resource form saved plain ``Resource`` rows whatever their
type. This inserts only the missing child rows (``save_base(raw=True)`` skips
the parents), so ids and assignments are kept. Asset-based types (vehicle,
equipment) also get their ``Asset`` row first.
"""

from django.db import migrations

ASSET_TYPES = {"VEHICLE": "Vehicle", "EQUIPMENT": "Equipment"}
DIRECT_TYPES = {"MATERIAL": "Material", "FACILITY": "Facility", "SUPPLIER": "Supplier"}


def backfill(apps, schema_editor):
    Resource = apps.get_model("resources", "Resource")
    Asset = apps.get_model("resources", "Asset")

    for rtype, model_name in DIRECT_TYPES.items():
        model = apps.get_model("resources", model_name)
        have = model.objects.values("pk")
        for pk in (
            Resource.objects.filter(resource_type=rtype)
            .exclude(pk__in=have)
            .values_list("pk", flat=True)
        ):
            model(resource_ptr_id=pk).save_base(raw=True)

    for rtype, model_name in ASSET_TYPES.items():
        model = apps.get_model("resources", model_name)
        have = model.objects.values("pk")
        for pk in (
            Resource.objects.filter(resource_type=rtype)
            .exclude(pk__in=have)
            .values_list("pk", flat=True)
        ):
            if not Asset.objects.filter(pk=pk).exists():
                Asset(resource_ptr_id=pk).save_base(raw=True)
            model(asset_ptr_id=pk, resource_ptr_id=pk).save_base(raw=True)


class Migration(migrations.Migration):
    dependencies = [("resources", "0003_resource_subtypes")]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
