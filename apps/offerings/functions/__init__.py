"""Step functions: work an offering step does by itself (StepType.FUNCTION).

A function receives the running task and returns a :class:`FunctionResult`.
Success follows the step's normal transition; failure follows its error branch,
or, when there is none, blocks the task until a manager restarts the step.

Add one by subclassing :class:`StepFunction` and decorating it with
``@register_function``; it then appears in the offering builder. A function
with :attr:`StepFunction.params` gets a form in the builder; the step keeps the
values (``OfferingStep.function_config``) and :meth:`StepFunction.config`
reads them while it runs.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field

from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

#: Kinds of question in a function's form.
CHOICE, TEXT, TEXTAREA = "choice", "text", "textarea"
#: A yes/no option, and a list of questions edited like the request form.
BOOLEAN, FORM = "boolean", "form"


def _no_choices() -> list[tuple[str, str]]:
    return []


@dataclass(frozen=True)
class FunctionParam:
    """One question of a function's form in the builder: a choice, or a text.

    Attributes:
        name: Key in ``OfferingStep.function_config``.
        label: Question shown in the builder.
        choices: Returns the ``(value, label)`` options (called when shown, so
            it lists what exists now). Only for ``kind="choice"``.
        help_text: Explanation under the question.
        required: Whether the step can be saved without an answer.
        links: For a chosen value, the pages to see it, ``[(label, url)]`` (shown
            in the step's details, e.g. the document's template).
        kind: ``"choice"`` (a select), ``"text"`` (one line) or ``"textarea"``.
        max_length: Longest text accepted (text kinds).
    """

    name: str
    label: str | Promise
    choices: Callable[[], list[tuple[str, str]]] = _no_choices
    help_text: str | Promise = ""
    required: bool = True
    links: Callable[[str], list[tuple[str, str]]] | None = None
    kind: str = CHOICE
    max_length: int = 2000

    @property
    def is_text(self) -> bool:
        return self.kind in (TEXT, TEXTAREA)

    def as_json(self) -> dict:
        """The question for the builder's form."""
        return {
            "name": self.name,
            "label": str(self.label),
            "help": str(self.help_text),
            "required": self.required,
            "kind": self.kind,
            "maxLength": self.max_length,
            "choices": []
            if self.is_text or self.kind in (BOOLEAN, FORM)
            else [[str(v), str(lbl)] for v, lbl in self.choices()],
        }


@dataclass
class FunctionResult:
    """Outcome of a step function.

    Attributes:
        ok: Whether the function succeeded (follow the normal transition).
        summary: Short, untranslated message shown on the task; may contain
            ``%(name)s`` placeholders filled from ``details["params"]``.
        details: Extra JSON-serialisable data stored with the task.
        blocked: A failure that says nothing about the request (a service is
            down): the task blocks until a manager restarts the step, instead of
            following the error branch.
        awaits_person: The automatic part is done, but the step waits for a
            person of its responsible group (e.g. to validate what was read) on
            the function's validation page; it moves on once they complete it.
    """

    ok: bool
    summary: str
    details: dict = field(default_factory=dict)
    #: A failure that says nothing about the request (a service is down): the
    #: task blocks until a manager restarts the step, instead of following the
    #: error branch.
    blocked: bool = False
    #: Success that still needs a person (:attr:`StepFunction.validation_url_name`).
    awaits_person: bool = False

    def as_json(self, code: str) -> dict:
        """Serialise the result for storage on the task.

        Args:
            code: Code of the function that produced the result.

        Returns:
            A dict with ``function``, ``ok``, ``summary`` and the ``details`` keys.
        """
        out = {"function": code, "ok": self.ok, "summary": str(self.summary), **self.details}
        if self.awaits_person:
            out["awaits_person"] = True
        return out


@dataclass
class CardAction:
    """The solid button on a step function's card (``status_box_button``).

    Attributes:
        label: Button text (translated).
        url: Where it goes.
        tone: ``amber`` (waits for someone), ``green`` (done) or ``indigo``.
        count: Small counter shown in the button («2 of 3», «1»), or "".
        summary: The card's first line now, instead of the summary stored when
            the function ran (e.g. «Agendado para 11/12» after a scheduling), or "".
        box_tone: The card's colour now («blue» while running), or "".
    """

    label: str
    url: str
    tone: str = "amber"
    count: str = ""
    summary: str = ""
    #: The card's colour now, instead of the one from the stored result: "blue"
    #: while something runs (an appointment in progress), or "".
    box_tone: str = ""


