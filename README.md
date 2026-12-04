# orgplatform — Organizational Service Platform

A Django **monolithic** service-management platform for a (demo) **Portuguese municipality**: `Torres Vedras, Lisboa`. It models the organisation tree, the municipal services it delivers, the people and roles who run them, and the operational day-to-day: service requests, incidents, problems, changes, offering executions, resources, KPIs/metrics and audit events.

The default dataset makes the app immediately explorable — 9 municipal services, 17 demo accounts, ~24 requests, incidents, problems, changes, offering runs and metric time-series, all under a realistic `Portugal → Lisboa → Torres Vedras` hierarchy.

---

## 1. The project

- **Stack**: Python 3.12 / Django 5.2 / PostgreSQL 16 / Celery + Redis / Channels + Daphne / pytest. Runs locally or via Docker Compose. `services/` holds three in-process libraries (uv workspace members): `file_reader_service` (file checks), `ocr_service` (RapidOCR + label rules, no AI) and `file_writer_service` (Word templates).
- **Shape**: a single `config/` project + 18 app packages under `apps/` — 14 domain apps (notifications included) plus `common` (shared helpers), `dashboard` (views only), `citizen` (citizen portal, views only) and `profiles` (profile/settings). Listed below.
- **Postgres is the real database** — the org hierarchy uses the `ltree` extension (`apps/common/fields.py`), indexed with a GiST index. For quick prototyping, `ENVIRONMENT=proto-dev` runs the dev configuration on SQLite instead (ltree lookups fall back to string comparisons); prod, test and CI stay on Postgres.
- **Authorization is centralized** — `apps/common/authorization.py` provides `can()` and `.visible_to()` queryset managers; operational data is scoped by RBAC, while every authenticated user can read the people directory globally. People write actions remain permission-gated.
- **Docs in Portuguese**: `docs/architecture.md`, `docs/domain-model.md`, `docs/authorization.md`, `docs/er-diagram.mmd`; outstanding issues in `ISSUES.md`.

### Apps (14 domain apps + `common` + `dashboard`)

| App | Holds | Notes |
|---|---|---|
| `organizations` | Organization (ltree tree), OrganizationMembership, OrganizationUnit | `PORTUGAL → LISBOA → TORRES-VEDRAS → 3 parishes` |
| `services` | Service, ServiceActor, ServiceCapability/Assignment | each Service requires a Service Manager actor |
| `people` | Person, Skill, PersonSkill | Person links 1:1 to a Django `User` |
| `access` | Permission, Role, RolePermission, ServiceAccess | RBAC catalogue seeded by `seed_rbac` |
| `requests` | Request, RequestComment, RequestAttachment, FileVersion, FileReading, FieldValidation, GeneratedDocument, Appointment | citizen-facing demand tickets; each asks for one service offering |
| `incidents` | Incident, IncidentUpdate | disruptions & outages (+ Impact/Urgency) |
| `problems` | Problem, ProblemIncident | root-cause management |
| `changes` | Change, ChangeApproval | planned changes + approval chain |
| `notifications` | Notification | in-app notifications: the header bell, the portal's list, status-change and assignment messages, live over WebSockets (`/ws/notifications/`); see ADR 026 |
| `offerings` | ServiceOfferingType, ServiceOffering, OfferingStep, OfferingTransition, OfferingExecution, OfferingTask | definition ≠ instance; type classifies offerings; automatic **function steps** in `functions/` |
| `documents` | DocumentType, DocumentField, SchemaSnapshot | catalogue at `/documents/`: what an uploaded file is and, per field, its reading template (printed labels, value position, format), with a *try it on a document* check; Word templates in `document_templates/` |
| `resources` | Resource, Asset, Equipment, Vehicle, Material, Facility, Supplier, ResourceAssignment | one model and one New resource form per type (`/resources/new/<type>/`) |
| `metrics` | Metric, MetricValue, KPI/KpiMetric, SLA | dashboard data |
| `events` | Event | immutable, generic-FK |
| `audit` | AuditLog | immutable, generic-FK |
| `dashboard` | views only | executive/org/service dashboards (charts) |
| `profiles` | profile settings | header dropdown |
| `citizen` | views only | citizen portal at `/citizen/` (sign-up, catalogue, own requests) |

