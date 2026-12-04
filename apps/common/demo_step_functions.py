"""Demo data for automatic steps (step functions) in the Cemitérios offerings.

Run by ``seed_default_data`` after the offerings are built. Idempotent: it
updates the seeded v1 steps in place (on purpose, for the demo), so re-running
it on an existing database brings them up to date too.

- The document type catalogue (certidões de óbito, nascimento e casamento,
  autorização de transladação, Cartão de Cidadão), each field with its reading
  template; the request-form questions that upload them name their type.
- «Realizar um funeral»: «Validar documentação» reads the death certificate
  (a failure blocks the task for a manager; the requester is told by the status
  notification); «Registar inumação» fills in the «Auto de inumação».
- «Realizar transladação»: «Validar requerimento» reads the transfer permit;
  «Agendar exumação» schedules the exhumation; «Registar transladação» fills in
  the «Auto de transladação».
- Sample PDFs with real text (marked as demonstration documents) so the
  extraction has something to read.
"""

from __future__ import annotations

from apps.offerings.models import OfferingFormField, OfferingStep, ServiceOffering, StepType

A, BELOW, AFTER_TEXT = "after", "below", "after_text"
TEXT, DATE, DATE_PARTS, NIF, TIME = "text", "date", "date_parts", "nif", "time"

