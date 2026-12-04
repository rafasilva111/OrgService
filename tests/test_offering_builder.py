"""Service offering builder: plan parsing/validation, draft → publish lifecycle,
new versions, branches (on error) and permissions."""

import json
from datetime import UTC

import pytest
from django.urls import reverse

from apps.offerings.builder import parse_definition, save_definition, validate_graph
from apps.offerings.models import (
    ExecutionStatus,
    OfferingExecution,
    OfferingStatus,
    OfferingTransition,
    ServiceOffering,
    ServiceOfferingType,
    StepType,
    TransitionOutcome,
)
from apps.requests.models import Priority
from apps.services.models import ServiceActor

pytestmark = pytest.mark.django_db

MANAGER_PERMS = [
    "service.view",
    "offering.view",
    "offering.manage",
    "request.create",
    "organization.view",
]


def _parse(definition, roles=(), offerings=()):
    return parse_definition(json.dumps(definition), roles=roles, offerings=offerings)


# ----------------------------------------------------------------- parsing
def test_next_defaults_to_the_following_step_and_last_to_end():
    result = _parse([{"key": "a", "name": "A"}, {"key": "b", "name": "B"}])
    assert result.ok
    assert [(s.key, s.next, s.on_error) for s in result.steps] == [
        ("a", "b", ""),
        ("b", "end", ""),
    ]


def test_parse_reports_problems_per_step():
    result = _parse(
        [
            {"key": "a", "name": ""},
            {"key": "b", "name": "B", "next": "missing"},
            {"key": "c", "name": "C", "on_error": "c"},
            {"key": "d", "name": "D", "step_type": "NOTIFY"},
            {"key": "e", "name": "E", "sla": "-5"},
            {"key": "f", "name": "F", "service_offering": 999},
        ]
    )
    assert not result.ok
    # "D" has no message, so it is simply a task now (type is inferred).
    assert set(result.step_errors) == {0, 1, 2, 4, 5}
    assert result.steps[1].next == "c"  # invalid ref dropped → default following
    assert result.steps[2].on_error == ""


def test_parse_rejects_garbage():
    result = parse_definition("not json", roles=[], offerings=[])
    assert not result.ok and result.errors


def test_validate_graph_rules():
    ok = _parse(
        [
            {"key": "work", "name": "Work"},
            {"key": "check", "name": "Check", "next": "end", "on_error": "work"},  # rework loop
        ]
    ).steps
    assert validate_graph(ok) == []

    unreachable = _parse(
        [{"key": "a", "name": "A", "next": "end"}, {"key": "b", "name": "Orphan"}]
    ).steps
    assert any("Orphan" in e for e in validate_graph(unreachable))

    stuck = _parse(
        [{"key": "a", "name": "A", "next": "b"}, {"key": "b", "name": "B", "next": "a"}]
    ).steps
    assert any("never lead to the end" in e for e in validate_graph(stuck))

    assert validate_graph([])


# --------------------------------------------------------------- fixtures
@pytest.fixture
def ctx(client, make_user, make_person, make_role, make_membership, org_tree, make_service):
    otype = ServiceOfferingType.objects.create(code="FUNERAL", name="Serviço funerário")
    cemetery = make_service(org_tree["parish_a"], "Cemitérios")
    cleaning_service = make_service(org_tree["parish_a"], "Limpeza Urbana")
    cleaning = ServiceOffering.objects.create(
        service=cleaning_service,
        name="Limpeza de espaço público",
        status=OfferingStatus.ACTIVE,
        sla_minutes=480,  # 8h total
        description="Limpeza de ruas e espaços verdes.",
        offering_type=ServiceOfferingType.objects.create(code="CLEANING", name="Limpeza"),
    )
    outside = make_service(org_tree["parish_b"], "Outside")
    role = make_role(permissions=MANAGER_PERMS)
    user = make_user()
    person = make_person(user, name="Manager")
    make_membership(person, org_tree["parish_a"], role)
    ServiceActor.objects.create(service=cemetery, role=role, person=person)
    ServiceActor.objects.create(service=cleaning_service, role=role, person=person)
    assert client.login(username=user.username, password="x")
    return {
        "client": client,
        "type": otype,
        "cemetery": cemetery,
        "cleaning": cleaning,
        "outside": outside,
        "role": role,
    }


def _plan(ctx):
    return [
        {"key": "validate", "name": "Validar documentação", "on_error": "notify"},
        {
            "key": "burial",
            "name": "Realizar inumação",
            "role": ctx["role"].pk,
            "sla": 60,
            "service_offering": ctx["cleaning"].pk,
            "next": "end",
        },
        {
            "key": "notify",
            "name": "Notificar requerente",
            "step_type": "NOTIFY",
            "message": "Falta documentação.",
            "next": "end",
        },
    ]


def _post(ctx, url, plan, action="save", **fields):
    data = {
        "service": ctx["cemetery"].pk,
        "name": "Realizar um funeral",
        "offering_type": ctx["type"].pk,
        "on_request": "on",
        "description": "",
        "default_priority": Priority.VERY_LOW,
        "definition": json.dumps(plan),
        "action": action,
    }
    data.update(fields)
    return ctx["client"].post(url, data)


# ------------------------------------------------------------------ views
def test_list_shows_new_button_to_managers(ctx):
    body = ctx["client"].get(reverse("offerings:index")).content.decode()
    assert reverse("offerings:create") in body


def test_create_draft_builds_steps_and_branches(ctx):
    response = _post(ctx, reverse("offerings:create"), _plan(ctx))
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert response.status_code == 302
    assert response.url == reverse("offerings:edit", args=[offering.pk])
    assert offering.status == OfferingStatus.DRAFT and offering.version == 1
    assert offering.offering_type == ctx["type"]
    assert offering.default_priority == Priority.VERY_LOW

    steps = list(offering.steps.order_by("order"))
    assert [s.step_type for s in steps] == [
        StepType.START,
        StepType.APPROVAL,  # has an error branch
        StepType.TASK,  # handed to another service
        StepType.NOTIFY,  # has a message for the requester
        StepType.END,
    ]
    start, validate, burial, notify, end = steps
    # Handed to another service: SLA/type come from the offering, role from its service.
    assert burial.service_offering == ctx["cleaning"]
    assert burial.sla_minutes == 480 and burial.responsible_role == ctx["role"]
    assert burial.step_type == StepType.TASK
    # Total = normal path (validate + burial); the error branch (notify) is excluded.
    assert offering.sla_minutes == 480
    assert notify.message == "Falta documentação."
    edges = {
        (t.from_step.code, t.to_step.code, t.outcome)
        for t in OfferingTransition.objects.filter(offering=offering)
    }
    assert edges == {
        ("start", "validate", TransitionOutcome.SUCCESS),
        ("validate", "burial", TransitionOutcome.SUCCESS),
        ("validate", "notify", TransitionOutcome.FAILURE),
        ("burial", "end", TransitionOutcome.SUCCESS),
        ("notify", "end", TransitionOutcome.SUCCESS),
    }


def test_editor_reopens_draft_with_its_plan(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx))
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    body = ctx["client"].get(reverse("offerings:edit", args=[offering.pk])).content.decode()
    definition = json.loads(
        body.split('id="editor-definition" type="application/json">')[1].split("</script>")[0]
    )
    assert [d["key"] for d in definition] == ["validate", "burial", "notify"]
    assert definition[0]["on_error"] == "notify"
    assert definition[0]["next"] == ""  # follows the list order
    assert definition[1]["next"] == "end"


