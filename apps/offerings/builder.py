"""Service offering builder: the editable work plan (steps + branches).

The editor posts the plan as JSON (``definition``): an ordered list of the
offering's working steps. ``Início`` (START) and ``Fim`` (END) are implicit and
added on save. Each step names its normal ``next`` step (default: the following
one in the list, or the end) and, optionally, an ``on_error`` step — the
FAILURE branch, e.g. a notification to the requester.

Steps marked as error steps sit in their own section, outside the main flow:
the default «next» skips them, so they are reached through a branch (an «On
error» may still lead back to a main step: rework loops are allowed). A step with a ``function``
is a FUNCTION step: the execution engine runs it by itself (see
``apps.offerings.functions``).

The same JSON is produced by two editors: the step list (form) and the
flowchart. The flowchart also sends each step's ``position`` on the canvas and,
separately, a layout with the positions of Início and Fim (``parse_layout``).
"""

import json
from dataclasses import dataclass, field

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.text import slugify
from django.utils.translation import gettext as _

from apps.common.durations import duration_input, parse_duration
from apps.offerings.models import (
    OfferingStep,
    OfferingTransition,
    StepType,
    TransitionOutcome,
)

END = "end"
START = "start"


@dataclass
class StepSpec:
    """One working step of a plan, as validated from the editor."""

    key: str
    name: str
    step_type: str = StepType.TASK
    role: object = None  # access.Role | None
    sla_minutes: int | None = None
    inputs: list = field(default_factory=list)
    service_offering: object = None  # ServiceOffering | None
    message: str = ""
    function: str = ""  # apps.offerings.functions code → StepType.FUNCTION
    config: dict = field(default_factory=dict)  # the function's form answers
    error_step: bool = False  # in the «error steps» section, outside the main flow
    next: str = ""  # step key, END, or "" = the following step
    on_error: str = ""  # step key, END, or "" = no error branch
    position: dict = field(default_factory=dict)  # flowchart {"x", "y"}; {} = not placed


@dataclass
class ParseResult:
    steps: list
    errors: list  # plan-wide messages
    step_errors: dict  # index -> [messages]

    @property
    def ok(self):
        return not self.errors and not self.step_errors


def _unique_key(raw, index, taken):
    key = slugify(str(raw or ""))[:48] or f"step-{index + 1}"
    if key in (START, END):
        key = f"{key}-step"
    base, n = key, 2
    while key in taken:
        key = f"{base}-{n}"
        n += 1
    taken.add(key)
    return key


def parse_position(raw):
    """``{"x": float, "y": float}`` from the flowchart, or ``{}`` when missing or
    invalid (the editor then lays the step out automatically)."""
    if not isinstance(raw, dict):
        return {}
    try:
        x, y = float(raw["x"]), float(raw["y"])
    except (KeyError, TypeError, ValueError):
        return {}
    if not (abs(x) < 1e6 and abs(y) < 1e6):  # also rejects NaN
        return {}
    return {"x": round(x, 1), "y": round(y, 1)}


def parse_layout(raw):
    """Positions of the implicit Início/Fim nodes: ``{"start": {...}, "end": {...}}``."""
    try:
        data = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    layout = {}
    for node in (START, END):
        position = parse_position(data.get(node))
        if position:
            layout[node] = position
    return layout


def infer_step_type(*, external, message, on_error, function=""):
    """The step type is not typed in the editor; it follows from the step:
    a function → automatic function; handed to another service → task (shown
    with that offering's type); a message for the requester → notification; an
    error branch → approval (a check that can fail); otherwise a task."""
    if function:
        return StepType.FUNCTION
    if external:
        return StepType.TASK
    if message:
        return StepType.NOTIFY
    if on_error:
        return StepType.APPROVAL
    return StepType.TASK


#: Limits on what the editor may send (the builder and its live preview accept
#: plans from users with ``offering.manage``; these keep a request bounded).
MAX_STEPS = 200
MAX_INPUTS_PER_STEP = 50
MAX_DEFINITION_BYTES = 1024 * 1024


@dataclass
class _ParseContext:
    """What a plan's steps may refer to (built once per ``parse_definition``)."""

    role_map: dict
    offering_map: dict
    own_service_id: int | None
    service_roles: dict | None


def _pick_offering(item, ctx, problems):
    """The step's responsible offering (another service's), or ``None``."""
    if item.get("service_offering") in (None, ""):
        return None
    try:
        offering = ctx.offering_map.get(int(item["service_offering"]))
    except (TypeError, ValueError):
        offering = None
    if offering is None:
        problems.append(_("The responsible service offering is not available."))
    return offering