> `events`/`audit` and generic links (`Problem→Incident`, offering `subject`) use Django **GenericForeignKey** to avoid circular dependencies between apps.

---

## 2. The data (default dataset)

Seeded by `python manage.py seed_default_data [--reset]` (idempotent — stable codes/emails, re-running updates rather than duplicates). The entrypoint also runs it automatically on container start.

### Organization tree

```
Portugal            (COUNTRY)
└── Lisboa          (DISTRICT)
    └── Torres Vedras (MUNICIPALITY)
        ├── Santa Maria, São Pedro e Matacães (PARISH)
        ├── A dos Cunhados e Maceira (PARISH)
        └── Ramalhal             (PARISH)
```

### Services (9) — each bound to an org and a Service Manager

| Service | Bound to | Status | Manager account |
|---|---|---|---|
| Municipal Administration | Torres Vedras | OPERATIONAL | `r.martins` |
| Water Supply | Torres Vedras | **DEGRADED** | `j.fernandes` |
| Sanitation Network | Torres Vedras | OPERATIONAL | `n.barreto` |
| Waste Management | Torres Vedras | OPERATIONAL | `a.duarte` |
| Road Maintenance | Torres Vedras | OPERATIONAL | `t.pereira` |
| Public Lighting | Torres Vedras | OPERATIONAL | `s.almeida` |
| Serviços Gerais | Santa Maria, São Pedro e Matacães | OPERATIONAL | `m.silva` |
| Serviços Educativos | Santa Maria, São Pedro e Matacães | OPERATIONAL | `r.costa` |
| Espaço Público, Infraestruturas e Edifícios | Santa Maria, São Pedro e Matacães | OPERATIONAL | `p.lopes` |
| Serviços Sociais e Associativismo | Santa Maria, São Pedro e Matacães | OPERATIONAL | `m.silva` |
| Cemitérios | Santa Maria, São Pedro e Matacães | OPERATIONAL | `p.lopes` |
| Limpeza Urbana e Espaços Verdes | Santa Maria, São Pedro e Matacães | OPERATIONAL | `p.lopes` |

> Extra service actors: `l.rodrigues` (Operations Manager) on Water Supply; `p.nunes` (Operator) on Waste Management, Road Maintenance and Cemitérios; `a.santos` and `c.oliveira` (Operators) on Cemitérios. André is also an operator in Espaço Público, and Carla in Limpeza Urbana.

### Operational samples