def test_offering_priority_can_be_set_and_edited(ctx):
    create = ctx["client"].get(reverse("offerings:create")).content.decode()
    assert '<option value="VERY_LOW" selected>' in create
    _post(ctx, reverse("offerings:create"), _plan(ctx), default_priority="HIGH")
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert offering.default_priority == Priority.HIGH
    detail = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert 'Default priority: <span class="rounded-full' in detail
    assert 'bg-amber-50 text-amber-700 ring-amber-600/20">High</span>' in detail
    response = _post(
        ctx, reverse("offerings:edit", args=[offering.pk]), _plan(ctx), default_priority="LOW"
    )
    assert response.status_code == 302
    offering.refresh_from_db()
    assert offering.default_priority == Priority.LOW


@pytest.mark.parametrize(
    "priority,label,colors",
    [
        (Priority.VERY_LOW, "Very low", "bg-zinc-100 text-zinc-600 ring-zinc-500/20"),
        (Priority.LOW, "Low", "bg-zinc-100 text-zinc-600 ring-zinc-500/20"),
        (Priority.MEDIUM, "Medium", "bg-blue-50 text-blue-700 ring-blue-600/20"),
        (Priority.HIGH, "High", "bg-amber-50 text-amber-700 ring-amber-600/20"),
        (Priority.URGENT, "Urgent", "bg-orange-50 text-orange-700 ring-orange-600/20"),
        (Priority.CRITICAL, "Critical", "bg-red-50 text-red-700 ring-red-600/20"),
    ],
)
def test_offering_detail_priority_badge(ctx, priority, label, colors):
    offering = ServiceOffering.objects.create(
        service=ctx["cemetery"], name="Priority", default_priority=priority
    )
    body = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert f'{colors}">{label}</span>' in body


def test_offering_rejects_invalid_priority(ctx):
    response = _post(ctx, reverse("offerings:create"), _plan(ctx), default_priority="INVALID")
    assert response.status_code == 200
    assert not ServiceOffering.objects.filter(name="Realizar um funeral").exists()


def test_offering_priority_labels_are_translated(ctx):
    body = (
        ctx["client"].get(reverse("offerings:create"), HTTP_ACCEPT_LANGUAGE="pt").content.decode()
    )
    assert "Prioridade predefinida" in body
    assert "Muito baixa" in body


def test_invalid_plan_is_redisplayed_with_step_errors(ctx):
    response = _post(ctx, reverse("offerings:create"), [{"key": "x", "name": ""}])
    assert response.status_code == 200
    assert not ServiceOffering.objects.filter(name="Realizar um funeral").exists()
    assert "Give the step a name." in response.content.decode()


def test_publish_from_editor_and_published_is_read_only(ctx):
    response = _post(ctx, reverse("offerings:create"), _plan(ctx), action="publish")
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert response.url == reverse("offerings:detail", args=[offering.pk])
    assert offering.status == OfferingStatus.ACTIVE
    assert ctx["client"].get(reverse("offerings:edit", args=[offering.pk])).status_code == 404


def test_published_offering_edit_creates_draft_preserving_executions(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx), action="publish")
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    original_step = offering.steps.get(code="validate")
    execution = OfferingExecution.objects.create(
        offering=offering, current_step=original_step, status=ExecutionStatus.RUNNING
    )
    body = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert f'action="{reverse("offerings:new_version", args=[offering.pk])}"' in body
    assert ">Edit</button>" in body
    assert "Editing creates a new draft version" in body

    response = ctx["client"].post(reverse("offerings:new_version", args=[offering.pk]))
    draft = ServiceOffering.objects.get(name=offering.name, version=2)
    assert response.url == reverse("offerings:edit", args=[draft.pk])
    assert draft.status == OfferingStatus.DRAFT
    assert draft.steps.get(code="validate").name == original_step.name
    execution.refresh_from_db()
    offering.refresh_from_db()
    assert execution.offering == offering and execution.current_step == original_step
    assert offering.status == OfferingStatus.ACTIVE

    plan = _plan(ctx)
    plan[0]["name"] = "Validar documentos atualizados"
    response = _post(ctx, reverse("offerings:edit", args=[draft.pk]), plan, action="publish")
    assert response.url == reverse("offerings:detail", args=[draft.pk])
    execution.refresh_from_db()
    original_step.refresh_from_db()
    offering.refresh_from_db()
    draft.refresh_from_db()
    assert draft.status == OfferingStatus.ACTIVE
    assert draft.steps.get(code="validate").name == "Validar documentos atualizados"
    assert offering.status == OfferingStatus.DEPRECATED
    assert execution.offering == offering and execution.current_step == original_step
    assert original_step.name == "Validar documentação"


def test_publish_refuses_a_broken_plan(ctx):
    plan = [{"key": "a", "name": "A", "next": "end"}, {"key": "b", "name": "Orphan"}]
    response = _post(ctx, reverse("offerings:create"), plan, action="publish")
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert offering.status == OfferingStatus.DRAFT  # saved, not published
    assert response.url == reverse("offerings:edit", args=[offering.pk])


def test_new_version_copies_plan_and_publishing_deprecates_previous(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx), action="publish", default_priority="HIGH")
    v1 = ServiceOffering.objects.get(name="Realizar um funeral")
    response = ctx["client"].post(reverse("offerings:new_version", args=[v1.pk]))
    v2 = ServiceOffering.objects.get(name="Realizar um funeral", version=2)
    assert response.url == reverse("offerings:edit", args=[v2.pk])
    assert v2.status == OfferingStatus.DRAFT
    assert v2.default_priority == Priority.HIGH
    assert v2.steps.count() == v1.steps.count()
    assert v2.transitions.filter(outcome=TransitionOutcome.FAILURE).count() == 1

    ctx["client"].post(reverse("offerings:publish", args=[v2.pk]))
    v1.refresh_from_db()
    v2.refresh_from_db()
    assert (v1.status, v2.status) == (OfferingStatus.DEPRECATED, OfferingStatus.ACTIVE)


def test_duplicate_name_points_to_new_version(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx), action="publish")
    response = _post(ctx, reverse("offerings:create"), _plan(ctx))
    assert response.status_code == 200
    assert "new version" in response.content.decode()
    assert ServiceOffering.objects.filter(name="Realizar um funeral").count() == 1


def test_delete_draft(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx))
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    ctx["client"].post(reverse("offerings:delete", args=[offering.pk]))
    assert not ServiceOffering.objects.filter(pk=offering.pk).exists()


def test_preview_renders_the_steps_card(ctx):
    response = ctx["client"].post(
        reverse("offerings:preview"),
        {"service": ctx["cemetery"].pk, "name": "X", "definition": json.dumps(_plan(ctx))},
    )
    body = response.content.decode()
    assert "Validar documentação" in body
    assert "On error" in body and "Notificar requerente" in body
    assert "Limpeza Urbana · Limpeza de espaço público" in body
    assert "Falta documentação." in body


