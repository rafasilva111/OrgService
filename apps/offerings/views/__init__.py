"""Service Offerings views, one module per area:

- ``catalog``: the list, the calendar of scheduled runs and an offering's detail;
- ``tasks``: the service task queue;
- ``executions``: an execution's page, its notes and the actions on its tasks;
- ``builder``: create, edit, preview, publish, new version, delete draft.

Queries shared with other apps live in ``apps.offerings.selectors`` and the note
form in ``apps.offerings.forms``. They are re-exported here so existing imports
(``apps.offerings.views.visible_executions``…) keep working; new code should
import them from their own modules.
"""

from apps.offerings.execution import PAUSE_DRAFT, add_execution_note
from apps.offerings.forms import ExecutionNoteForm
from apps.offerings.selectors import (
    TASK_SCOPES,
    actionable_tasks,
    execution_delegated_only,
    execution_is_requester,
    execution_log_entries,
    execution_step_tasks,
    execution_subject_context,
    execution_visible_services,
    member_organizations,
    ongoing_service_tasks,
    pause_reason_choices,
    step_task_filters,
    task_assignee_choices,
    task_role_choices,
    task_service_choices,
    task_services,
    task_step_choices,
    visible_executions,
)
from apps.offerings.views.builder import (
    OfferingBuilderView,
    OfferingDeleteDraftView,
    OfferingNewVersionView,
    OfferingPreviewView,
    OfferingPublishView,
    function_catalogue,
)
from apps.offerings.views.catalog import (
    OfferingCalendarEventsView,
    OfferingCalendarView,
    ServiceOfferingDetailView,
    ServiceOfferingListView,
    editor_dialog,
    editor_mode,
    editor_url,
)
from apps.offerings.views.executions import (
    OfferingExecutionDetailView,
    OfferingTaskActionView,
)
from apps.offerings.views.tasks import OfferingTaskListView

__all__ = [
    "PAUSE_DRAFT",
    "TASK_SCOPES",
    "ExecutionNoteForm",
    "OfferingBuilderView",
    "OfferingCalendarEventsView",
    "OfferingCalendarView",
    "OfferingDeleteDraftView",
    "OfferingExecutionDetailView",
    "OfferingNewVersionView",
    "OfferingPreviewView",
    "OfferingPublishView",
    "OfferingTaskActionView",
    "OfferingTaskListView",
    "ServiceOfferingDetailView",
    "ServiceOfferingListView",
    "actionable_tasks",
    "add_execution_note",
    "editor_dialog",
    "editor_mode",
    "editor_url",
    "execution_delegated_only",
    "execution_is_requester",
    "execution_log_entries",
    "execution_step_tasks",
    "execution_subject_context",
    "execution_visible_services",
    "function_catalogue",
    "member_organizations",
    "ongoing_service_tasks",
    "pause_reason_choices",
    "step_task_filters",
    "task_assignee_choices",
    "task_role_choices",
    "task_service_choices",
    "task_services",
    "task_step_choices",
    "visible_executions",
]
