"""Grant ``request.change_offering`` to the roles ``seed_rbac`` gives it to.

Databases seeded before the permission existed have it on no role, and the
per-service manager clones (``SERVICE_MANAGER_<KEY>``) copy SERVICE_MANAGER's
permissions only when they are seeded. Each clone gets it scoped to the
services its ``service.view`` grant is scoped to (as in 0006).
"""

from django.db import migrations

CODE = "request.change_offering"


def grant_change_offering(apps, schema_editor):
    Permission = apps.get_model("access", "Permission")
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    GrantScope = apps.get_model("access", "GrantScope")

    roles = Role.objects.filter(
        code__in=("SERVICE_MANAGER", "REQUEST_MANAGER")
    ) | Role.objects.filter(is_system=True, code__startswith="SERVICE_MANAGER_")
    if not roles.exists():
        return  # an empty database: seed_rbac creates everything
    permission, _ = Permission.objects.get_or_create(
        code=CODE,
        defaults={"label": "Change a request's service, offering or version", "module": "requests"},
    )
    for role in roles:
        scopes = []
        if role.code.startswith("SERVICE_MANAGER_"):
            scopes = list(
                GrantScope.objects.filter(
                    role_permission__role=role,
                    role_permission__permission__code="service.view",
                    role_permission__active=True,
                    active=True,
                    scope_type="SPECIFIC_SERVICE",
                    service__isnull=False,
                )
            )
            if not scopes:
                continue  # a clone that reaches no service
        grant, created = RolePermission.objects.get_or_create(
            role=role, permission=permission, defaults={"active": True}
        )
        if not created:
            continue
        for scope in scopes:
            GrantScope.objects.get_or_create(
                role_permission=grant,
                scope_type=scope.scope_type,
                service_id=scope.service_id,
                organization_id=scope.organization_id,
                defaults={"active": True},
            )


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0006_service_manager_task_execution"),
    ]

    operations = [
        migrations.RunPython(grant_change_offering, migrations.RunPython.noop),
    ]