def test_cannot_build_for_services_outside_scope(ctx):
    response = _post(ctx, reverse("offerings:create"), _plan(ctx), service=ctx["outside"].pk)
    assert response.status_code == 200  # invalid choice
    assert not ServiceOffering.objects.filter(name="Realizar um funeral").exists()


def test_users_without_offering_manage_are_refused(
    client, make_user, make_person, make_role, make_membership, org_tree, make_service
):
    service = make_service(org_tree["parish_a"], "S")
    draft = ServiceOffering.objects.create(service=service, name="D")
    user = make_user()
    make_membership(
        make_person(user), org_tree["parish_a"], make_role(permissions=["offering.view"])
    )
    client.login(username=user.username, password="x")
    assert client.get(reverse("offerings:create")).status_code == 403
    assert client.get(reverse("offerings:edit", args=[draft.pk])).status_code == 404
    assert client.post(reverse("offerings:publish", args=[draft.pk])).status_code in (403, 404)
    body = client.get(reverse("offerings:index")).content.decode()
    assert reverse("offerings:create") not in body


def test_drafts_are_not_offered_on_new_requests(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx))
    fragment = (
        ctx["client"]
        .get(reverse("requests:offering_options"), {"service": ctx["cemetery"].pk})
        .content.decode()
    )
    assert "Realizar um funeral" not in fragment


def test_save_definition_refuses_published_offerings(ctx):
    from django.core.exceptions import ValidationError

    published = ServiceOffering.objects.create(
        service=ctx["cemetery"], name="P", status=OfferingStatus.ACTIVE
    )
    with pytest.raises(ValidationError):
        save_definition(published, [])


# ------------------------------------------------- location cascade options
def test_location_options_build_district_municipality_parish_chain(ctx, org_tree):
    from apps.offerings.forms import location_options
    from apps.organizations.models import OrganizationType

    org_tree["district"].organization_type = OrganizationType.DISTRICT
    org_tree["district"].save()
    municipal = ServiceOffering.objects.create(
        service=ServiceOffering.objects.get(pk=ctx["cleaning"].pk).service,
        name="Parish level",
        status=OfferingStatus.ACTIVE,
    )
    organizations, offerings, _chains = location_options(
        ServiceOffering.objects.filter(pk__in=[ctx["cleaning"].pk, municipal.pk]).select_related(
            "service__organization"
        )
    )
    by_id = {o["id"]: o for o in organizations}
    district, muni, parish = org_tree["district"], org_tree["municipality"], org_tree["parish_a"]
    assert by_id[district.pk]["type"] == "DISTRICT" and by_id[district.pk]["ancestors"] == []
    assert by_id[muni.pk]["ancestors"] == [district.pk]
    assert by_id[parish.pk]["ancestors"] == [district.pk, muni.pk]
    assert org_tree["parish_b"].pk not in by_id  # no offerings there → pruned
    rows = {row[0]: row for row in offerings}
    assert rows[ctx["cleaning"].pk][2] == [district.pk, muni.pk, parish.pk]
    assert rows[ctx["cleaning"].pk][1] == "Limpeza Urbana · Limpeza de espaço público"


def test_editor_receives_location_options(ctx):
    body = ctx["client"].get(reverse("offerings:create")).content.decode()
    options = json.loads(
        body.split('id="editor-options" type="application/json">')[1].split("</script>")[0]
    )
    assert {o["type"] for o in options["organizations"]} >= {"MUNICIPALITY", "PARISH"}
    assert any(row[0] == ctx["cleaning"].pk and len(row[2]) >= 2 for row in options["offerings"])
    assert 'x-model="loc(step).district"' in body


def test_editor_can_prefill_cascade_from_the_offering_service(ctx, org_tree):
    body = ctx["client"].get(reverse("offerings:create")).content.decode()
    options = json.loads(
        body.split('id="editor-options" type="application/json">')[1].split("</script>")[0]
    )
    chain = options["serviceChains"][str(ctx["cemetery"].pk)]
    assert chain == [org_tree["district"].pk, org_tree["municipality"].pk, org_tree["parish_a"].pk]
    assert str(ctx["outside"].pk) not in options["serviceChains"]  # not manageable
    assert "followService()" in body


# ------------------------------------------- how it starts: request / schedule
def _schedule(**fields):
    from datetime import date

    from apps.offerings.models import RecurrenceFrequency

    defaults = {
        "on_request": True,
        "on_schedule": True,
        "recurrence_frequency": RecurrenceFrequency.MONTHLY,
        "recurrence_interval": 1,
        "recurrence_month_day": 1,
        "recurrence_start": date(2026, 12, 1),
    }
    defaults.update(fields)
    return ServiceOffering(name="X", **defaults)


def test_recurrence_summary_and_next_runs():
    from datetime import date

    from django.utils import translation

    monthly = _schedule()
    with translation.override("en"):
        assert monthly.availability_summary().startswith("On request · Every month on day 1")
    assert monthly.next_occurrences(3, after=date(2026, 11, 12)) == [
        date(2026, 12, 1),
        date(2027, 1, 1),
        date(2027, 2, 1),
    ]
    with translation.override("pt"):
        assert "Todos os meses no dia 1" in monthly.recurrence_summary()

    weekly = _schedule(
        on_request=False,
        recurrence_frequency="WEEKLY",
        recurrence_interval=2,
        recurrence_weekdays=[0, 3],  # Monday, Thursday
        recurrence_month_day=None,
        recurrence_start=date(2026, 11, 2),  # a Monday
    )
    assert weekly.next_occurrences(4, after=date(2026, 11, 1)) == [
        date(2026, 11, 2),
        date(2026, 11, 5),
        date(2026, 11, 16),
        date(2026, 11, 19),
    ]
    with translation.override("en"):
        assert weekly.availability_summary().startswith("Every 2 weeks on Monday, Thursday")

    ends = _schedule(recurrence_end=date(2027, 1, 15))
    assert ends.next_occurrences(5, after=date(2026, 11, 1)) == [
        date(2026, 12, 1),
        date(2027, 1, 1),
    ]

    month_end = _schedule(recurrence_month_day=31, recurrence_start=date(2027, 1, 1))
    assert month_end.next_occurrences(2, after=date(2027, 1, 1)) == [
        date(2027, 1, 31),
        date(2027, 2, 28),
    ]


@pytest.mark.parametrize(
    "fields,start,end",
    [
        ({"recurrence_frequency": "DAILY", "recurrence_interval": 3}, "2027-01-01", "2027-03-01"),
        (
            {
                "recurrence_frequency": "WEEKLY",
                "recurrence_interval": 2,
                "recurrence_weekdays": [0, 3],
            },
            "2027-01-01",
            "2027-03-01",
        ),
        ({"recurrence_month_day": 31, "recurrence_interval": 2}, "2027-01-01", "2027-12-01"),
        (
            {"recurrence_frequency": "YEARLY", "recurrence_month": 2, "recurrence_month_day": 29},
            "2027-01-01",
            "2031-01-01",
        ),
    ],
)
def test_occurrences_between_agrees_with_existing_recurrence(fields, start, end):
    from datetime import date

    from apps.offerings.recurrence import occurrences_between

    offering = _schedule(**fields)
    start, end = date.fromisoformat(start), date.fromisoformat(end)
    expected = [day for day in offering.next_occurrences(500, after=start) if day < end]
    assert occurrences_between(offering, start, end) == expected


