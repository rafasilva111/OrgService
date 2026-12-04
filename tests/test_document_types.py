"""Document type catalogue: pages, reading templates configured in the app."""

import pytest
from django.urls import reverse

from apps.common.demo_step_functions import seed_document_types
from apps.documents.models import DocumentField, DocumentType, ValuePosition

pytestmark = pytest.mark.django_db


@pytest.fixture
def catalogue(db):
    return seed_document_types()


@pytest.fixture
def manager(client, make_user, make_person, make_role, make_membership, org_tree):
    user = make_user()
    person = make_person(user, name="Gestor")
    make_membership(
        person, org_tree["parish_a"], make_role(permissions=["offering.view", "document.manage"])
    )
    client.force_login(user)
    return user


@pytest.fixture
def viewer(client, make_user, make_person, make_role, make_membership, org_tree):
    user = make_user()
    person = make_person(user, name="Leitor")
    make_membership(person, org_tree["parish_a"], make_role(permissions=["offering.view"]))
    client.force_login(user)
    return user


def _pdf(lines):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    for index, line in enumerate(lines):
        page.insert_text((72, 72 + 22 * index), line, fontsize=12)
    return doc.tobytes()


def test_seed_catalogue_has_templates_and_is_idempotent(catalogue):
    assert set(catalogue) == {
        "certidao_de_obito",
        "autorizacao_transladacao",
        "certidao_de_nascimento",
        "certidao_de_casamento",
        "documento_identificacao",
    }
    local = DocumentField.objects.get(document_type__code="certidao_de_obito", code="local_obito")
    assert "Local de falecimento" in local.labels and local.position == ValuePosition.BELOW
    assert catalogue["documento_identificacao"].has_coded_rules
    # What was configured in the app is never overwritten by the seed.
    local.labels = ["Sítio"]
    local.save()
    seed_document_types()
    local.refresh_from_db()
    assert local.labels == ["Sítio"]
    schema = catalogue["certidao_de_obito"].extraction_schema()
    date = next(f for f in schema["fields"] if f["code"] == "data_obito")
    assert date["layout"]["format"] == "date_parts"


def test_list_and_detail(catalogue, viewer, client):
    body = client.get(reverse("documents:index")).content.decode()
    assert "Certidão de óbito" in body and "Certidão de casamento" in body
    assert reverse("documents:create") not in body  # cannot manage
    doc = catalogue["certidao_de_obito"]
    body = client.get(reverse("documents:detail", args=[doc.pk])).content.decode()
    assert "Local de falecimento" in body and "Try it on a document" in body
    assert "Drop the file here, or" in body and 'type="file" name="sample"' in body
    assert client.get(reverse("documents:create")).status_code == 403


def test_try_a_sample_reads_without_saving(catalogue, viewer, client):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from apps.requests.models import FileReading

    doc = catalogue["certidao_de_obito"]
    sample = SimpleUploadedFile(
        "amostra.pdf",
        _pdf(
            [
                "CERTIDAO DE OBITO",
                "Nome do falecido: Joaquim Silva",
                "Data do obito: 03/02/2025",
                "Local do obito: Torres Vedras",
            ]
        ),
        content_type="application/pdf",
    )
    response = client.post(reverse("documents:detail", args=[doc.pk]), {"sample": sample})
    body = response.content.decode()
    assert "data-sample-result" in body
    assert "Joaquim Silva" in body and "03/02/2025" in body and "Torres Vedras" in body
    assert "Recognised as this type" in body
    assert not FileReading.objects.exists()


def test_create_a_type_with_its_reading_template(manager, client):
    data = {
        "label": "Requerimento",
        "code": "requerimento",
        "description": "",
        "machine_readable": "on",
        "keywords": "requerimento\nexmo. senhor",
        "fields-TOTAL_FORMS": "2",
        "fields-INITIAL_FORMS": "0",
        "fields-MIN_NUM_FORMS": "0",
        "fields-MAX_NUM_FORMS": "1000",
        "fields-0-label": "Requerente",
        "fields-0-code": "requerente",
        "fields-0-labels": "Nome do requerente\nRequerente",
        "fields-0-position": "after",
        "fields-0-anchor": "",
        "fields-0-value_format": "text",
        "fields-0-validator": "",
        "fields-0-description": "",
        "fields-0-order": "1",
        "fields-0-occurrence": "1",
        "fields-1-label": "Assunto",
        "fields-1-code": "assunto",
        "fields-1-labels": "",
        "fields-1-position": "after_text",
        "fields-1-anchor": "",
        "fields-1-value_format": "text",
        "fields-1-validator": "",
        "fields-1-description": "",
        "fields-1-order": "2",
        "fields-1-occurrence": "1",
    }
    response = client.post(reverse("documents:create"), data)
    assert response.status_code == 400  # «after a text» needs the text
    assert "Write the text printed on the line before the value." in response.content.decode()
    data["fields-1-anchor"] = "Exmo. Senhor Presidente"
    response = client.post(reverse("documents:create"), data)
    doc = DocumentType.objects.get(code="requerimento")
    assert response.status_code == 302
    assert doc.keywords == ["requerimento", "exmo. senhor"]
    requerente = doc.fields.get(code="requerente")
    assert requerente.labels == ["Nome do requerente", "Requerente"]
    edit = client.get(reverse("documents:edit", args=[doc.pk])).content.decode()
    assert "Nome do requerente\nRequerente" in edit
    assert 'name="code"' in edit and "disabled" in edit  # the code is fixed once created