def _pick_role(item, ctx, service_offering, problems):
    """The step's responsible role, if available for the responsible service."""
    if item.get("role") in (None, ""):
        return None
    try:
        role = ctx.role_map.get(int(item["role"]))
    except (TypeError, ValueError):
        role = None
    service_id = service_offering.service_id if service_offering else ctx.own_service_id
    if role is None or (
        ctx.service_roles is not None
        and role.pk not in {r.pk for r in ctx.service_roles.get(service_id, [])}
    ):
        problems.append(_("The role is not available for the responsible service."))
        return None
    return role


def _parse_sla(item, service_offering, problems):
    """The step's SLA in minutes: a handed-off step takes its offering's total."""
    if service_offering is not None:
        return service_offering.sla_minutes
    try:
        return parse_duration(item.get("sla"))
    except (TypeError, ValueError):
        problems.append(_("SLA must be a duration such as 1d 4h 30m."))
        return None


def _parse_inputs(item, problems):
    """The step's required inputs (a list, or a comma-separated text)."""
    inputs = item.get("inputs") or []
    if isinstance(inputs, str):
        inputs = inputs.split(",")
    inputs = [str(i).strip() for i in inputs if str(i).strip()]
    if len(inputs) > MAX_INPUTS_PER_STEP:
        problems.append(_("A step can have at most %(n)d inputs.") % {"n": MAX_INPUTS_PER_STEP})
        inputs = inputs[:MAX_INPUTS_PER_STEP]
    return inputs


def _parse_function(item, external, problems):
    """``(function code, its settings)``; empty when none or not allowed."""
    function = str(item.get("function") or "").strip()
    if not function:
        return "", {}
    from apps.offerings.functions import get_function

    fn = get_function(function)
    if fn is None:
        problems.append(_("Unknown function."))
        return "", {}
    if external and not fn.delegable:
        problems.append(_("A step handed to another offering cannot run a function."))
        return "", {}
    config, config_problems = fn.clean_config(item.get("config"))
    problems.extend(config_problems)
    return function, config


def _parse_step(item, index, ctx, taken):
    """One step of the editor's JSON: ``(StepSpec, raw key, problems)``.
    Invalid values are dropped from the spec and reported as problems."""
    if not isinstance(item, dict):
        item = {}
    problems = []
    key = _unique_key(item.get("key"), index, taken)
    name = str(item.get("name") or "").strip()[:255]
    if not name:
        problems.append(_("Give the step a name."))
    service_offering = _pick_offering(item, ctx, problems)
    external = service_offering is not None
    role = _pick_role(item, ctx, service_offering, problems)
    sla = _parse_sla(item, service_offering, problems)
    inputs = _parse_inputs(item, problems)
    function, config = _parse_function(item, external, problems)
    # A function step does the work itself: it sends no message.
    message = "" if external or function else str(item.get("message") or "").strip()
    step_type = infer_step_type(
        external=external,
        message=message,
        on_error=str(item.get("on_error") or ""),
        function=function,
    )
    spec = StepSpec(
        key=key,
        name=name,
        step_type=step_type,
        role=role,
        sla_minutes=sla,
        inputs=inputs,
        service_offering=service_offering,
        message=message,
        function=function,
        config=config,
        error_step=bool(item.get("error")),
        next=str(item.get("next") or ""),
        on_error=str(item.get("on_error") or ""),
        position=parse_position(item.get("position")),
    )
    return spec, str(item.get("key") or ""), problems


def _resolve_references(specs, raw_keys, step_errors):
    """Turn the editor's ``next`` / ``on_error`` keys into the normalized keys,
    drop references to missing steps or to the step itself, and fill the
    default ``next`` (the following main step, or the end)."""
    keys = {s.key for s in specs}
    for index, spec in enumerate(specs):
        for attr in ("next", "on_error"):
            ref = getattr(spec, attr)
            if not ref:
                continue
            target = END if ref == END else raw_keys.get(ref, ref)
            if target != END and target not in keys:
                step_errors.setdefault(index, []).append(_("Points to a step that does not exist."))
                target = ""
            elif target == spec.key:
                step_errors.setdefault(index, []).append(_("A step cannot point to itself."))
                target = ""
            setattr(spec, attr, target)
        if not spec.next:
            spec.next = default_next(specs, index)
        if spec.step_type == StepType.APPROVAL and not spec.on_error:
            spec.step_type = StepType.TASK  # its error branch was invalid and dropped