def _recurring_request(service, name, day, *, sla=None, status=None, **fields):
    """A recurring offering and the request of one of its dates (as created
    ahead by ``apps.offerings.scheduling``)."""
    from apps.offerings.models import ScheduledOccurrence
    from apps.requests.models import Request, RequestStatus

    offering = ServiceOffering.objects.create(
        name=name,
        service=service,
        status=OfferingStatus.ACTIVE,
        on_schedule=True,
        recurrence_start=day,
        recurrence_frequency="DAILY",
        sla_minutes=sla,
        **fields,
    )
    request = Request.objects.create(
        service=service, offering=offering, title=name, status=status or RequestStatus.SCHEDULED
    )
    ScheduledOccurrence.objects.create(
        offering=offering, scheduled_date=day, covered_through=day, request=request
    )
    return request


def _select_service(ctx, service):
    session = ctx["client"].session
    session["service_context"] = {"pk": service.pk, "role": ctx["role"].code}
    session.save()


def _grant_request_view(ctx, make_role, make_membership, org_tree):
    from apps.people.models import Person

    person = Person.objects.get(user_id=ctx["client"].session["_auth_user_id"])
    make_membership(person, org_tree["parish_a"], make_role(permissions=["request.view"]))


def test_calendar_shows_recurring_requests_not_schedule_dates(
    ctx, make_role, make_membership, org_tree
):
    """Only requests: a recurring offering's dates show once their request exists
    (created ahead, status SCHEDULED, or already running)."""
    from datetime import date

    from apps.common.templatetags.ui import pill_class
    from apps.requests.models import RequestStatus

    _grant_request_view(ctx, make_role, make_membership, org_tree)
    planned = _recurring_request(ctx["cemetery"], "Daily cleaning", date(2026, 12, 2), sla=90)
    _recurring_request(
        ctx["cemetery"], "Running", date(2026, 12, 1), status=RequestStatus.IN_PROGRESS
    )
    _recurring_request(ctx["cleaning"].service, "Other service", date(2026, 12, 2))
    _recurring_request(ctx["outside"], "Outside", date(2026, 12, 2))
    ServiceOffering.objects.create(  # a schedule without requests: not shown
        name="No request yet",
        service=ctx["cemetery"],
        status=OfferingStatus.ACTIVE,
        on_schedule=True,
        recurrence_start=date(2000, 1, 1),
        recurrence_frequency="DAILY",
    )
    url = reverse("offerings:calendar_events")
    params = {"start": "2026-12-01T00:00:00+00:00", "end": "2026-12-04T00:00:00+00:00"}
    assert ctx["client"].get(url, params).json() == []  # no service selected
    _select_service(ctx, ctx["cemetery"])
    events = ctx["client"].get(url, {**params, "service": ctx["outside"].pk}).json()
    assert [(e["title"], e["start"], e["end"]) for e in events] == [
        ("Running", "2026-12-01", "2026-12-02"),
        ("Daily cleaning", "2026-12-02", "2026-12-03"),
    ]
    assert events[1]["url"] == reverse("requests:detail", args=[planned.pk])
    assert events[1]["extendedProps"]["sla"] == "1h 30min"
    assert events[1]["extendedProps"]["kind"] == "recurring"
    assert events[1]["extendedProps"]["pill"] == pill_class("RECURRING")
    assert events[0]["extendedProps"]["sla"] == "—"
    assert ctx["client"].get(url, {**params, "scope": "mine"}).json() == []
    _select_service(ctx, ctx["outside"])
    assert ctx["client"].get(url, params).json() == []


def test_calendar_appointments_are_scoped_and_filtered(ctx, make_role, make_membership, org_tree):
    from datetime import date, datetime

    from apps.people.models import Person
    from apps.requests.models import Appointment, AppointmentParticipant, Request

    client = ctx["client"]
    person = Person.objects.get(user_id=client.session["_auth_user_id"])
    make_membership(person, org_tree["parish_a"], make_role(permissions=["request.view"]))
    subject = Request.objects.create(service=ctx["cemetery"], title="Visible request")
    other_service = Request.objects.create(service=ctx["cleaning"].service, title="Other service")
    outside = Request.objects.create(service=ctx["outside"], title="Private request")
    start = datetime(2026, 12, 1, 10, tzinfo=UTC)

    def appointment(subject, title, starts_at=start, ends_at=None, **kwargs):
        return Appointment.objects.create(
            subject=subject, title=title, starts_at=starts_at, ends_at=ends_at, **kwargs
        )

    mine = appointment(subject, "Mine")
    AppointmentParticipant.objects.create(appointment=mine, person=person)
    appointment(
        subject,
        "Team",
        starts_at=datetime(2026, 11, 30, 12, tzinfo=UTC),
        ends_at=datetime(2026, 12, 2, 12, tzinfo=UTC),
    )
    appointment(subject, "Created", created_by=person)
    appointment(subject, "At end", starts_at=datetime(2026, 12, 4, tzinfo=UTC))
    appointment(other_service, "Other service")
    appointment(outside, "Private")
    _recurring_request(ctx["cemetery"], "Recurring", date(2026, 12, 1))
    session = client.session
    session["service_context"] = {"pk": ctx["cemetery"].pk, "role": ctx["role"].code}
    session.save()
    url = reverse("offerings:calendar_events")
    params = {"start": "2026-12-01", "end": "2026-12-04"}
    team = client.get(url, params).json()
    assert {event["title"] for event in team} == {"Recurring", "Mine", "Team", "Created"}
    mine_event = next(event for event in team if event["title"] == "Mine")
    assert mine_event["url"] == reverse("requests:detail", args=[subject.pk])
    assert mine_event["extendedProps"]["kind"] == "appointment"
    # Colours are the app's status pills (ui.pill_class), not calendar-only CSS.
    from apps.common.templatetags.ui import pill_class

    assert mine_event["extendedProps"]["pill"] == pill_class("SCHEDULED")
    recurring = next(event for event in team if event["title"] == "Recurring")
    assert recurring["extendedProps"]["pill"] == pill_class("RECURRING")
    assert {event["title"] for event in client.get(url, {**params, "scope": "mine"}).json()} == {
        "Mine",
        "Created",
    }
    assert client.get(url, {**params, "scope": "invalid"}).status_code == 400
    page = client.get(reverse("offerings:calendar")).content.decode()
    assert 'id="calendar-scope"' in page and 'value="mine"' in page
    assert reverse("offerings:calendar") in client.get(reverse("offerings:tasks")).content.decode()


