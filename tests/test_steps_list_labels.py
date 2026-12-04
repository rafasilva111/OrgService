"""The step list (request create, offering preview/detail) labels each step's type."""

from types import SimpleNamespace

from django.template.loader import render_to_string

from apps.offerings.builder import PreviewStep


def _label_html(step):
    return render_to_string(
        "offerings/_steps.html", {"steps": [step], "offering": SimpleNamespace(sla_minutes=None)}
    )


def test_a_handed_off_step_that_runs_a_function_shows_the_function():
    """«Executar limpeza» is handed to Limpeza Urbana and runs «Executar agendamento»:
    the list shows the function, like the request's steps panel does."""
    step = PreviewStep(
        code="clean",
        name="Executar limpeza",
        step_type="FUNCTION",
        order=30,
        is_external=True,
        effective_offering=SimpleNamespace(offering_type=SimpleNamespace(name="Limpeza")),
        function="execute_appointment",
    )
    html = _label_html(step)
    assert "⚙" in html
    assert ">Limpeza<" not in html


def test_a_handed_off_step_without_a_function_shows_the_offering_type():
    step = PreviewStep(
        code="clean",
        name="Executar limpeza",
        step_type="TASK",
        order=30,
        is_external=True,
        effective_offering=SimpleNamespace(offering_type=SimpleNamespace(name="Limpeza")),
    )
    assert "Limpeza" in _label_html(step)