def parse_definition(raw, *, roles, offerings, own_service_id=None, service_roles=None):
    """Validate the editor's JSON.

    ``roles`` / ``offerings`` are the querysets the user may pick from (the
    responsible offering must be an ACTIVE offering the user can see). Returns
    a ``ParseResult``: plan-wide problems in ``errors`` (unreadable JSON, too
    large), per-step ones in ``step_errors``. Invalid values are dropped from
    the specs so a preview can still render while errors are reported per step.

    A delegated step uses the responsible offering's SLA and service roles.
    """
    unreadable = ParseResult([], [_("The work plan could not be read.")], {})
    if raw and len(raw) > MAX_DEFINITION_BYTES:
        return ParseResult([], [_("The work plan is too large.")], {})
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return unreadable
    if not isinstance(data, list):
        return unreadable
    if len(data) > MAX_STEPS:
        return ParseResult(
            [], [_("A work plan can have at most %(n)d steps.") % {"n": MAX_STEPS}], {}
        )
    ctx = _ParseContext(
        role_map={r.pk: r for r in roles},
        offering_map={o.pk: o for o in offerings},
        own_service_id=own_service_id,
        service_roles=service_roles,
    )
    taken, specs, raw_keys, step_errors = set(), [], {}, {}
    for index, item in enumerate(data):
        spec, raw_key, problems = _parse_step(item, index, ctx, taken)
        raw_keys[raw_key] = spec.key
        specs.append(spec)
        if problems:
            step_errors[index] = problems
    _resolve_references(specs, raw_keys, step_errors)
    return ParseResult(specs, [], step_errors)


def default_next(specs, index):
    """The following main step (error steps are skipped), or the End for error
    steps and the last main step."""
    if specs[index].error_step:
        return END
    following = [s for s in specs[index + 1 :] if not s.error_step]
    return following[0].key if following else END


def main_then_error(specs):
    """The plan's steps, main flow first and error steps after (each group keeps
    its order)."""
    return [s for s in specs if not s.error_step] + [s for s in specs if s.error_step]


def validate_graph(specs):
    """Plan-wide rules checked on publish. Returns a list of messages."""
    if not specs:
        return [_("Add at least one step.")]
    main = [s for s in specs if not s.error_step]
    if not main:
        return [_("Add at least one step to the main flow; error steps only handle failures.")]
    by_key = {s.key: s for s in specs}
    edges = {START: [main[0].key]}
    for s in specs:
        edges[s.key] = [t for t in (s.next, s.on_error) if t]

    reachable, stack = set(), [START]
    while stack:
        node = stack.pop()
        if node in reachable:
            continue
        reachable.add(node)
        stack.extend(edges.get(node, []))

    reverse = {}
    for src, targets in edges.items():
        for t in targets:
            reverse.setdefault(t, []).append(src)
    finishes, stack = set(), [END]
    while stack:
        node = stack.pop()
        if node in finishes:
            continue
        finishes.add(node)
        stack.extend(reverse.get(node, []))

    errors = []
    unreachable = [by_key[k].name for k in by_key if k not in reachable]
    if unreachable:
        errors.append(
            _("These steps can never be reached: %(steps)s.") % {"steps": ", ".join(unreachable)}
        )
    stuck = [by_key[k].name for k in by_key if k in reachable and k not in finishes]
    if stuck:
        errors.append(
            _("These steps never lead to the end: %(steps)s.") % {"steps": ", ".join(stuck)}
        )
    return errors