def test_calendar_shows_only_request_appointments_and_task_assignment(
    ctx, make_role, make_membership, org_tree
):
    from datetime import UTC, datetime

    from apps.changes.models import Change
    from apps.incidents.models import Incident
    from apps.offerings.models import OfferingStep, OfferingTask
    from apps.people.models import Person
    from apps.problems.models import Problem
    from apps.requests.models import Appointment, Request

    client = ctx["client"]
    person = Person.objects.get(user_id=client.session["_auth_user_id"])
    make_membership(
        person,
        org_tree["parish_a"],
        make_role(permissions=["request.view", "incident.view", "problem.view", "change.view"]),
    )
    service = ctx["cemetery"]
    subjects = (
        (Request.objects.create(service=service, title="Request"), "requests:detail"),
        (Incident.objects.create(service=service, title="Incident"), "incidents:detail"),
        (Problem.objects.create(service=service, title="Problem"), "problems:detail"),
        (Change.objects.create(service=service, title="Change"), "changes:detail"),
    )
    for subject, _route in subjects:
        Appointment.objects.create(
            subject=subject, title=subject.title, starts_at=datetime(2026, 12, 2, 10, tzinfo=UTC)
        )
    offering = ServiceOffering.objects.create(service=service, name="Assigned offering")
    step = OfferingStep.objects.create(offering=offering, code="work", name="Work", order=1)
    execution = OfferingExecution.objects.create(offering=offering, subject=subjects[0][0])
    task = OfferingTask.objects.create(
        execution=execution, step=step, title="Work", assigned_to=person
    )
    Appointment.objects.create(
        subject=subjects[0][0],
        task=task,
        title="Assigned",
        starts_at=datetime(2026, 12, 2, 11, tzinfo=UTC),
    )
    session = client.session
    session["service_context"] = {"pk": service.pk, "role": ctx["role"].code}
    session.save()
    url = reverse("offerings:calendar_events")
    params = {"start": "2026-12-01", "end": "2026-12-04"}
    events = client.get(url, params).json()
    # Only requests: incidents, problems and changes keep their dates on their own page.
    assert {event["title"] for event in events} == {"Request", "Assigned"}
    request_event = next(event for event in events if event["title"] == "Request")
    assert request_event["url"] == reverse("requests:detail", args=[subjects[0][0].pk])
    assert [event["title"] for event in client.get(url, {**params, "scope": "mine"}).json()] == [
        "Assigned"
    ]


def test_calendar_event_sla_duration_and_range_overlap(ctx, make_role, make_membership, org_tree):
    from datetime import date

    _grant_request_view(ctx, make_role, make_membership, org_tree)
    _recurring_request(ctx["cemetery"], "Four days", date(2026, 11, 29), sla=4 * 24 * 60)
    _recurring_request(ctx["cemetery"], "Just outside", date(2026, 11, 27), sla=4 * 24 * 60)
    _recurring_request(ctx["cemetery"], "Partial day", date(2026, 12, 3), sla=24 * 60 + 1)
    _recurring_request(ctx["cemetery"], "At exclusive end", date(2026, 12, 4), sla=4 * 24 * 60)
    _select_service(ctx, ctx["cemetery"])
    response = ctx["client"].get(
        reverse("offerings:calendar_events"), {"start": "2026-12-01", "end": "2026-12-04"}
    )
    assert response.status_code == 200
    assert [(e["title"], e["start"], e["end"]) for e in response.json()] == [
        ("Four days", "2026-11-29", "2026-12-03"),
        ("Partial day", "2026-12-03", "2026-12-05"),
    ]


def test_calendar_event_sla_clamps_to_representable_dates(
    ctx, make_role, make_membership, org_tree
):
    from datetime import date

    _grant_request_view(ctx, make_role, make_membership, org_tree)
    _recurring_request(ctx["cemetery"], "Long SLA", date(9998, 12, 1), sla=2_147_483_647)
    _select_service(ctx, ctx["cemetery"])
    response = ctx["client"].get(
        reverse("offerings:calendar_events"), {"start": "9998-12-01", "end": "9998-12-31"}
    )
    assert response.status_code == 200
    assert [(e["start"], e["end"]) for e in response.json()] == [("9998-12-01", "9999-12-31")]


@pytest.mark.parametrize(
    "start,end",
    [
        ("", "2027-01-01"),
        ("bad", "2027-01-01"),
        ("2026-02-30", "2027-01-01"),
        ("2027-01-01", "2027-01-01"),
        ("2026-01-01", "2026-04-01"),
    ],
)
def test_calendar_rejects_invalid_ranges(ctx, start, end):
    response = ctx["client"].get(reverse("offerings:calendar_events"), {"start": start, "end": end})
    assert response.status_code == 400
    assert response.json()["error"]


def test_calendar_page_requires_selected_service(ctx):
    client = ctx["client"]
    list_body = client.get(reverse("offerings:index")).content.decode()
    assert reverse("offerings:calendar") in list_body
    assert 'id="offering-calendar"' not in list_body
    body = client.get(reverse("offerings:calendar")).content.decode()
    assert reverse("offerings:index") in body
    assert "Select a service in the header" in body
    assert 'id="offering-calendar"' not in body
    session = client.session
    session["service_context"] = {"pk": ctx["cemetery"].pk, "role": ctx["role"].code}
    session.save()
    response = client.get(reverse("offerings:calendar"))
    assert response.status_code == 200
    assert response.context["calendar_service"] == ctx["cemetery"]
    body = response.content.decode()
    assert 'id="offering-calendar"' in body
    assert reverse("offerings:calendar_events") in body
    assert "Actual execution can be delayed" in body
    session["service_context"] = {"pk": ctx["outside"].pk, "role": ctx["role"].code}
    session.save()
    response = client.get(reverse("offerings:calendar"))
    assert response.context["calendar_service"] is None
    assert 'id="offering-calendar"' not in response.content.decode()


def test_calendar_requires_offering_view_permission(
    client, make_user, make_person, make_role, make_membership, org_tree
):
    user = make_user()
    make_membership(
        make_person(user), org_tree["parish_a"], make_role(permissions=["service.view"])
    )
    client.force_login(user)
    assert client.get(reverse("offerings:calendar")).status_code == 403
    assert client.get(reverse("offerings:calendar_events")).status_code == 403
    client.logout()
    assert client.get(reverse("offerings:calendar")).status_code == 302


def test_offering_detail_shows_availability_in_description_without_sla_link(ctx):
    _post(
        ctx,
        reverse("offerings:create"),
        [{"key": "work", "name": "Work", "sla": "2h"}],
        action="publish",
        description="A clear description.",
    )
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    body = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    header = body.split("A clear description.", 1)[1].split(
        "Editing creates a new draft version", 1
    )[0]
    assert "How it starts" in header and "On request" in header
    assert "Total SLA" not in header
    assert f"{reverse('metrics:slas')}?service={offering.service_id}" not in body
    assert "Total SLA" not in body
    assert "SLA 2h" not in body
    assert '>SLA</dt><dd class="font-medium text-zinc-800">2h</dd>' in body
    assert body.count("How it starts") == 1


def test_recurring_offering_detail_shows_next_runs_in_description(ctx):
    _post(
        ctx,
        reverse("offerings:create"),
        [{"key": "work", "name": "Work"}],
        on_schedule="on",
        recurrence_frequency="MONTHLY",
        recurrence_interval="1",
        recurrence_month_day="1",
        recurrence_start="2026-12-01",
        description="Recurring description.",
    )
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    body = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    header = body.split("Recurring description.", 1)[1].split("Default priority", 1)[0]
    assert "How it starts" in header
    assert "On request" in header
    assert "Next runs" in header


def test_offering_needs_at_least_one_way_to_start(ctx):
    response = _post(ctx, reverse("offerings:create"), _plan(ctx), on_request="")
    assert response.status_code == 200
    assert "Choose at least one" in response.content.decode()
    assert not ServiceOffering.objects.filter(name="Realizar um funeral").exists()