- **Requests** (24) spread across all 9 services — PENDING / IN_PROGRESS / WAITING / DONE (a request's status follows its current task), various priorities; waste & water requests are linked to their offering.
- **Incidents** (8): `Burst main on Rua do Espírito Santo` (INVESTIGATING), `Substation fault…` (OPEN), `Collection vehicle breakdown` (RESOLVED), etc.
- **Problems** (3): `Recurring water main failures`, `Failing lighting control gear`, `Sewer blockages in the old town` (linked to incidents).
- **Changes** (4): `Replace aging trunk main section` (PROPOSED), `Smart bins pilot rollout` (SCHEDULED), with EXECUTIVE approval rows.
- **Service Offerings** (5): `Waste Collection Request` and `Water Maintenance Request` — each a `start → assign → work → verify → end` definition with transitions, plus 4 executions/tasks (running + completed).
  Cemitérios (Matacães) adds three Portuguese offerings owned by `p.lopes`: `Limpar cemitério` (on request + monthly on day 1), `Realizar um funeral` and `Realizar transladação`. Every offering's steps are chained linearly by `order`. A step can name a responsible offering of another service (`OfferingStep.service_offering`; its service is `service_offering.service`).
- Cemitérios includes six sample executions across its three offerings, in running, waiting and completed states; completed runs include task records and action history for every manual step. Re-seeding fills missing task history without resetting executions.
- The six cemetery demo requests include fictitious form answers and clearly marked sample PDF attachments. Re-seeding leaves existing answers and attachments untouched.
- New requests start an execution and create tasks as steps are reached. Execution details show assignees, timings and recorded action history; notifications appear in the header bell (a dropdown). A notification already seen can be deleted with the trash button (header bell, notifications list and citizen portal); unseen ones cannot. New requests, incidents, problems and changes notify the service team, the requester gets a receipt (citizens in the portal's *Notifications*), and assignees are notified when work is assigned to them. When a request changes status (waiting, failed, resolved…) the requester, its assignee and the people assigned to its tasks are notified too; notifications are pushed over WebSockets (`/ws/notifications/`), so the bell and the portal's counter update without a reload. The seeded offerings have no «Notificar requerente» step: the status notification replaces it. To announce something to everybody, run `python manage.py notify_all "message" [--audience all|staff|citizens] [--url /path/] [--dry-run]`: it notifies every active person who can sign in and updates open pages live.
- **Appointments calendar** (`/service-offerings/calendar/`, also under Tasks) shows only requests for the selected service: visible request appointments and the requests of recurring offerings (created ahead, see below). Team shows both; Mine shows appointments where the user participates, created the appointment, or is assigned its task. Recurring requests have no preassigned person and appear only under Team. (a dropdown). A notification already seen can be deleted with the trash button (header bell, notifications list and citizen portal); unseen ones cannot. New requests, incidents, problems and changes notify the service team, the requester gets a receipt (citizens in the portal's *Notifications*), and assignees are notified when work is assigned to them. When a request changes status (waiting, failed, resolved…) the requester, its assignee and the people assigned to its tasks are notified too; notifications are pushed over WebSockets (`/ws/notifications/`), so the bell and the portal's counter update without a reload. The seeded offerings have no «Notificar requerente» step: the status notification replaces it. To announce something to everybody, run `python manage.py notify_all "message" [--audience all|staff|citizens] [--url /path/] [--dry-run]`: it notifies every active person who can sign in and updates open pages live.
- Execution details show a fixed final deadline (start plus the normal path's SLAs) when all manual steps on that path have an SLA; pauses do not extend it.
- Request and incident details show steps for an accessible linked execution, with task actions subject to the same permissions as execution details. Opening an execution (e.g. from Service tasks) takes you to its request; the separate execution page is only shown to people who see the execution but not the request (workers of a step handed to their service). Incidents do not yet start executions automatically.
- Request details also show the execution log and allow authorized viewers to add notes; existing request comments remain visible.
- A task assignee or scoped manager can pause an in-progress task with a reason and resume it; the execution and linked request wait until resumed. Pause and resume events are recorded. A pause's reason or date is changed with *Edit pause*, which needs a comment; that comment is the entry shown in the execution log, and a changed date cancels the old appointment (with the comment as its cancellation text) and creates the new one. Existing deadlines are not adjusted. The reason «Waiting for a scheduled date» asks for a date (not in the past) and records it as an appointment of the request, incident, problem or change; a record's appointments (from pauses and «Criar agendamento») appear in their own *Appointments* card on its page (`Appointment` has a generic `subject`, ADR 025). Each appointment's dropdown has a menu for the people who manage it (the task's assignee, or `appointment.manage`): *Edit* (title, description, place), *Reschedule* (new date + reason; the old one stays as *Cancelled* with its reason), *Start* / *Stop* (*In progress* / *Done*, with the times) and *Cancel* (reason). A pause's own date is rescheduled through the task's *Edit pause*.
- Requests linked to executions follow their execution state: pending → new, running → in progress, waiting → waiting (or failed when the current task is blocked), completed → resolved, failed → failed and cancelled → cancelled. Such requests cannot be closed independently.
- Demo seeding creates a request for each otherwise-unassociated execution, using its creator as requester when available, and preserves existing links and execution history. `python manage.py rebuild_execution_requests --confirm-delete-all-requests` explicitly deletes all existing requests and their related records before rebuilding these links; it does not delete incidents.
- Offering steps can specify a responsible role from the service's configured actors (or the delegated service's actors). Active service actors with that role and scoped execution permission can claim group tasks; managers may assign or reassign them. Existing assignments are preserved.
- Offering and execution step panels show the average active duration of completed tasks for that step and offering version, excluding recorded pauses. Aggregate timings require service and offering visibility.
- The offerings list shows average elapsed time from creation to completion of completed executions for each version, including pauses and waiting; it requires service and offering visibility.
- On the offering detail page, expand a step to see its configured SLA and average active, elapsed and paused times for reliable completed manual tasks of that version.
- The offering detail page lists currently eligible people for the selected step, with ten per page, the count of reliable completed tasks by assignee and average active, elapsed and paused times for those tasks.
- Below that table, pause reasons show counts and total paused time across all tasks of the selected step and offering version, including ongoing pauses.
- The task and pause counts link to the service task table with filters for the selected step and version; pause history lists individual pause events. The activity filter defaults to active tasks and can include historical tasks.
- In the service task queue, filters can narrow the results by assigned person and responsible role without expanding service access.
- For a cemetery productivity demo, run `python manage.py seed_cemetery_productivity` after the default seed. It adds 24 marked fictional requests and executions across the previous three months, including completed tasks exceeding their SLA; re-running leaves them untouched. The six default cemetery examples remain separate. To reduce the original 100-record productivity cohort, `--reduce-legacy` deletes 76 marked requests and their linked executions, tasks, history and attachments.
- The seeded superuser has administrative access without seeded operational roles; its person record is inactive by default and is not offered for task or incident assignment or as a service manager. Re-seeding preserves existing person and membership settings.
- The role catalogue follows the header context: a selected service shows its active configured roles; a selected organization shows active membership roles and roles configured on visible services in its subtree. With no organization selected, it shows the global catalogue. Role definitions and their permissions remain shared.
- Managers can edit a service offering from its detail page. Editing a published offering creates a draft version; existing executions continue to use their original version.
- Each offering version has a configurable default request priority, initially **Very low**. New requests inherit it and display it as read-only; existing requests retain their recorded priority.
- New requests use the signed-in user's linked person as requester and creator; an account without a linked person cannot create a request.
- The people of a request's service offering (active actors of its service, or of a service one of its steps is handed to) and its managers (`offering.manage`) can **edit** the request: title, description, answers and files (a new file becomes a new version and is read again). Resolved, closed and cancelled requests are frozen. Holders of `request.change_offering` (service and request managers) can also **move a request to another service, offering or published version** at the top of the edit page; after a confirmation its steps start over there (current tasks cancelled and kept in the history, answers and files kept, files read again).
- **Resources**: skip truck `TV-103`, bulk water tanker, road compactor — each assigned to field operator `p.nunes`.
- **Metrics**: `requests_created`/`requests_resolved` with 6 months of monthly values (a "waste service health" story), plus KPI `waste_service_health` and two SLAs (240 min / 1440 min response and resolution targets on Waste Management).
- **Events/audit**: a `request.created` Event and a `seed.default_dataset` AuditLog.

`--reset` truncates the domain tables (`organizations_*`, `services_*`, … — RBAC and `auth_user` are preserved except stale demo users) and re-seeds cleanly.

---

## 3. The logic (as implemented & understood)

### Central authorization (`apps/common`)
- `can(user, perm, obj)` decides a single permission; `ModelManager.visible_to(user)` filters to DB level (never in Python) following the org tree: **access flows down** (inherited by descendants, never up/sideways).
- Views use `PermissionRequiredMixin` + `platform_codes`; detail/create views scope to the user's organization (`ScopedDetailView`).
- `ServiceAccess` rows restrict an org membership to specific services; **no rows = all services** under that org subtree.

### RBAC roles (`seed_rbac`, 41 permissions + 9 roles)
Roles are permission bundles; every seeded person gets an `OrganizationMembership` (person↔org↔role). Service managers get a **per-service** clone of `SERVICE_MANAGER` (e.g. `SERVICE_MANAGER_CEMETERIES`, every permission scoped to that one service) with a membership at the service's organization, so they only reach the services they manage. Operators likewise get an `OPERATOR_<KEY>` clone per service they work in (e.g. `OPERATOR_CEMETERIES`), adding `service.view` + `request.create` for that service only, so New Request offers just their services:

| Role | Focus | Key permissions |
|---|---|---|
| `EXECUTIVE` | Platform leadership | org view/manage/delete, people manage, metrics, **change.approve**, audit, role.* |
| `SERVICE_MANAGER` | Own a service | service.manage, request/incident manage, problem.manage, offering.manage, resource.manage, change.manage |
| `OPERATIONS_MANAGER` | Field operations | request assign/close, incident assign/resolve, offering.execute, resource.manage |
| `OPERATOR` | Field staff | request.view/update, incident.create, offering.execute, resource.view |
| `REQUEST_MANAGER` | Demand workflow | request create/update/assign/close, workflow.execute |
| `INCIDENT_MANAGER` | Incident response | incident create/assign/resolve, problem.view |
| `PROBLEM_MANAGER` | Root-cause | problem.manage, change.approve/manage, metrics.view |
| `ANALYST` | Reporting | view requests/incidents/problems, metrics.view/export |
| `SUPPLIES_MANAGER` | Materials | resource.manage, change.view/manage |

### Service Manager requirement (workflow-level rule)
A Service is created with a **Service Manager** (`ServiceCreateForm`/`ServiceCreateView`):
1. The form is a `ModelChoiceField` over active people.
2. On save the service is created, the `SERVICE_MANAGER` role is `get_or_create`d, and a `ServiceActor(actor_type=INTERNAL, active=True)` is linked to the chosen person.
3. `Service.clean()` raises `ValidationError` if an updated service would be left without an active manager; the seed stderr-fails if any service has none.

### Service Offerings (definition vs instance)
`ServiceOffering` = immutable definition (service, name, version, status ACTIVE, `on_request` and/or `on_schedule`) with ordered `OfferingStep`s (START / TASK / APPROVAL / END, `responsible_role`, `required_inputs`, SLA minutes) and `OfferingTransition`s. `OfferingExecution` = a run of a definition: `status` (RUNNING/COMPLETED/…), `current_step`, `completed_at`, plus `OfferingTask`s (assigned to a person, PENDING/IN_PROGRESS/DONE, deadline).

### New request = service + offering
`/requests/new/` asks for a **Service** first — pre-selected from the header's service (or `?service=<pk>`) — and then one of **that service's active offerings** (required). Changing the service reloads the offering list over HTMX (`/requests/new/offerings/?service=<pk>`). There is no separate request type: the type is the offering's `ServiceOfferingType` (e.g. Manutenção, Limpeza, Serviço funerário).

### Building service offerings
Managers with `offering.manage` create offerings at `/service-offerings/new/` (button on the list): offering fields (the offering type can be left "to be defined") plus the plan's steps (responsible offering picked by district → municipality → parish, then step type and SLA), each with a *next* step and an optional *on error* branch. The plan is edited either as a **form** (a list of step cards) or as a **flowchart** (drag steps on a canvas and wire their green *next* / red *on error* outputs, n8n-style; Drawflow from jsDelivr, needs JavaScript) — a dialog asks which on New/Edit, and both edit the same plan; **Notification** steps hold a message for the requester. An offering starts **on request** (listed in New request) and/or **on a recurring schedule** (daily/weekly/monthly/yearly, with start/end dates, and how many days ahead each date's request is created — default 30, 0 = on the day). Each offering stores a **total SLA**, mirrored as a resolution SLA record listed under Analytics › SLAs (`/metrics/slas/`) (sum of the step SLAs on the normal path; a step handed to another service counts that offering's total, and its type/role come from it). SLAs are typed as durations such as `1d 4h 30m`. Each offering can also define a **request form** (text, number, date, yes/no, email, phone, choice, multiple choice, attachment, address) whose questions appear in New request when it is chosen; answers are stored on the request and attachments (≤ 10 MB) are kept under `MEDIA_ROOT` and only downloadable by users who can see the request. Offerings start as **drafts**, **Publish** makes them available for new requests (the previous active version is deprecated), and a published offering is changed through **New version**.

On request creation an execution starts on the published offering. Authorized workers start and complete tasks; managers assign them and resolve failures. **A task can only be started once somebody eligible holds it**: a manager picks an eligible person (*Assign* / *Reassign*) or an eligible person takes it (*Claim task*); *Start* appears only then. A task assigned to someone else can be started (it stays assigned to that person), paused or resumed by a manager or by any operator of the step's group (its role in the service, or every executor for a role-less step). Only the assignee completes or fails it. **Service Offerings › Service tasks** has four nested tabs (`?scope=`): tasks I can execute (`mine`), all tasks in my service (`service`), in my organization (`organization`) and all tasks I may view (`all`), each with an *Activity* switch (ongoing or including history). Filters (organization, service, status, dates, step, role, pause reason and, outside `mine`, assignee) act on the responsible service of each step, including delegated steps. The header's service and organization pre-fill the drawer (`mine`/`service`: both; `organization`: organization only; `all`: none). Step pages link to `scope=all` with step plus assignee/status (per person) or pause reason (per pause cause) filters. The execution log combines viewer notes with recorded task updates; delegated users only see entries for their current task. Notification steps generate in-app notifications.

The Service Offerings list links to a separate monthly calendar of the requests of recurring offerings (and request appointments) for the service selected in the header. A recurring request spans its offering's total SLA in calendar days from its date, rounding partial days up; an absent or zero SLA occupies one day. Schedule dates show only once their request exists; the calendar is independent of the table filters. The calendar loads FullCalendar from jsDelivr and requires JavaScript.

### Automatic steps (step functions)
A step can run a **function** by itself (picked in the builder, with its own settings). It runs on the Celery worker after the request is saved; success follows the normal path, failure the *on error* branch (or blocks the task for a manager when there is none or a service is down). Managers can **Restart step** on any step of an active execution. Built in: **Extrair dados dos documentos** (reads uploaded files whose question names a *document type*, then the step's group validates each value on «Validar»), **Preencher documento** (fills a Word template from the answers and validated values; missing values are completed on «Completar» with a live preview) **Criar agendamento** (the assignee schedules appointments, confirmed once they took place) and **Preencher formulário** (the step's own form, defined in the builder like the request form — text, date, choice, file…; the group fills it in and completes the step, or approves/rejects it, rejecting following *on error*). Form answers are the process's context variables: shown under *Process data* in the request and on the task (never in the request form), **public** (the requester sees them in the portal) or **internal** per step, and available to Word templates as `{{ <step code>.<question key> }}`. The demo Cemitérios offerings use all three: *Validar documentação*/*Validar requerimento* read the death certificate / transfer permit, *Agendar exumação* schedules, *Registar inumação*/*Registar transladação* write the *auto*. Without a worker, function steps wait («A correr automaticamente…»); set `CELERY_TASK_ALWAYS_EAGER=1` to run them inside the web request instead. `EXTRACTOR_ENABLED=0` turns OCR off (the extraction step then blocks). Execution, request and incident pages refresh live over WebSockets (`CHANNEL_LAYER_URL`, default `redis://localhost:6379/1`). How to add a function: `.opencode/obsidian/Procedures/Adding a Step Function.md`.

Celery Beat checks active recurring offerings every minute and a Celery worker starts due executions. Docker Compose includes Redis, a worker and Beat. The `./media` folder is mounted in `web`, `worker` and `beat` (uploads and the Word documents the worker writes are one set of files: without it a document generated in the worker is a 404 in the web, and the worker cannot read new uploads). Redis is bound to `127.0.0.1:6379` on the host; `.env` and `.env.dev` may set `CELERY_BROKER_URL=redis://127.0.0.1:6379/0` for host processes, while Compose uses `redis://redis:6379/0` inside its network. Outside Compose, run `celery -A config worker --loglevel=info` and `celery -A config beat --loglevel=info`, with exactly one Beat instance. A recurring offering creates the request of its next date `recurrence_lead_days` ahead (status *Agendado*, requester Sistema; not counted as open); on the date its run starts on that request and the service managers are notified at start and completion. Cancelling an *Agendado* request skips that date; a schedule change or a deactivated offering cancels it. If a previous recurring execution is active, one due occurrence waits until it finishes; occurrences missed during downtime are not backfilled. To create missing current-step tasks for older active executions, run `python manage.py backfill_execution_tasks --dry-run` first, then `python manage.py backfill_execution_tasks`; use `--service-id <id>` to restrict the operation.

### Permissions and protected reporting

Role permissions are restricted to each membership's organization subtree and any service restrictions. `python manage.py preview_permission_policy` reports the role-policy impact before deployment. The access migration updates existing Executive and Analyst grants; back up the database and restore desired grants explicitly if rollback is required. Requesters can see the full execution log for their own requests, including notes written before this policy.

### Citizen portal (`/citizen/`)
A separate, citizen-facing surface (`apps/citizen/`, templates in `templates/citizen/`, URL namespace `citizen:`). Citizens sign up at `/citizen/signup/` (creates a `User` whose username is the email + a `Person` of type CITIZEN) and sign in at `/citizen/login/`. It does **not** use RBAC memberships: the catalogue shows every alive, active, non-retired service with ACTIVE `on_request` offerings; a citizen can request any of them (same per-offering form as Novo Pedido, execution started automatically) and sees only requests where they are the requester. Request pages show Comments and step progress (no staff names, never Work Notes); attachments download through `/citizen/requests/<pk>/attachments/<id>/`. See ADR 019 in the Obsidian vault.

### Catalog lifecycle (soft-delete)
Organization / Service / Person / Resource / Role support **create / activate / deactivate / soft-delete** via generic lifecycle views (`apps/common/lifecycle.py`): POST-only, gated by `*.create` / `*.manage` / `*.delete`, scoped (404 outside scope). `soft_delete()` fills `deleted_at`; lists hide deleted rows via `.alive()` (seeds keep working because `get_or_create` still sees them).

### Data flow for a request
`Request` (`requester`, `service`, `offering` → its `offering_type`, `status`, `priority`, `assigned_to`) → `OfferingExecution`/`OfferingTask` for new requests → comments, linked incidents → problems/changes for root cause → metrics/KPI rolled up → `Event`/`AuditLog` recorded → dashboards aggregate counts.

---

## 4. Accounts

All demo users have password **`<username>123`** (e.g. `a.duarte` / `a.duarte123`).

| Account | Display name | Role | Membership / service |
|---|---|---|---|
| `admin` | System Administrator | superuser / staff | everything (`admin123` by default, env overridable) |
| `r.martins` | Rita Martins | EXECUTIVE | Torres Vedras |
| `j.fernandes` | José Fernandes | SERVICE_MANAGER | Water Supply |
| `a.duarte` | Ana Duarte | SERVICE_MANAGER | Waste Management |
| `t.pereira` | Tiago Pereira | SERVICE_MANAGER | Road Maintenance |
| `s.almeida` | Sofia Almeida | SERVICE_MANAGER | Public Lighting |
| `m.silva` | Mariana Silva | SERVICE_MANAGER | Serviços Gerais, Serviços Sociais e Associativismo |
| `r.costa` | Rui Costa | SERVICE_MANAGER | Serviços Educativos |
| `n.barreto` | Nuno Barreto | SERVICE_MANAGER | Sanitation Network |
| `p.lopes` | Paula Lopes | SERVICE_MANAGER | Espaço Público, Infraestruturas e Edifícios; Cemitérios; Limpeza Urbana e Espaços Verdes |
| `l.rodrigues` | Luís Rodrigues | OPERATIONS_MANAGER | Torres Vedras (+Water actor) |
| `m.mendes` | Marta Mendes | REQUEST_MANAGER | Torres Vedras |
| `b.lopes` | Beatriz Lopes | INCIDENT_MANAGER | Torres Vedras |
| `h.ferreira` | Hugo Ferreira | PROBLEM_MANAGER | Torres Vedras |
| `i.cardoso` | Inês Cardoso | ANALYST | Torres Vedras |
| `p.nunes` | Pedro Nunes | OPERATOR | Santa Maria, São Pedro e Matacães (+ Waste/Road actors) |
| `a.santos` | André Santos | OPERATOR | Santa Maria, São Pedro e Matacães (+ Cemitérios actor) |
| `c.oliveira` | Carla Oliveira | OPERATOR | Santa Maria, São Pedro e Matacães (+ Cemitérios actor) |

**Citizen portal** (`/citizen/login/`) — demo citizens, all with password `cidadao123` and no staff role: `joana.ribeiro@example.pt`, `antonio.matos@example.pt`, `sofia.carvalho@example.pt` (Santa Maria, São Pedro e Matacães), `rui.gaspar@example.pt` (A dos Cunhados e Maceira), `helena.sousa@example.pt` (Ramalhal). They own 11 requests on the parish offerings of Serviços Gerais, Serviços Educativos and Serviços Sociais e Associativismo (`apps/common/demo_parish.py`).

---

## 5. How to run

```bash
# Docker (db + web):
docker compose up -d --build        # web at http://localhost:8000
# entrypoint runs migrate + seed_rbac + seed_default_data automatically
# (set SEED_DATA=0 to skip the demo dataset; seed_rbac always runs)

# Fresh reset with demo data:
docker compose exec web python manage.py seed_default_data --reset

# Local, no Docker:
docker compose up -d db redis
export POSTGRES_HOST=127.0.0.1    # host-side commands connect through the published port
uv sync && source .venv/bin/activate   # also installs services/ (OCR, Word writer)
python manage.py migrate
python manage.py seed_default_data
python manage.py runserver        # or: pytest
celery -A config worker --loglevel=info   # other terminal: runs automatic steps

# Local on SQLite, no database server (ENVIRONMENT=proto-dev):
cp .env.proto-dev.example .env.proto-dev   # optional; SQLITE_PATH moves the file
ENVIRONMENT=proto-dev python manage.py migrate
ENVIRONMENT=proto-dev python manage.py seed_rbac
ENVIRONMENT=proto-dev python manage.py seed_default_data
ENVIRONMENT=proto-dev python manage.py runserver   # data in ./db.sqlite3
```

`ENVIRONMENT` selects the settings module (`dev` default, `proto-dev`, `prod`, `test`); `.env.{ENVIRONMENT}` is layered on top of `.env`. Pass it in the real environment — it beats the `ENVIRONMENT=dev` in `.env`.

Main surfaces: `/` (context-aware overview), `/organizations/tree/` (org tree with services & managers), `/services/`, `/requests/`, `/incidents/`, `/service-offerings/`, `/metrics/`, `/admin/`.

The header profile menu selects the working **organization** and then an optional **service/role**. The Overview link follows that selection: service → `/service/<pk>/`, organization → `/organization/<pk>/`, neither → the global executive overview. Clicking the active service clears it; clicking the active organization clears both. Services stay hidden until an organization is selected. List views follow the same scope automatically: a selected service scopes lists to it, and a selected organization scopes them to its subtree when no service is picked. An explicit `?organization=<pk>` (subtree scope) or `?service=<pk>` drill-down filter overrides the header scope for that request; an empty value (`?service=`) means “All”.

### CI/CD & automatic deploy (GitHub Actions)

- **Pull request into `dev`/`main`** → `.github/workflows/ci.yml` runs lint (ruff), `pip-audit` and pytest (Postgres 16).
- **Push/merge to `main` or `dev`** → `.github/workflows/deploy.yml` reruns the CI and, if it passes, SSHes into the server, checks out the pushed commit and runs `docker compose -f docker-compose.yml up -d --build`, then waits for a health check.
- The same `docker-compose.yml` runs locally and on the server; the server's `.env` decides the mode. Set `ENVIRONMENT=prod` there (Daphne, for HTTP and WebSockets, instead of runserver). Postgres is published on `127.0.0.1` only, and the demo dataset (known passwords) is seeded by default only when `ENVIRONMENT=dev` — elsewhere it needs `SEED_DATA=1`.
- Required secrets, in a GitHub Environment named after each branch (`main`, `dev`): `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY`, optional `DEPLOY_PORT`. The server checkout lives at `~/OrgService` of the deploy user (override with the Environment variable `DEPLOY_PATH`; it must be under `/home` when Docker is a snap) and keeps its own `.env`.
- Server setup and rollback: `.opencode/obsidian/Procedures/Deploying.md`.

---

## 6. Test status & known issues

- Test suite: **334 passed, 0 failed** (`.venv/bin/python -m pytest -q`).
- Lint and formatting are clean (`.venv/bin/ruff check .`, `.venv/bin/ruff format --check .`).
- Model state is in sync with migrations (`.venv/bin/python manage.py makemigrations --check --dry-run`).
- Run pytest **sequentially** — concurrent runs race on the shared `test_orgplatform` database.

Outstanding issues and their resolutions are recorded in [`ISSUES.md`](ISSUES.md). Architecture and
domain documentation lives in `docs/`; the Obsidian vault under `.opencode/obsidian/` holds the
decision record (ADRs) and task notes.

Logins:
- joana.ribeiro@example.pt / cidadao123
- p.lopes / p.lopes123