class StepFunction(ABC):
    """Base class for the work a FUNCTION step does by itself.

    Subclass it, set the attributes and decorate the class with
    :func:`register_function` to make it available in the offering builder.

    Attributes:
        code: Stable identifier stored on the step.
        label: Name shown in the builder.
        description: Explanation shown in the builder.
        params: The function's form in the builder (empty: no form).
        validation_url_name: The page where a person finishes the step, if any.
        requires_assignee: Only the task's assignee may finish it there.
    """

    code: str = ""
    label: str | Promise = ""
    description: str | Promise = ""
    params: tuple[FunctionParam, ...] = ()
    #: URL name of the page where a person finishes the step (``<request pk>``,
    #: ``<task pk>``); with it, :meth:`run` may return ``awaits_person``.
    validation_url_name: str = ""
    #: Only the person the task is assigned to may finish it on that page (it
    #: must be claimed or assigned first), and they stay its assignee.
    requires_assignee: bool = False
    #: Nothing runs by itself: entering the step makes it wait for a person at
    #: once (no worker involved). ``run`` is never called.
    manual: bool = False
    #: The task's summary while a manual function waits.
    waiting_summary: str = ""
    #: May run on a step handed to another offering (its people do it there, e.g.
    #: «Executar agendamento»). Automatic functions may not: they run here.
    delegable: bool = False
    #: Template of the function's card on the task (extends
    #: ``offerings/functions/_card.html`` and fills its ``body`` block).
    card_template: str = "offerings/functions/_default.html"
    #: Text of the card's button while it waits for a person (no progress).
    open_label: str | Promise = pgettext_lazy("button", "Open")

    def primary_action(self, task, result) -> CardAction | None:
        """The card's solid button: «Validar»/«Completar» with the progress when
        the function counts one, else «Abrir» while it waits for a person
        (unless one assignee must take it first), else nothing."""
        from django.utils.translation import gettext, pgettext

        progress = self.progress(task) if self.validation_url_name else None
        if progress:
            done, total = progress["done"], progress["total"]
            pending = done < total
            if progress.get("action") == "complete":
                label = (
                    pgettext("button", "Complete")
                    if pending
                    else "✓ " + pgettext("progress", "Complete")
                )
            else:
                label = gettext("Validate") if pending else "✓ " + gettext("Validated")
            count = gettext("%(done)s of %(total)s") % {"done": done, "total": total}
            return CardAction(
                label, self.validation_url(task), "amber" if pending else "green", count
            )
        from apps.offerings.execution import awaiting_validation

        if awaiting_validation(task) and not self.requires_assignee:
            return CardAction(str(self.open_label), self.validation_url(task), "amber")
        return None

    def validation_url(self, task) -> str:
        """The task's validation page ("" when the function has none)."""
        from django.urls import reverse

        if not self.validation_url_name:
            return ""
        return reverse(self.validation_url_name, args=[task.execution.subject_id, task.pk])

    #: The template of that page (``requests/validate.html`` when empty).
    validation_template: str = ""

    def validation_context(self, view) -> dict:
        """What the function's validation template needs (``view``: the
        ``RequestTaskValidateView``, with ``task``, ``object`` = the request)."""
        return {}

    def validation_post(self, view):
        """The function's own actions on its validation page (everything but
        «Concluir», which is generic): a response, or ``None`` for unknown."""
        return None

    def progress(self, task) -> dict | None:
        """For the step's result: ``{"action", "done", "total"}`` (``action``:
        ``validate`` or ``complete``, the button's wording), or ``None``."""
        return None

    def ready_to_complete(self, task) -> list[str]:
        """What is still missing before a person may complete the step (empty:
        it may). Messages are untranslated, with no placeholders."""
        return []

    def clean_config(self, raw) -> tuple[dict, list]:
        """Check a step's answers to this function's form.

        Args:
            raw: The answers sent by the builder (``{name: value}``).

        Returns:
            ``(config, problems)``: the valid answers, and messages for the
            missing or unknown ones.
        """
        raw = raw if isinstance(raw, dict) else {}
        config, problems = {}, []
        for param in self.params:
            value = str(raw.get(param.name) or "").strip()
            if param.kind in (BOOLEAN, FORM):
                value = value or "-"  # checked below, never «missing»
            if not value:
                if param.required:
                    problems.append(
                        (
                            _("%(field)s: fill it in.")
                            if param.is_text
                            else _("%(field)s: choose one.")
                        )
                        % {"field": param.label}
                    )
                continue
            if param.kind == BOOLEAN:
                config[param.name] = value.lower() in ("1", "true", "on", "yes")
                continue
            if param.kind == FORM:
                specs, errors = self.clean_form(raw.get(param.name))
                problems.extend(m for messages in errors.values() for m in messages)
                if not specs and param.required:
                    problems.append(
                        _("%(field)s: add at least one question.") % {"field": param.label}
                    )
                config[param.name] = specs
                continue
            if param.is_text:
                if len(value) > param.max_length:
                    problems.append(
                        _("%(field)s: at most %(n)d characters.")
                        % {"field": param.label, "n": param.max_length}
                    )
                    continue
                config[param.name] = value
                continue
            if value not in {str(v) for v, _lbl in param.choices()}:
                problems.append(_("%(field)s: not an available option.") % {"field": param.label})
                continue
            config[param.name] = value
        return config, problems

    @staticmethod
    def clean_form(raw) -> tuple[list[dict], dict]:
        """A list of questions from the builder, validated like a request form:
        ``(questions as dicts, {index: [messages]})``."""
        import json
        from dataclasses import asdict

        from apps.offerings.request_form import parse_form_definition

        text = raw if isinstance(raw, str) else json.dumps(raw or [])
        specs, errors = parse_form_definition(text)
        return [asdict(spec) for spec in specs], errors

    def settings(self, config) -> list[dict]:
        """A step's answers to this function's form, for people: one row per
        question, ``{"label", "value", "code", "links"}`` (``value`` is the
        option's label; ``None`` when it was not answered)."""
        config = config if isinstance(config, dict) else {}
        rows = []
        for param in self.params:
            if param.kind == BOOLEAN:
                rows.append(
                    {
                        "label": str(param.label),
                        "code": "",
                        "links": [],
                        "value": str(_("Yes")) if config.get(param.name) else str(_("No")),
                    }
                )
                continue
            if param.kind == FORM:
                labels = [str(q.get("label", "")) for q in config.get(param.name) or []]
                rows.append(
                    {
                        "label": str(param.label),
                        "code": "",
                        "links": [],
                        "value": ", ".join(labels) or None,
                    }
                )
                continue
            code = str(config.get(param.name) or "")
            if param.is_text:
                rows.append(
                    {"label": str(param.label), "code": "", "value": code or None, "links": []}
                )
                continue
            options = {str(v): str(lbl) for v, lbl in param.choices()}
            rows.append(
                {
                    "label": str(param.label),
                    "code": code,
                    "value": options.get(code, code) or None,
                    "links": [(str(lbl), url) for lbl, url in param.links(code)]
                    if code and code in options and param.links
                    else [],
                }
            )
        return rows

    @staticmethod
    def config(task) -> dict:
        """The answers to the function's form for the running task's step."""
        return dict(getattr(task.step, "function_config", None) or {})

    @abstractmethod
    def run(self, task) -> FunctionResult:
        """Do the work for a running task.

        Must not change the task's status: the execution engine does that from the
        returned result.

        Args:
            task: The running ``OfferingTask``.

        Returns:
            The :class:`FunctionResult`.
        """