def test_recurring_offering_needs_a_complete_schedule(ctx):
    response = _post(
        ctx,
        reverse("offerings:create"),
        _plan(ctx),
        on_schedule="on",
        recurrence_frequency="WEEKLY",
    )
    assert response.status_code == 200
    body = response.content.decode()
    assert "Required for recurring offerings." in body  # start date
    assert "Pick at least one day of the week." in body


def test_create_recurring_and_on_request_offering(ctx):
    response = _post(
        ctx,
        reverse("offerings:create"),
        _plan(ctx),
        action="publish",
        on_schedule="on",
        recurrence_frequency="MONTHLY",
        recurrence_interval="1",
        recurrence_month_day="1",
        recurrence_start="2026-12-01",
        recurrence_weekdays=["0"],  # ignored for monthly
    )
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert response.status_code == 302
    assert offering.on_request and offering.on_schedule
    assert offering.recurrence_month_day == 1 and offering.recurrence_weekdays == []
    detail = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert "Every month on day 1" in detail
    assert "Next runs" in detail

    v2 = offering.new_version()
    assert (v2.on_request, v2.on_schedule, v2.recurrence_month_day) == (True, True, 1)


def test_request_only_fields_are_cleared(ctx):
    _post(
        ctx,
        reverse("offerings:create"),
        _plan(ctx),
        recurrence_frequency="DAILY",
        recurrence_start="2026-12-01",
    )
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert not offering.on_schedule
    assert offering.recurrence_frequency == "" and offering.recurrence_start is None


def test_db_refuses_offering_without_any_way_to_start(ctx):
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        ServiceOffering.objects.create(
            service=ctx["cemetery"], name="Nothing", on_request=False, on_schedule=False
        )


def test_preview_shows_how_it_starts(ctx):
    body = (
        ctx["client"]
        .post(
            reverse("offerings:preview"),
            {
                "service": ctx["cemetery"].pk,
                "name": "X",
                "definition": json.dumps(_plan(ctx)),
                "on_schedule": "on",
                "recurrence_frequency": "DAILY",
                "recurrence_interval": "3",
                "recurrence_start": "2026-12-01",
            },
        )
        .content.decode()
    )
    assert "Every 3 days" in body
    assert "On request" not in body
    assert "Validar documentação" in body


def test_schedule_only_offerings_are_not_offered_on_new_requests(ctx):
    from datetime import date

    ServiceOffering.objects.create(
        service=ctx["cemetery"],
        name="Só agendada",
        status=OfferingStatus.ACTIVE,
        on_request=False,
        on_schedule=True,
        recurrence_frequency="DAILY",
        recurrence_start=date(2026, 12, 1),
    )
    fragment = (
        ctx["client"]
        .get(reverse("requests:offering_options"), {"service": ctx["cemetery"].pk})
        .content.decode()
    )
    assert "Só agendada" not in fragment


def test_interval_reads_as_a_sentence_with_units(ctx):
    from django.utils import translation

    body = ctx["client"].get(reverse("offerings:create")).content.decode()
    units = json.loads(
        body.split('id="editor-units" type="application/json">')[1].split("</script>")[0]
    )
    assert units["MONTHLY"] == ["month", "months"]
    assert set(units) == {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
    schedule = json.loads(
        body.split('id="editor-schedule" type="application/json">')[1].split("</script>")[0]
    )
    assert schedule["interval"] == 1
    assert 'x-model.number="interval"' in body and 'x-text="unit()"' in body

    with translation.override("pt"):
        ctx["client"].cookies["django_language"] = "pt"
        pt = ctx["client"].get(reverse("offerings:create")).content.decode()
    pt_units = json.loads(
        pt.split('id="editor-units" type="application/json">')[1].split("</script>")[0]
    )
    assert pt_units["MONTHLY"] == ["mês", "meses"]


def test_preview_updates_the_summary_under_the_schedule(ctx):
    body = (
        ctx["client"]
        .post(
            reverse("offerings:preview"),
            {
                "service": ctx["cemetery"].pk,
                "name": "X",
                "definition": json.dumps(_plan(ctx)),
                "on_request": "on",
                "on_schedule": "on",
                "recurrence_frequency": "MONTHLY",
                "recurrence_interval": "3",
                "recurrence_month_day": "1",
                "recurrence_start": "2026-12-01",
            },
        )
        .content.decode()
    )
    assert '<p id="schedule-summary" hx-swap-oob="true"' in body
    assert "→ Every 3 months on day 1" in body


def test_type_can_be_left_to_be_defined(ctx):
    body = ctx["client"].get(reverse("offerings:create")).content.decode()
    assert '<option value="" selected>To be defined</option>' in body

    response = _post(ctx, reverse("offerings:create"), _plan(ctx), offering_type="")
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert response.status_code == 302
    assert offering.offering_type is None
    detail = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert "To be defined" in detail


def test_sla_accepts_typed_durations(ctx):
    plan = _plan(ctx)
    plan[0]["sla"] = "1d 4h"
    plan[2]["sla"] = "1d 16h 13m"
    _post(ctx, reverse("offerings:create"), plan)
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    slas = dict(offering.steps.values_list("code", "sla_minutes"))
    assert slas["validate"] == 1680 and slas["notify"] == 2413

    body = ctx["client"].get(reverse("offerings:edit", args=[offering.pk])).content.decode()
    definition = json.loads(
        body.split('id="editor-definition" type="application/json">')[1].split("</script>")[0]
    )
    assert definition[0]["sla"].replace("min", "m") == "1d 4h"
    assert definition[2]["sla"].replace("min", "m") == "1d 16h 13m"

    bad = _plan(ctx)
    bad[0]["sla"] = "amanhã"
    response = _post(ctx, reverse("offerings:create"), bad, name="Outra")
    assert response.status_code == 200
    assert "SLA must be a duration" in response.content.decode()


# ------------------------------------------ external steps and the total SLA
def test_external_step_takes_type_and_sla_but_retains_selected_role(ctx):
    plan = [
        {
            "key": "clean",
            "name": "Limpar",
            "step_type": "APPROVAL",
            "role": ctx["role"].pk,
            "sla": "1h",
            "service_offering": ctx["cleaning"].pk,
        }
    ]
    other = _parse(
        plan,
        roles=[ctx["role"]],
        offerings=[ctx["cleaning"]],
    )
    own = parse_definition(
        json.dumps(plan),
        roles=[ctx["role"]],
        offerings=[ctx["cleaning"]],
        own_service_id=ctx["cemetery"].pk,
    )
    step = own.steps[0]
    assert (step.step_type, step.role, step.sla_minutes) == (StepType.TASK, ctx["role"], 480)
    # Any chosen offering (any service) supplies the SLA; typed values are ignored.
    assert other.steps[0].sla_minutes == 480
    same_service = parse_definition(
        json.dumps(plan),
        roles=[ctx["role"]],
        offerings=[ctx["cleaning"]],
        own_service_id=ctx["cleaning"].service_id,
    )
    assert same_service.steps[0].sla_minutes == 480
    assert same_service.steps[0].role == ctx["role"]

    manual = _parse([{"key": "own", "name": "Own", "sla": "1h"}])  # "this offering"
    assert manual.steps[0].sla_minutes == 60


def test_roles_are_scoped_to_the_effective_service_in_editor_and_save(ctx, make_role):
    other_role = make_role()
    person = ctx["cemetery"].actors.first().person
    ServiceActor.objects.create(service=ctx["outside"], role=other_role, person=person)
    response = ctx["client"].get(reverse("offerings:create"))
    assert response.status_code == 200
    assert "rolesFor(step)" in response.content.decode()
    assert [ctx["role"].pk, ctx["role"].name] in response.context["editor_options"]["serviceRoles"][
        str(ctx["cemetery"].pk)
    ]
    assert str(ctx["outside"].pk) not in response.context["editor_options"]["serviceRoles"]

    plan = [{"key": "validate", "name": "Validar requerimento", "role": other_role.pk}]
    response = _post(ctx, reverse("offerings:create"), plan)
    assert response.status_code == 200
    assert "The role is not available for the responsible service." in response.content.decode()
    assert not ServiceOffering.objects.filter(name="Realizar um funeral").exists()

    plan[0]["role"] = ctx["role"].pk
    response = _post(ctx, reverse("offerings:create"), plan)
    assert response.status_code == 302
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert offering.steps.get(code="validate").responsible_role == ctx["role"]
    response = ctx["client"].get(reverse("offerings:edit", args=[offering.pk]))
    assert response.context["editor_definition"][0]["role"] == ctx["role"].pk


def test_delegated_role_must_belong_to_delegated_service(ctx, make_role):
    own_role = make_role()
    ServiceActor.objects.create(
        service=ctx["cemetery"], role=own_role, person=ctx["cemetery"].actors.first().person
    )
    plan = [
        {
            "key": "work",
            "name": "Work",
            "role": own_role.pk,
            "service_offering": ctx["cleaning"].pk,
        }
    ]
    response = _post(ctx, reverse("offerings:create"), plan)
    assert response.status_code == 200
    assert "The role is not available for the responsible service." in response.content.decode()
    plan[0]["role"] = ctx["role"].pk
    response = _post(ctx, reverse("offerings:create"), plan)
    assert response.status_code == 302
    assert (
        ServiceOffering.objects.get(name="Realizar um funeral")
        .steps.get(code="work")
        .responsible_role
        == ctx["role"]
    )


def test_inactive_service_actor_role_is_not_available(ctx, make_role):
    role = make_role()
    ServiceActor.objects.create(
        service=ctx["cemetery"],
        role=role,
        person=ctx["cemetery"].actors.first().person,
        active=False,
    )
    response = ctx["client"].get(reverse("offerings:create"))
    roles = response.context["editor_options"]["serviceRoles"][str(ctx["cemetery"].pk)]
    assert [role.pk, role.name] not in roles
    response = _post(
        ctx, reverse("offerings:create"), [{"key": "work", "name": "Work", "role": role.pk}]
    )
    assert response.status_code == 200
    assert "The role is not available for the responsible service." in response.content.decode()


def test_total_sla_follows_the_normal_path_only(ctx):
    plan = [
        {"key": "a", "name": "A", "sla": "2h", "on_error": "warn"},
        {"key": "b", "name": "B", "sla": "1d", "next": "end"},
        {
            "key": "warn",
            "name": "Avisar",
            "step_type": "NOTIFY",
            "message": "x",
            "sla": "3d",
            "next": "end",
        },
    ]
    _post(ctx, reverse("offerings:create"), plan, action="publish")
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert offering.sla_minutes == 26 * 60  # 2h + 1d; the 3d error branch is excluded
    detail = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert "Total SLA" not in detail
    assert "SLA 2h" not in detail
    assert "SLA 1d" not in detail
    assert "SLA 3d" not in detail
    assert '>SLA</dt><dd class="font-medium text-zinc-800">2h</dd>' in detail
    assert '>SLA</dt><dd class="font-medium text-zinc-800">1d</dd>' in detail
    assert '>SLA</dt><dd class="font-medium text-zinc-800">3d</dd>' in detail
    listing = ctx["client"].get(reverse("offerings:index")).content.decode()
    assert "1d 2h" in listing


def test_card_shows_the_responsible_offering_type_for_external_steps(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx))
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    detail = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    row = detail.split("Realizar inumação")[1].split("</li>")[0]
    assert "Limpeza" in row  # responsible offering's type instead of "Task"


