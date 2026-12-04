# ocr_service

Reads the fields of a document from RapidOCR text: no AI, no model, no extra
service. Django calls it in-process:

```python
import ocr_service

report = ocr_service.extract(data, "cc.jpg", document_type.extraction_schema())
for f in report["fields"]:
    f["name"], f["value"], f["confidence"], f["status"], f["decision"], f["verified_by"]
```

In NotService it runs behind `apps.notary.extractor.ExtractorClient`
(`EXTRACTOR_ENABLED=0` turns it off).

## Rules per document type

The schema (NotService's catalogue) says *what* to read; `ocr_service/rules/`
says *where it is printed*, one module per document type, matched by the
schema's `code` (which the form field the file was uploaded to decides; the
file's name plays no part):

| Module | Layout |
|---|---|
| `rules/cartao_cidadao.py` | value **below** its label, checked against the MRZ |
| `rules/caderneta_predial.py` | `LABEL: value` in sections (repeated labels told apart by section) |
| `rules/certidao_predial.py` | `LABEL: value`, header and «AP. n.º de data - facto» inscrições |
| `rules/generic.py` | any other type or field: `Label: value` by the schema label |

A rule (`rules/base.py`) gives a field's printed labels, its section, which
occurrence, what to do when nothing follows the label (`below`), whether it runs
over several lines, a parser, a regex for values with no label, or a reader of
its own (a table row). The engine (`layout.py`) joins each row's OCR boxes into a
line, finds every label of the section in it (tolerating OCR noise: more in a
box's first characters, less inside prose; the label printed as is wins over
one only similar), and a value runs from its label to the next one.

To support a new document type: add `rules/<type code>.py` with a
`DocumentRules`, register it in `rules/__init__.py`, and add a fixture with real
OCR rows to `tests/fixtures/`.

## How the fields are read (Cartão de Cidadão)

1. **Schema → card field.** Each schema field is matched by its code (`apelidos`,
   `nif`, `validade`…) and, failing that, by fuzzy-matching its label against the
   card's labels («Surname», «Número de Identificação Fiscal»…). A field the card
   doesn't know is still searched for, using its own label as the anchor. Only a
   `documento_identificacao` schema is matched to card fields: on any other
   document (caderneta, certidão…) every field is read by its own label, with no MRZ.
2. **Printed text.** The card's label is found in the OCR, tolerating RapidOCR's
   mangling (`ARELIDOISI/SURNAME`, `DATEOFBIRTN`). The value is the text just below
   it, in its column. Glued columns (`F1.66`, `426349253ZY801042034`) are cut by the
   estimated x position of each character.
3. **MRZ.** It is parsed as a second, independent reading: number (ICAO extended
   format, as the CC uses), dates, sex, nationality and names. A filler read as `K`
   is tolerated, and spaces the OCR dropped from names are restored from it.
4. **Decision.** An automatic accept needs both readings to agree *and* a
   deterministic proof: the CC number check digits, or an MRZ date check digit.
   Names are always confirmed by a person. The NIF is checksum-verified, but the MRZ
   doesn't carry it, so it is one reading only and goes to review.

## Confidence (0–1, recorded, never used to decide)

| Reading | Score |
|---|---|
| Printed text | lowest OCR confidence of the value's boxes × label match × 1.0 when the value has the expected form, else 0.6 |
| MRZ | OCR confidence of the MRZ lines, halved when the field's check digit fails |
| Both agree | `1 − (1 − a)(1 − b)` |
| One reading | its own score |
| Conflict | none (no value) |
| Proven by a checksum | `1 − (1 − c) × 0.1` |
| Fails its check | `c × 0.5` |

## Tests

```bash
cd services/ocr_service && uv run --package ocr-service pytest -q
```

`tests/test_rules_predial.py` replays RapidOCR's output on a sample caderneta and
certidão (`tests/fixtures/`), including the boxes the sample leaves blank, which
must stay empty.