def test_a_new_configured_type_is_read_without_code(manager, client):
    import ocr_service

    doc = DocumentType.objects.create(
        code="licenca_obras", label="Licença de obras", machine_readable=True
    )
    DocumentField.objects.create(
        document_type=doc, code="titular", label="Titular", labels=["Titular da licença"], order=1
    )
    DocumentField.objects.create(
        document_type=doc,
        code="numero",
        label="Número",
        position=ValuePosition.AFTER_TEXT,
        anchor="LICENÇA DE OBRAS",
        order=2,
    )
    pdf = _pdf(["LICENCA DE OBRAS", "123/2026", "Titular da licença: Ana Costa"])
    report = ocr_service.extract(pdf, "licenca.pdf", doc.extraction_schema())
    values = {f["name"]: (f["value"] or "").replace(" ", "") for f in report["fields"]}
    assert values == {"titular": "AnaCosta", "numero": "123/2026"}


def test_full_death_certificate_template_reads_a_registry_certificate(catalogue):
    """Columns of labels with values under them, a label repeated in a heading,
    an address over two lines, «DECLARAÇÃO» that looks like «DECLARANTE»."""
    import pymupdf

    import ocr_service

    doc = pymupdf.open()
    page = doc.new_page()
    rows = [
        (90, [(200, "CERTIDAO DE OBITO")]),
        (112, [(200, "Maria Helena Costa")]),
        (150, [(40, "SEXO"), (160, "COR"), (320, "ESTADO CIVIL E IDADE")]),
        (166, [(40, "Feminino"), (160, "Parda"), (320, "Viuva, 78 anos")]),
        (200, [(40, "NATURALIDADE"), (320, "DOCUMENTO DE IDENTIFICACAO")]),
        (216, [(40, "Campinas"), (320, "RG 12345678")]),
        (250, [(40, "FILIACAO E RESIDENCIA")]),
        (270, [(40, "Filiacao: Joao Costa e Ana Costa")]),
        (286, [(40, "Residencia: Rua das Acacias, 125")]),
        (302, [(40, "Bairro Jardim Central")]),
        (340, [(40, "DATA E HORA DE FALECIMENTO"), (330, "DIA"), (390, "MES"), (450, "ANO")]),
        (356, [(40, "as 06:45 horas"), (330, "14"), (390, "08"), (450, "2024")]),
        (390, [(40, "CAUSA DA MORTE")]),
        (406, [(40, "Pneumonia")]),
        (440, [(40, "SEPULTAMENTO"), (330, "DECLARANTE")]),
        (456, [(40, "Cemiterio Parque da Paz"), (330, "Carlos Costa")]),
        (490, [(40, "OBSERVACOES")]),
        (506, [(40, "Declaracao de obito n.2 0001")]),
    ]
    for y, cells in rows:
        for x, text in cells:
            page.insert_text((x, y), text, fontsize=11)
    report = ocr_service.extract(
        doc.tobytes(), "certidao.pdf", catalogue["certidao_de_obito"].extraction_schema()
    )
    got = {f["name"]: (f["value"] or "").replace(" ", "").upper() for f in report["fields"]}
    expected = {
        "nome_falecido": "MARIAHELENACOSTA",
        "sexo": "FEMININO",
        "cor": "PARDA",
        "estado_civil_idade": "VIUVA,78ANOS",
        "naturalidade": "CAMPINAS",
        "documento_identificacao": "RG12345678",
        "filiacao": "JOAOCOSTAEANACOSTA",
        "residencia": "RUADASACACIAS,125BAIRROJARDIMCENTRAL",
        "data_obito": "14/08/2024",
        "hora_obito": "06:45",
        "causa_morte": "PNEUMONIA",
        "sepultamento": "CEMITERIOPARQUEDAPAZ",
        "declarante": "CARLOSCOSTA",
        "observacoes": "DECLARACAODEOBITON.20001",
    }
    assert {k: got[k] for k in expected} == expected