def test_preview_total_sla_and_editor_rows_carry_service_sla_and_type(ctx):
    body = (
        ctx["client"]
        .post(
            reverse("offerings:preview"),
            {
                "service": ctx["cemetery"].pk,
                "name": "X",
                "on_request": "on",
                "definition": json.dumps(_plan(ctx)),
            },
        )
        .content.decode()
    )
    assert "Total SLA" in body and "8h" in body
    end_row = body.split('<p class="truncate text-sm font-medium text-zinc-800">End</p>')[1].split(
        "</li>"
    )[0]
    assert end_row.index("Total SLA: 8h") < end_row.index(">End</span>")

    editor = ctx["client"].get(reverse("offerings:create")).content.decode()
    options = json.loads(
        editor.split('id="editor-options" type="application/json">')[1].split("</script>")[0]
    )
    row = next(r for r in options["offerings"] if r[0] == ctx["cleaning"].pk)
    assert row[3] == ctx["cleaning"].service_id and row[4] == "8h" and row[5] == "Limpeza"
    assert row[6] == ctx["cleaning"].description


# ------------------------------------------------ one SLA record per offering
def _offering_sla(offering):
    from apps.metrics.models import SLA

    return SLA.objects.get(offering=offering)


def test_saving_a_plan_creates_the_offering_sla(ctx):
    from apps.metrics.models import ScopeType

    plan = [{"key": "a", "name": "A", "sla": "1d 2h"}]
    _post(ctx, reverse("offerings:create"), plan)
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    sla = _offering_sla(offering)
    assert (sla.target_minutes, sla.scope, sla.service_id) == (
        26 * 60,
        ScopeType.RESOLUTION,
        ctx["cemetery"].pk,
    )
    assert sla.name == "Realizar um funeral v1"
    assert not sla.active  # draft

    plan[0]["sla"] = "3h"
    _post(ctx, reverse("offerings:edit", args=[offering.pk]), plan)
    assert _offering_sla(offering).target_minutes == 180  # updated, not duplicated


def test_publish_activates_sla_and_new_version_gets_its_own(ctx):
    _post(ctx, reverse("offerings:create"), [{"key": "a", "name": "A", "sla": "2h"}], "publish")
    v1 = ServiceOffering.objects.get(name="Realizar um funeral")
    assert _offering_sla(v1).active

    v2 = v1.new_version()
    assert _offering_sla(v2).target_minutes == 120 and not _offering_sla(v2).active
    v2.publish()
    assert _offering_sla(v2).active
    assert not _offering_sla(v1).active  # deprecated version's SLA is switched off


def test_deleting_a_draft_removes_its_sla(ctx):
    from apps.metrics.models import SLA

    _post(ctx, reverse("offerings:create"), [{"key": "a", "name": "A", "sla": "2h"}])
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    ctx["client"].post(reverse("offerings:delete", args=[offering.pk]))
    assert not SLA.objects.filter(name="Realizar um funeral v1").exists()