#: The catalogue of document types: {code: spec}. Each field is (code, label,
#: printed labels, position, text before the value, format, validator[, extras]),
#: extras being {"occurrence": n (1 = first), "multiline": bool}.
DOCUMENT_TYPES = {
    "certidao_de_obito": {
        "label": "Certidão de óbito",
        "description": "Certidão do registo civil que prova o óbito.",
        "keywords": ["certidão de óbito", "assento de óbito"],
        "fields": [
            (
                "nome_falecido",
                "Nome do falecido",
                ["Nome do falecido", "Nome da falecida", "Nome do(a) falecido(a)"],
                AFTER_TEXT,
                "Certidão de óbito",
                TEXT,
                "",
            ),
            ("matricula", "Matrícula", ["Matrícula", "N.º do assento"], BELOW, "", TEXT, ""),
            ("sexo", "Sexo", ["Sexo"], A, "", TEXT, ""),
            ("cor", "Cor", ["Cor"], A, "", TEXT, ""),
            (
                "estado_civil_idade",
                "Estado civil e idade",
                ["Estado civil e idade", "Estado civil"],
                A,
                "",
                TEXT,
                "",
            ),
            ("naturalidade", "Naturalidade", ["Naturalidade"], A, "", TEXT, ""),
            (
                "documento_identificacao",
                "Documento de identificação",
                ["Documento de identificação"],
                A,
                "",
                TEXT,
                "",
            ),
            ("eleitor", "Eleitor", ["Eleitor"], A, "", TEXT, ""),
            # Also printed in the heading «FILIAÇÃO E RESIDÊNCIA»: the 2nd one.
            ("filiacao", "Filiação", ["Filiação"], A, "", TEXT, "", {"occurrence": 2}),
            (
                "residencia",
                "Residência",
                ["Residência"],
                A,
                "",
                TEXT,
                "",
                {"occurrence": 2, "multiline": True},
            ),
            (
                "data_obito",
                "Data do óbito",
                [
                    "Data do óbito",
                    "Data de óbito",
                    "Data do falecimento",
                    "Data de falecimento",
                    "Data e hora de falecimento",
                    "Data e hora do falecimento",
                ],
                A,
                "",
                DATE_PARTS,
                "",
            ),
            (
                "hora_obito",
                "Hora do óbito",
                ["Hora do óbito"],
                AFTER_TEXT,
                "Data e hora de falecimento",
                TIME,
                "",
            ),
            (
                "local_obito",
                "Local do óbito",
                [
                    "Local do óbito",
                    "Local de óbito",
                    "Local de falecimento",
                    "Local do falecimento",
                ],
                BELOW,
                "",
                TEXT,
                "",
            ),
            (
                "causa_morte",
                "Causa da morte",
                ["Causa da morte", "Causa do óbito"],
                BELOW,
                "",
                TEXT,
                "",
            ),
            (
                "sepultamento",
                "Sepultamento / cremação",
                [
                    "Sepultamento/cremação (município e cemitério, se conhecido)",
                    "Sepultamento/cremação",
                    "Local de sepultamento",
                    "Sepultamento",
                    "Cremação",
                ],
                A,
                "",
                TEXT,
                "",
            ),
            ("declarante", "Declarante", ["Declarante"], A, "", TEXT, ""),
            (
                "medico",
                "Médico que atestou o óbito",
                [
                    "Nome e número de documento do médico que atestou o óbito",
                    "Médico que atestou o óbito",
                ],
                BELOW,
                "",
                TEXT,
                "",
            ),
            (
                "observacoes",
                "Observações / averbações",
                ["Observações/averbações", "Observações", "Averbações"],
                BELOW,
                "",
                TEXT,
                "",
                {"multiline": True},
            ),
        ],
    },
    "autorizacao_transladacao": {
        "label": "Autorização de transladação",
        "description": "Autorização para transladar restos mortais para outro cemitério.",
        "keywords": ["autorização de transladação"],
        "fields": [
            (
                "numero_autorizacao",
                "Autorização n.º",
                ["Autorização n.º", "Autorização nº", "N.º da autorização"],
                A,
                "",
                TEXT,
                "",
            ),
            (
                "nome_falecido",
                "Nome do falecido",
                ["Nome do falecido", "Nome da falecida"],
                A,
                "",
                TEXT,
                "",
            ),
            (
                "cemiterio_destino",
                "Cemitério de destino",
                ["Cemitério de destino", "Destino"],
                BELOW,
                "",
                TEXT,
                "",
            ),
        ],
    },
    "certidao_de_nascimento": {
        "label": "Certidão de nascimento",
        "description": "Certidão do registo civil que prova o nascimento e a filiação.",
        "keywords": ["certidão de nascimento", "assento de nascimento"],
        "fields": [
            (
                "nome",
                "Nome",
                ["Nome completo", "Nome do registado"],
                AFTER_TEXT,
                "Certidão de nascimento",
                TEXT,
                "",
            ),
            (
                "data_nascimento",
                "Data de nascimento",
                ["Data de nascimento", "Data do nascimento", "Data e hora de nascimento"],
                A,
                "",
                DATE_PARTS,
                "",
            ),
            (
                "local_nascimento",
                "Local de nascimento",
                ["Local de nascimento", "Naturalidade", "Freguesia de nascimento"],
                BELOW,
                "",
                TEXT,
                "",
            ),
            ("filiacao", "Filiação", ["Filiação", "Pais"], BELOW, "", TEXT, ""),
        ],
    },
    "certidao_de_casamento": {
        "label": "Certidão de casamento",
        "description": "Certidão do registo civil que prova o casamento.",
        "keywords": ["certidão de casamento", "assento de casamento"],
        "fields": [
            ("conjuges", "Cônjuges", ["Cônjuges", "Nubentes", "Contraentes"], BELOW, "", TEXT, ""),
            (
                "data_casamento",
                "Data do casamento",
                ["Data do casamento", "Data de casamento"],
                A,
                "",
                DATE_PARTS,
                "",
            ),
            (
                "local_casamento",
                "Local do casamento",
                ["Local do casamento", "Local de casamento"],
                BELOW,
                "",
                TEXT,
                "",
            ),
            ("regime_bens", "Regime de bens", ["Regime de bens", "Regime"], A, "", TEXT, ""),
        ],
    },
    # Read by the extraction service's own Cartão de Cidadão reader (value under
    # the label, checked against the MRZ): no reading template needed.
    "documento_identificacao": {
        "label": "Cartão de Cidadão",
        "description": "Documento de identificação português (frente e verso).",
        "keywords": ["cartão de cidadão", "citizen card", "república portuguesa"],
        "fields": [
            ("apelidos", "Apelido(s)", [], A, "", TEXT, ""),
            ("nomes", "Nome(s)", [], A, "", TEXT, ""),
            ("sexo", "Sexo", [], A, "", TEXT, ""),
            ("nacionalidade", "Nacionalidade", [], A, "", TEXT, ""),
            ("data_nascimento", "Data de nascimento", [], A, "", DATE, "mrz_date"),
            ("n_identificacao", "N.º do documento", [], A, "", TEXT, "pt_cc_number"),
            ("validade", "Validade", [], A, "", DATE, "mrz_date"),
            ("nif", "N.º de Identificação Fiscal (NIF)", [], A, "", NIF, "nif"),
        ],
    },
}

#: {offering: {question key: document type code}}
FORM_DOCUMENTS = {
    "Realizar um funeral": {"certidao-de-obito": "certidao_de_obito"},
    "Realizar transladação": {"autorizacao": "autorizacao_transladacao"},
}

#: {offering: {step code: (function, settings)}}
STEP_FUNCTIONS = {
    "Realizar um funeral": {
        "validate": ("extract_document_data", {}),
        # The grave's code, a context variable used by the «Auto de inumação».
        "assign_grave": (
            "fill_form",
            {
                "fields": [
                    {
                        "key": "sepultura",
                        "label": "Código Sepultura",
                        "field_type": "TEXT",
                        "required": True,
                        "help_text": "Ex.: Talhão B, n.º 12",
                        "options": [],
                        "document_type_id": None,
                    }
                ],
                "public": True,
                "decision": False,
            },
        ),
        "register": ("fill_document", {"template": "auto_inumacao"}),
    },
    "Realizar transladação": {
        "validate": ("extract_document_data", {}),
        "schedule": (
            "create_appointment",
            {
                "title": "Exumação",
                "description": "Exumação dos restos mortais para transladação.",
            },
        ),
        # «Criar agendamento» always hands over to «Executar agendamento» (checked on publish).
        "exhume": ("execute_appointment", {}),
        "register": ("fill_document", {"template": "auto_transladacao"}),
    },
}