_REGISTRY: dict[str, type[StepFunction]] = {}


def register_function(cls: type[StepFunction]) -> type[StepFunction]:
    """Class decorator that registers a step function by its code.

    Args:
        cls: The :class:`StepFunction` subclass.

    Returns:
        The same class, unchanged.

    Raises:
        ValueError: If the class has no ``code``.
    """
    if not cls.code:
        raise ValueError(f"{cls.__name__} has no code.")
    _REGISTRY[cls.code] = cls
    return cls


#: Built-in function modules; importing one registers its functions.
BUILTIN_MODULES: tuple[str, ...] = (
    "create_appointment",
    "execute_appointment",
    "extract_document_data",
    "fill_document",
    "fill_form",
)


def _load():
    """Import the built-in function modules so they register themselves."""
    from importlib import import_module

    for name in BUILTIN_MODULES:
        import_module(f"{__name__}.{name}")


def get_function(code: str) -> StepFunction | None:
    """Instantiate the step function with the given code.

    Args:
        code: The function's code.

    Returns:
        A new :class:`StepFunction` instance, or ``None`` if the code is unknown.
    """
    _load()
    cls = _REGISTRY.get(code)
    return cls() if cls else None


def function_choices() -> list[tuple[str, str]]:
    """List the registered functions for a form choice field.

    Returns:
        ``(code, label)`` pairs sorted by code.
    """
    _load()
    return [(code, str(cls.label)) for code, cls in sorted(_REGISTRY.items())]


def function_label(code: str) -> str:
    """Return a function's display label.

    Args:
        code: The function's code.

    Returns:
        The label, or the code itself when the function is unknown.
    """
    _load()
    cls = _REGISTRY.get(code)
    return str(cls.label) if cls else code