def test_sla_list_shows_offering_slas_in_scope(ctx, make_role, make_person, make_membership):
    from apps.metrics.models import SLA

    _post(ctx, reverse("offerings:create"), [{"key": "a", "name": "A", "sla": "2h"}], "publish")
    SLA.objects.create(service=ctx["outside"], name="Hidden SLA", target_minutes=60)
    body = ctx["client"].get(reverse("metrics:slas")).content.decode()
    assert "Realizar um funeral v1" in body
    funeral = ServiceOffering.objects.get(name="Realizar um funeral")
    assert reverse("offerings:detail", args=[funeral.pk]) in body
    assert "2h" in body
    assert "Hidden SLA" not in body


def test_service_select_is_bound_to_editor_state(ctx):
    """The external-step rules (type/role/SLA) and the cascade pre-fill react to the
    Service select through Alpine state, not a one-off DOM read."""
    url = reverse("offerings:create") + f"?service={ctx['cemetery'].pk}"
    body = ctx["client"].get(url).content.decode()
    select = (
        body.split('name="service"')[0].rsplit("<select", 1)[1]
        + body.split('name="service"')[1].split(">")[0]
    )
    assert 'x-model="service"' in select
    schedule = json.loads(
        body.split('id="editor-schedule" type="application/json">')[1].split("</script>")[0]
    )
    assert schedule["service"] == str(ctx["cemetery"].pk)
    assert 'getElementById("id_service")' not in body


def test_step_type_is_inferred_not_typed():
    result = _parse(
        [
            {"key": "a", "name": "A", "step_type": "NOTIFY"},  # typed type is ignored
            {"key": "b", "name": "B", "message": "Olá"},
            {"key": "c", "name": "C", "on_error": "b"},
            {"key": "d", "name": "D", "on_error": "missing"},  # invalid branch dropped
        ]
    )
    assert [s.step_type for s in result.steps] == [
        StepType.TASK,
        StepType.NOTIFY,
        StepType.APPROVAL,
        StepType.TASK,
    ]


# ------------------------------------------------------- flowchart editor
def _editor_dialog(body):
    return json.loads(
        body.split('id="editor-dialog" type="application/json">')[1].split("</script>")[0]
    )


def test_new_offering_asks_form_or_flowchart(ctx):
    body = ctx["client"].get(reverse("offerings:index")).content.decode()
    assert 'data-choice-dialog="editor-dialog"' in body
    dialog = _editor_dialog(body)
    create = reverse("offerings:create")
    assert [(c["value"], c["href"]) for c in dialog["choices"]] == [
        ("form", create),
        ("flow", f"{create}?editor=flow"),
    ]
    assert all(c["icon"].startswith("<") for c in dialog["choices"])  # inline SVG paths
    assert 'id="app-dialog-choice"' in body  # the shared dialogs are on every page


def test_flow_editor_renders_canvas_instead_of_list_and_preview(ctx):
    body = ctx["client"].get(reverse("offerings:create") + "?editor=flow").content.decode()
    assert 'id="flow-canvas"' in body and "drawflow.min.js" in body
    assert 'id="offering-preview"' not in body
    assert 'name="editor" id="id_editor" value="flow"' in body
    assert reverse("offerings:create") + '"' in body  # «Switch to form»

    body = ctx["client"].get(reverse("offerings:create")).content.decode()
    assert 'id="flow-canvas"' not in body and 'id="offering-preview"' in body
    assert "?editor=flow" in body  # «Switch to flowchart»


def test_flow_editor_saves_positions_and_returns_to_flowchart(ctx):
    plan = _plan(ctx)
    plan[0]["position"] = {"x": 320.4, "y": 80}
    plan[1]["position"] = {"x": "bad", "y": 1}
    layout = json.dumps({"start": {"x": 10, "y": 20}, "end": {"x": 900, "y": 20}, "x": 1})
    response = _post(ctx, reverse("offerings:create"), plan, editor="flow", flow_layout=layout)
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    assert response.url == reverse("offerings:edit", args=[offering.pk]) + "?editor=flow"
    positions = {s.code: s.position for s in offering.steps.all()}
    assert positions == {
        "start": {"x": 10.0, "y": 20.0},
        "validate": {"x": 320.4, "y": 80.0},
        "burial": {},  # invalid → laid out automatically by the editor
        "notify": {},
        "end": {"x": 900.0, "y": 20.0},
    }

    body = ctx["client"].get(response.url).content.decode()
    definition = json.loads(
        body.split('id="editor-definition" type="application/json">')[1].split("</script>")[0]
    )
    assert definition[0]["position"] == {"x": 320.4, "y": 80.0}
    layout = json.loads(
        body.split('id="editor-layout" type="application/json">')[1].split("</script>")[0]
    )
    assert layout == {"start": {"x": 10.0, "y": 20.0}, "end": {"x": 900.0, "y": 20.0}}


def test_form_editor_keeps_the_flowchart_layout(ctx):
    plan = _plan(ctx)
    plan[0]["position"] = {"x": 300, "y": 60}
    layout = json.dumps({"start": {"x": 5, "y": 5}})
    _post(ctx, reverse("offerings:create"), plan, editor="flow", flow_layout=layout)
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    # The form editor posts the positions it was given back, and no layout field.
    plan[0]["name"] = "Validar"
    _post(ctx, reverse("offerings:edit", args=[offering.pk]), plan)
    positions = {s.code: s.position for s in offering.steps.all()}
    assert positions["start"] == {"x": 5.0, "y": 5.0}
    assert positions["validate"] == {"x": 300.0, "y": 60.0}


def test_new_version_copies_positions_and_opens_the_chosen_editor(ctx):
    plan = _plan(ctx)
    plan[0]["position"] = {"x": 300, "y": 60}
    _post(ctx, reverse("offerings:create"), plan, action="publish")
    v1 = ServiceOffering.objects.get(name="Realizar um funeral")
    body = ctx["client"].get(reverse("offerings:detail", args=[v1.pk])).content.decode()
    assert 'data-choice-dialog="editor-dialog" data-choice-input="editor"' in body

    response = ctx["client"].post(
        reverse("offerings:new_version", args=[v1.pk]), {"editor": "flow"}
    )
    v2 = ServiceOffering.objects.get(name="Realizar um funeral", version=2)
    assert response.url == reverse("offerings:edit", args=[v2.pk]) + "?editor=flow"
    assert v2.steps.get(code="validate").position == {"x": 300.0, "y": 60.0}


def test_draft_detail_confirms_delete_in_a_dialog(ctx):
    _post(ctx, reverse("offerings:create"), _plan(ctx))
    offering = ServiceOffering.objects.get(name="Realizar um funeral")
    body = ctx["client"].get(reverse("offerings:detail", args=[offering.pk])).content.decode()
    assert 'data-confirm-variant="danger"' in body
    assert "return confirm(" not in body
    assert f'href="{reverse("offerings:edit", args=[offering.pk])}" data-choice-dialog' in body


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"x": 1, "y": 2.25}, {"x": 1.0, "y": 2.2}),
        ({"x": "3", "y": "4"}, {"x": 3.0, "y": 4.0}),
        ({"x": 1}, {}),
        ({"x": "nan", "y": 1}, {}),
        ({"x": 1e9, "y": 1}, {}),
        ([1, 2], {}),
        (None, {}),
    ],
)
def test_parse_position(raw, expected):
    from apps.offerings.builder import parse_position

    assert parse_position(raw) == expected
