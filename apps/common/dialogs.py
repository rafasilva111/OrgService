"""Server-side configuration for the shared choice dialog (``AppDialog.choose``).

A choice dialog asks the user to pick one of several actions, e.g. "build the
plan as a form or as a flowchart". Views build the config with
``choice_dialog`` and templates hand it to the page with ``json_script``; a
trigger then opens it::

    {{ editor_dialog|json_script:"editor-dialog" }}
    <a href="{{ default_url }}" data-choice-dialog="editor-dialog">New</a>

On a link, the chosen option's ``href`` is followed (the link's own ``href`` is
the no-JavaScript fallback). On a form (``data-choice-input="<name>"``), the
chosen ``value`` is written into that input and the form is submitted.
See ``templates/common/dialogs/_script.html``.
"""

from dataclasses import dataclass

from apps.common.templatetags.ui import ICONS


@dataclass(frozen=True)
class DialogChoice:
    value: str
    label: str
    description: str = ""
    icon: str = ""  # a name from ``ui.ICONS``
    href: str = ""

    def as_json(self):
        return {
            "value": self.value,
            "label": str(self.label),
            "description": str(self.description),
            "icon": ICONS.get(self.icon, ""),
            "href": self.href,
        }


def choice_dialog(title, choices, message="", cancel_label=""):
    """JSON-ready config for ``AppDialog.choose``."""
    return {
        "title": str(title),
        "message": str(message),
        "cancelLabel": str(cancel_label),
        "choices": [choice.as_json() for choice in choices],
    }