@transaction.atomic
def save_definition(offering, specs, layout=None):
    """Replace a draft's steps and transitions with ``specs``. ``layout`` holds
    the flowchart positions of Início/Fim (see ``parse_layout``)."""
    layout = layout or {}
    if not offering.is_editable:
        raise ValidationError(_("Only draft offerings can be edited."))
    if offering.executions.exists():
        raise ValidationError(_("This offering already has executions."))
    offering.transitions.all().delete()
    offering.steps.all().delete()

    start = OfferingStep.objects.create(
        offering=offering,
        code=START,
        name=_("Start"),
        step_type=StepType.START,
        order=10,
        position=layout.get(START, {}),
    )
    specs = main_then_error(specs)
    created = {}
    for index, spec in enumerate(specs):
        created[spec.key] = OfferingStep.objects.create(
            offering=offering,
            code=spec.key,
            name=spec.name or _("Step %(n)s") % {"n": index + 1},
            step_type=spec.step_type,
            order=20 + index * 10,
            responsible_role=spec.role,
            sla_minutes=spec.sla_minutes,
            required_inputs=spec.inputs,
            service_offering=spec.service_offering,
            message=spec.message,
            function=spec.function,
            function_config=spec.config if spec.function else {},
            is_error_step=spec.error_step,
            position=spec.position,
        )
    end = OfferingStep.objects.create(
        offering=offering,
        code=END,
        name=_("End"),
        step_type=StepType.END,
        order=20 + len(specs) * 10,
        position=layout.get(END, {}),
    )
    created[END] = end

    def link(src, dst, outcome):
        OfferingTransition.objects.create(
            offering=offering,
            from_step=src,
            to_step=dst,
            outcome=outcome,
            order=10 if outcome == TransitionOutcome.SUCCESS else 20,
        )

    first_main = next((s for s in specs if not s.error_step), None)
    link(start, created[first_main.key] if first_main else end, TransitionOutcome.SUCCESS)
    for spec in specs:
        src = created[spec.key]
        if spec.next in created:
            link(src, created[spec.next], TransitionOutcome.SUCCESS)
        if spec.on_error in created:
            link(src, created[spec.on_error], TransitionOutcome.FAILURE)
    offering.sla_minutes = specs_sla(specs)
    offering.save(update_fields=["sla_minutes", "updated_at"])
    sync_offering_sla(offering)
    return offering


def specs_sla(specs):
    """Total SLA of an (unsaved) plan: step SLAs along the normal path."""
    by_key = {s.key: s for s in specs}
    first_main = next((s for s in specs if not s.error_step), None)
    current = first_main.key if first_main else END
    total, seen = 0, set()
    while current in by_key and current not in seen:
        seen.add(current)
        spec = by_key[current]
        total += spec.sla_minutes or 0
        current = spec.next
    return total


def offering_sla(offering):
    """Total SLA of a saved offering: step SLAs from Início to Fim following the
    normal (SUCCESS) transitions; error branches are not counted."""
    steps = list(steps_queryset(offering))
    if not steps:
        return None
    current = next((s for s in steps if s.step_type == StepType.START), steps[0])
    total, seen = 0, set()
    while current is not None and current.pk not in seen and current.step_type != StepType.END:
        seen.add(current.pk)
        total += current.sla_minutes or 0
        current = current.next_step
    return total


def refresh_offering_sla(offering):
    offering.sla_minutes = offering_sla(offering)
    offering.save(update_fields=["sla_minutes", "updated_at"])
    sync_offering_sla(offering)
    return offering.sla_minutes


def sync_offering_sla(offering):
    """Create/update the offering's resolution SLA (``metrics.SLA``) from its
    total SLA. Active only while the offering version is ACTIVE; removed when
    the offering has no total."""
    from apps.metrics.models import SLA, ScopeType
    from apps.offerings.models import OfferingStatus

    if offering.sla_minutes is None:
        SLA.objects.filter(offering=offering).delete()
        return None
    sla, _created = SLA.objects.update_or_create(
        offering=offering,
        scope=ScopeType.RESOLUTION,
        defaults={
            "service_id": offering.service_id,
            "name": f"{offering.name} v{offering.version}"[:128],
            "target_minutes": offering.sla_minutes,
            "active": offering.status == OfferingStatus.ACTIVE,
        },
    )
    return sla


def steps_queryset(offering):
    """Ordered steps with everything the steps card reads, prefetched."""
    return (
        offering.steps.select_related(
            "responsible_role", "offering__service", "service_offering__service"
        )
        .prefetch_related("outgoing__to_step")
        .order_by("order")
    )


def definition_from_offering(offering):
    """The editor JSON for an existing offering (working steps only)."""
    steps = [
        s for s in steps_queryset(offering) if s.step_type not in (StepType.START, StepType.END)
    ]
    main_keys = [s.code for s in steps if not s.is_error_step]
    out = []
    for step in steps:
        nxt, err = step.next_step, step.failure_step
        if step.is_error_step:
            following = END
        else:
            position = main_keys.index(step.code)
            following = main_keys[position + 1] if position + 1 < len(main_keys) else END
        nxt_key = (
            END if nxt is not None and nxt.step_type == StepType.END else (nxt.code if nxt else "")
        )
        err_key = ""
        if err is not None:
            err_key = END if err.step_type == StepType.END else err.code
        out.append(
            {
                "key": step.code,
                "name": step.name,
                "step_type": step.step_type,
                "role": step.responsible_role_id,
                "sla": duration_input(step.sla_minutes),
                "inputs": ", ".join(step.required_inputs or []),
                "service_offering": step.service_offering_id,
                "message": step.message,
                "function": step.function,
                "config": step.function_config or {},
                "error": step.is_error_step,
                # Default ("") when it simply follows the list order.
                "next": "" if nxt_key == following else nxt_key,
                "on_error": err_key,
                "position": step.position or {},
            }
        )
    return out