#: Seeded steps that no longer exist: the requester is told by the request's
#: status notification (``apps.notifications.notify.status_changed``), not by a
#: «Notificar requerente» step. Removed from databases seeded before, unless a
#: run already used them.
REMOVED_STEPS = {"Realizar um funeral": ("notify_missing_docs",)}


def seed_document_types():
    """Create the catalogue's document types and fields. Idempotent, and never
    overwrites what was configured in the app: an existing type keeps its
    label and phrases, an existing field its reading template (it only gets the
    seeded one while it has no printed labels yet)."""
    from apps.documents.models import DocumentField, DocumentType

    types = {}
    for code, spec in DOCUMENT_TYPES.items():
        doc_type, _created = DocumentType.objects.get_or_create(
            code=code,
            defaults={
                "label": spec["label"],
                "description": spec["description"],
                "machine_readable": True,
                "keywords": spec["keywords"],
            },
        )
        for order, row in enumerate(spec["fields"], 1):
            field_code, label, labels, position, anchor, value_format, validator = row[:7]
            template = {
                "labels": labels,
                "position": position,
                "anchor": anchor,
                "value_format": value_format,
                "occurrence": 1,
                "multiline": False,
                **(row[7] if len(row) > 7 else {}),
            }
            field, created = DocumentField.objects.get_or_create(
                document_type=doc_type,
                code=field_code,
                defaults={"label": label, "order": order, "validator": validator, **template},
            )
            if not created and not field.labels and labels:
                for name, value in template.items():
                    setattr(field, name, value)
                field.save(update_fields=list(template))
        types[code] = doc_type
    return types


def apply_step_functions(service):
    """Make the Cemitérios v1 steps automatic and link the uploaded documents."""
    types = seed_document_types()
    for name, questions in FORM_DOCUMENTS.items():
        for key, code in questions.items():
            OfferingFormField.objects.filter(
                offering__service=service, offering__name=name, offering__version=1, key=key
            ).exclude(document_type=types[code]).update(document_type=types[code])
    for name, steps in STEP_FUNCTIONS.items():
        offering = ServiceOffering.objects.filter(service=service, name=name, version=1).first()
        if offering is None:
            continue
        for code, (function, config) in steps.items():
            # Steps already running that function keep their settings (they may
            # have been edited in the app).
            OfferingStep.objects.filter(offering=offering, code=code).exclude(
                function=function
            ).update(step_type=StepType.FUNCTION, function=function, function_config=config)
    remove_obsolete_steps(service)


def remove_obsolete_steps(service):
    """Delete the ``REMOVED_STEPS`` of the Cemitérios v1 offerings (with their
    transitions), keeping any step an execution already used."""
    for name, codes in REMOVED_STEPS.items():
        for step in OfferingStep.objects.filter(
            offering__service=service,
            offering__name=name,
            offering__version=1,
            code__in=codes,
        ):
            if not step.execution_tasks.exists() and not step.active_executions.exists():
                step.delete()


def demo_pdf(key: str, answers: dict) -> bytes:
    """A sample document for a request-form question, with labelled text the
    extraction can read; clearly marked as a demonstration document."""
    import pymupdf

    name = answers.get("nome-do-falecido", "Pessoa Exemplo")
    if key == "certidao-de-obito":
        lines = [
            "CERTIDÃO DE ÓBITO",
            "Conservatória do Registo Civil de Torres Vedras",
            f"Nome do falecido: {name}",
            f"Data do óbito: {answers.get('data-do-obito', '')}",
            "Local do óbito: Torres Vedras",
        ]
    elif key == "autorizacao":
        destination = answers.get("cemiterio-de-destino") or {}
        lines = [
            "AUTORIZAÇÃO DE TRANSLADAÇÃO",
            "Autorização n.º: 2026/0042",
            f"Nome do falecido: {name}",
            f"Cemitério de destino: {destination.get('locality', 'Torres Vedras')}",
        ]
    else:
        lines = []
    lines += ["", "Documento de demonstração. Sem valor legal."]
    doc = pymupdf.open()
    page = doc.new_page()
    for index, line in enumerate(lines):
        page.insert_text((72, 72 + 22 * index), line, fontsize=12)
    return doc.tobytes()
