"""Size limits on what the offering editor may send (report 3.3)."""

import json

import pytest

from apps.access.models import Role
from apps.offerings import builder
from apps.offerings.models import ServiceOffering
from apps.offerings.request_form import MAX_FORM_QUESTIONS, parse_form_definition

pytestmark = pytest.mark.django_db


def _parse(raw):
    return builder.parse_definition(
        raw, roles=Role.objects.none(), offerings=ServiceOffering.objects.none()
    )


def test_a_plan_with_too_many_steps_is_refused():
    steps = [{"key": f"s{i}", "name": f"Step {i}"} for i in range(builder.MAX_STEPS + 1)]
    result = _parse(json.dumps(steps))
    assert result.steps == [] and "at most 200 steps" in result.errors[0]
    assert _parse(json.dumps(steps[: builder.MAX_STEPS])).ok


def test_a_huge_plan_is_refused_before_being_read():
    result = _parse("[" + " " * builder.MAX_DEFINITION_BYTES + "]")
    assert result.steps == [] and result.errors == ["The work plan is too large."]


def test_inputs_per_step_are_capped():
    inputs = [f"input {i}" for i in range(builder.MAX_INPUTS_PER_STEP + 5)]
    result = _parse(json.dumps([{"key": "a", "name": "A", "inputs": inputs}]))
    assert len(result.steps[0].inputs) == builder.MAX_INPUTS_PER_STEP
    assert "at most 50 inputs" in result.step_errors[0][0]


def test_forms_have_a_question_limit():
    too_many = [{"label": f"Q{i}"} for i in range(MAX_FORM_QUESTIONS + 1)]
    specs, errors = parse_form_definition(json.dumps(too_many))
    assert specs == [] and "at most 100 questions" in errors[-1][0]
    specs, errors = parse_form_definition(json.dumps(too_many[:MAX_FORM_QUESTIONS]))
    assert len(specs) == MAX_FORM_QUESTIONS and not errors


def test_a_step_form_uses_the_same_question_limit():
    from apps.offerings.functions import get_function

    fields = [{"label": f"Q{i}"} for i in range(MAX_FORM_QUESTIONS + 1)]
    config, problems = get_function("fill_form").clean_config({"fields": fields})
    assert config["fields"] == [] and any("at most 100 questions" in p for p in problems)
