"""Seed the default RBAC catalogue (permissions + roles).

Usage: ``python manage.py seed_rbac``
Idempotent: existing codes are updated, missing ones created.
"""

from django.core.management.base import BaseCommand

from apps.access.models import Permission, Role, RolePermission
from apps.access.scoping import ORG_WIDE_ROLE_CODES, ensure_org_wide_scopes

PERMISSIONS = [
    ("service.view", "View service", "services"),
    ("service.manage", "Manage service", "services"),
    ("request.view", "View request", "requests"),
    ("request.create", "Create request", "requests"),
    ("request.update", "Update request", "requests"),
    ("request.assign", "Assign request", "requests"),
    ("request.close", "Close request", "requests"),
    ("request.change_offering", "Change a request's service, offering or version", "requests"),
    ("incident.view", "View incident", "incidents"),
    ("incident.create", "Create incident", "incidents"),
    ("incident.assign", "Assign incident", "incidents"),
    ("incident.resolve", "Resolve incident", "incidents"),
    ("problem.view", "View problem", "problems"),
    ("problem.manage", "Manage problem", "problems"),
    ("offering.view", "View offering", "offerings"),
    ("offering.execute", "Execute offering", "offerings"),
    ("offering.manage", "Manage offering", "offerings"),
    ("appointment.manage", "Manage appointments of automatic scheduling steps", "offerings"),
    ("document.manage", "Manage document types and their reading templates", "documents"),
    ("resource.view", "View resource", "resources"),
    ("resource.manage", "Manage resource", "resources"),
    ("metrics.view", "View metrics", "metrics"),
    ("metrics.export", "Export metrics", "metrics"),
    ("dashboard.aggregate", "View protected aggregate reports", "dashboard"),
    ("change.view", "View change", "changes"),
    ("change.approve", "Approve change", "changes"),
    ("change.manage", "Manage change", "changes"),
    ("people.view", "View people", "people"),
    ("people.manage", "Manage people", "people"),
    ("event.view", "View events", "events"),
    ("audit.view", "View audit log", "audit"),
    ("organization.view", "View organization", "organizations"),
    ("organization.manage", "Manage organization", "organizations"),
    ("organization.create", "Create organization", "organizations"),
    ("organization.delete", "Delete organization", "organizations"),
    ("service.create", "Create service", "services"),
    ("service.delete", "Delete service", "services"),
    ("people.create", "Create person", "people"),
    ("people.delete", "Delete person", "people"),
    ("resource.create", "Create resource", "resources"),
    ("resource.delete", "Delete resource", "resources"),
    ("role.view", "View role", "access"),
    ("role.create", "Create role", "access"),
    ("role.manage", "Manage role", "access"),
    ("role.delete", "Delete role", "access"),
]

ROLES = {
    "EXECUTIVE": [
        "organization.view",
        "organization.manage",
        "organization.create",
        "organization.delete",
        "service.view",
        "service.create",
        "service.delete",
        "offering.view",
        "people.view",
        "people.manage",
        "people.create",
        "people.delete",
        "dashboard.aggregate",
        "change.approve",
        "audit.view",
        "role.view",
        "role.create",
        "role.manage",
        "role.delete",
    ],
    "SERVICE_MANAGER": [
        "organization.view",
        "service.view",
        "service.manage",
        "service.create",
        "service.delete",
        "request.view",
        "request.create",
        "request.update",
        "request.assign",
        "request.close",
        "request.change_offering",
        "incident.view",
        "incident.create",
        "incident.assign",
        "incident.resolve",
        "problem.view",
        "problem.manage",
        "offering.view",
        "offering.execute",
        "offering.manage",
        "appointment.manage",
        "document.manage",
        "resource.view",
        "resource.manage",
        "metrics.view",
        "metrics.export",
        "change.view",
        "change.manage",
        "event.view",
    ],
    "OPERATIONS_MANAGER": [
        "organization.view",
        "service.view",
        "request.view",
        "request.assign",
        "request.close",
        "incident.view",
        "incident.assign",
        "incident.resolve",
        "problem.manage",
        "offering.view",
        "offering.execute",
        "resource.manage",
        "resource.create",
        "resource.delete",
        "change.manage",
        "metrics.view",
    ],
    "OPERATOR": [
        "request.view",
        "request.update",
        "incident.view",
        "incident.create",
        "offering.view",
        "offering.execute",
        "resource.view",
    ],
    "REQUEST_MANAGER": [
        "request.view",
        "request.create",
        "request.update",
        "request.assign",
        "request.close",
        "request.change_offering",
        "offering.view",
        "offering.execute",
    ],
    "INCIDENT_MANAGER": [
        "incident.view",
        "incident.create",
        "incident.assign",
        "incident.resolve",
        "problem.view",
        "offering.view",
        "offering.execute",
    ],
    "PROBLEM_MANAGER": [
        "problem.view",
        "problem.manage",
        "incident.view",
        "change.manage",
        "change.approve",
        "metrics.view",
        "service.view",
        "offering.view",
    ],
    "ANALYST": [
        "dashboard.aggregate",
        "service.view",
        "offering.view",
    ],
    "SUPPLIES_MANAGER": [
        "resource.view",
        "resource.manage",
        "resource.create",
        "resource.delete",
        "offering.execute",
        "change.view",
        "change.manage",
    ],
}


class Command(BaseCommand):
    help = "Seed default RBAC permissions and roles (idempotent)."

    def handle(self, *args, **options):
        perms = {}
        for code, label, module in PERMISSIONS:
            p, _ = Permission.objects.update_or_create(
                code=code, defaults={"label": label, "module": module}
            )
            perms[code] = p

        for code, perm_codes in ROLES.items():
            role, _ = Role.objects.update_or_create(
                code=code,
                defaults={"name": code.replace("_", " ").title(), "is_system": True},
            )
            desired_permission_codes = set(perm_codes)
            for pcode in perm_codes:
                RolePermission.objects.update_or_create(
                    role=role,
                    permission=perms[pcode],
                    defaults={"active": True},
                )
            retired = {
                "EXECUTIVE": {"metrics.view", "metrics.export"},
                "ANALYST": {
                    "request.view",
                    "incident.view",
                    "problem.view",
                    "metrics.view",
                    "metrics.export",
                },
            }
            role.rolepermissions.filter(
                permission__code__in=retired.get(code, set()) - desired_permission_codes
            ).delete()
            if code in ORG_WIDE_ROLE_CODES:
                ensure_org_wide_scopes(role, perm_codes)

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {Permission.objects.count()} permissions and {Role.objects.count()} roles."
            )
        )