def layout_from_offering(offering):
    """Flowchart positions of a saved offering's Início/Fim (see ``parse_layout``)."""
    return {
        step.code: step.position
        for step in offering.steps.filter(step_type__in=(StepType.START, StepType.END))
        if step.position
    }


def validate_offering_graph(offering):
    """Raise ``ValidationError`` if a saved offering's plan cannot be published."""
    steps = [
        s for s in steps_queryset(offering) if s.step_type not in (StepType.START, StepType.END)
    ]
    specs = []
    for step in steps:
        nxt, err = step.next_step, step.failure_step

        def key(target):
            if target is None:
                return ""
            return END if target.step_type == StepType.END else target.code

        specs.append(
            StepSpec(
                key=step.code,
                name=step.name,
                next=key(nxt),
                on_error=key(err),
                error_step=step.is_error_step,
            )
        )
    errors = validate_graph(specs)
    # «Criar agendamento» always hands over to an «Executar agendamento» right after it
    # (who carries the appointment out), and that one comes only after it.
    for step in steps:
        following = step.next_step
        if step.function == "create_appointment" and (
            following is None or following.function != "execute_appointment"
        ):
            errors.append(
                _(
                    "«%(step)s» creates an appointment: the step right after it must be "
                    "«Execute appointment»."
                )
                % {"step": step.name}
            )
    for step in steps:
        if step.function == "execute_appointment" and not any(
            other.function == "create_appointment" and other.next_step == step for other in steps
        ):
            errors.append(
                _(
                    "«%(step)s» executes an appointment: the step right before it must be «Create appointment»."
                )
                % {"step": step.name}
            )
    if errors:
        raise ValidationError(errors)


# --------------------------------------------------------------------- preview
@dataclass
class PreviewStep:
    """Duck-types the attributes ``offerings/_steps.html`` reads from a step."""

    code: str
    name: str
    step_type: str
    order: int
    responsible_role: object = None
    sla_minutes: int | None = None
    effective_offering: object = None
    is_delegated: bool = False
    is_external: bool = False
    message: str = ""
    function: str = ""
    function_config: dict = field(default_factory=dict)
    is_error_step: bool = False
    next_step: object = None
    failure_step: object = None
    jump_to: object = None

    def get_step_type_display(self):
        return StepType(self.step_type).label


def preview_steps(specs, own_offering):
    """Unsaved step objects (incl. Início/Fim) for the live preview card."""
    specs = main_then_error(specs)
    start = PreviewStep(START, _("Start"), StepType.START, 10)
    end = PreviewStep(END, _("End"), StepType.END, 20 + len(specs) * 10)
    by_key = {END: end}
    items = []
    for index, spec in enumerate(specs):
        responsible = spec.service_offering or own_offering
        item = PreviewStep(
            code=spec.key,
            name=spec.name or "—",
            step_type=spec.step_type,
            order=20 + index * 10,
            responsible_role=spec.role,
            sla_minutes=spec.sla_minutes,
            effective_offering=responsible,
            is_delegated=spec.service_offering is not None,
            is_external=spec.service_offering is not None,
            message=spec.message,
            function=spec.function,
            function_config=spec.config,
            is_error_step=spec.error_step,
        )
        by_key[spec.key] = item
        items.append(item)
    main = [i for i in items if not i.is_error_step]
    start.next_step = main[0] if main else end
    for spec, item in zip(specs, items, strict=False):
        item.next_step = by_key.get(spec.next)
        item.failure_step = by_key.get(spec.on_error)
    return annotate_flow([start, *items, end])


def annotate_flow(steps):
    """Set ``jump_to`` on steps whose normal next step is not the one listed
    right after them, so the card can show non-linear flow. Error steps are
    shown after the main flow and its End, in their own section."""
    steps = list(steps)
    end = next((s for s in steps if s.step_type == StepType.END), None)
    for index, step in enumerate(steps):
        following = steps[index + 1] if index + 1 < len(steps) else None
        if getattr(step, "is_error_step", False) or (
            following is not None and getattr(following, "is_error_step", False)
        ):
            following = end
        nxt = step.next_step
        step.jump_to = (
            nxt if nxt is not None and (following is None or nxt.code != following.code) else None
        )
    return sorted(steps, key=lambda s: bool(getattr(s, "is_error_step", False)))
