"""Template tags in apps/common/templatetags/ui.py."""

from django import forms

from apps.common.templatetags.ui import form_field


class _Form(forms.Form):
    name = forms.CharField(required=True)


def test_form_field_renders_errors_as_html_not_escaped_text():
    form = _Form(data={})
    assert not form.is_valid()
    html = str(form_field(form["name"]))
    assert '<p class="text-xs text-red-600">' in html
    assert "&lt;p" not in html  # the error markup must not be escaped


def test_form_field_still_escapes_the_error_text():
    form = _Form(data={})
    form.is_valid()
    form.add_error("name", "<b>bad</b>")
    html = str(form_field(form["name"]))
    assert "&lt;b&gt;bad&lt;/b&gt;" in html


def test_activity_pills_use_no_blue_or_purple_and_cover_every_action():
    import re

    from apps.common.templatetags.ui import _DEFAULT_PILL, activity_pill
    from apps.offerings.models import TaskActivity

    labelled = TaskActivity(action="x")  # the labels live on the model
    actions = [
        "created",
        "assigned",
        "claimed",
        "started",
        "completed",
        "failed",
        "retry",
        "branch",
        "notified",
        "resumed",
        "paused",
        "pause_edited",
        "function_started",
        "function_succeeded",
        "function_failed",
        "awaiting_validation",
        "validated",
        "rejected",
        "form_saved",
        "queue_failed",
        "offering_changed",
    ]
    for action in actions:
        classes = activity_pill(action)
        assert not re.search(r"(blue|indigo|violet|purple|sky|cyan)", classes), (action, classes)
        assert labelled.__class__(action=action).action_label != action  # a real label
    assert activity_pill("function_started") == activity_pill("started")  # in motion
    assert "emerald" in activity_pill("function_succeeded")
    assert "red" in activity_pill("function_failed") and "red" in activity_pill("queue_failed")
    assert "amber" in activity_pill("awaiting_validation") and "amber" in activity_pill(
        "pause_edited"
    )
    assert activity_pill("created") == _DEFAULT_PILL == activity_pill("something new")


def test_the_log_colours_function_actions(client, make_user, db):
    from django.template.loader import render_to_string

    from apps.offerings.models import TaskActivity

    class Entry(TaskActivity):
        class Meta:
            proxy = True
            app_label = "offerings"

    html = render_to_string(
        "offerings/_execution_log.html",
        {"log_entries": [Entry(action="function_started"), Entry(action="function_succeeded")]},
    )
    assert 'bg-teal-50 text-teal-700 ring-teal-600/20">Function started</span>' in html
    assert 'bg-emerald-50 text-emerald-700 ring-emerald-600/20">Function succeeded</span>' in html
