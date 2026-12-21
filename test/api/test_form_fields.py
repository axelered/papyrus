import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem
from httpx import Response
from pikepdf import Array, Dictionary, Name, String

from test.fixtures import samples
from test.fixtures.pdfs import edited

JOB_APPLICATION = Path('test/data/job_application.pdf')


def _read(client: TestClient, headers: dict[str, str], content: bytes, name: str = 'form.pdf', **metadata: Any):
    data = {'metadata': json.dumps(metadata)} if metadata else None
    return client.post('/v1/form-fields', headers=headers, data=data, files={'file': (name, content)})


def _fields(response: Response) -> dict[str, dict[str, Any]]:
    assert response.status_code == 200, response.text
    return {field['name']: field for field in response.json()['formFields']}


def _field(document: pikepdf.Pdf, name: str) -> pikepdf.Object:
    return next(field for field in document.Root.AcroForm.Fields if str(field.T) == name)


def _leftovers(work_dir: Path) -> list[Path]:
    return list(work_dir.iterdir()) if work_dir.exists() else []


# - - - Form Fields


def _same(*values: str) -> list[dict[str, str]]:
    return [{'value': value, 'label': value} for value in values]


def test_lists_the_fields_of_a_real_form(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _read(client, auth_headers, JOB_APPLICATION.read_bytes(), 'job_application.pdf')

    fields = _fields(response)
    body = response.json()
    assert set(body) == {'source', 'options', 'formFields'}
    assert body['options'] == {}
    source = body['source']
    assert (source['uri'], source['name'], source['label'], source['pageCount']) == (
        'file://file',
        'job_application.pdf',
        'pdf',
        1,
    )
    names = {
        'IT': 'Italy',
        'FR': 'France',
        'DE': 'Germany',
        'ES': 'Spain',
        'GB': 'United Kingdom',
        'US': 'United States',
    }
    countries = [{'value': value, 'label': label} for value, label in names.items()]
    assert [(name, field['kind'], field.get('value'), field['options']) for name, field in fields.items()] == [
        ('name', 'text', None, []),
        ('email', 'text', None, []),
        ('phone', 'text', None, []),
        ('city', 'editable_choice', None, _same('Milan', 'Rome', 'Turin', 'Paris', 'Berlin', 'Madrid', 'London')),
        ('country', 'choice', None, countries),
        ('position', 'text', None, []),
        ('languages', 'multi_choice', [], _same('English', 'Italian', 'French', 'German', 'Spanish')),
        ('start_date', 'text', None, []),
        ('privacy', 'checkbox', False, []),
        ('contract', 'radio', None, _same('full-time', 'part-time', 'internship')),
    ]
    assert _leftovers(work_dir) == []


def test_lists_every_kind_in_form_order(client: TestClient, auth_headers: dict[str, str]):
    response = _read(client, auth_headers, samples.pdf_form())

    # no push button, no node that only groups fields, and `signer` once for its two widgets
    assert [(f['name'], f['kind'], f['options']) for f in response.json()['formFields']] == [
        ('name', 'text', []),
        ('applicant.address.zip', 'text', []),
        ('signer', 'text', []),
        ('privacy', 'checkbox', []),
        ('size', 'radio', _same('small', 'large')),
        ('country', 'choice', [{'value': 'IT', 'label': 'Italy'}, {'value': 'FR', 'label': 'France'}]),
        ('city', 'editable_choice', _same('Rome', 'Paris')),
        ('colors', 'multi_choice', _same('red', 'green', 'blue')),
        ('signature', 'signature', []),
    ]


def test_lists_a_field_without_a_widget(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        field = document.make_indirect(Dictionary(T='reference', FT=Name.Tx, V='A-1'))
        document.Root.AcroForm.Fields.insert(0, field)

    fields = _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))

    assert list(fields)[:2] == ['reference', 'name']
    assert fields['reference']['value'] == 'A-1'


# - - - Values


def test_empty_fields_have_no_value_but_checkboxes_and_lists(client: TestClient, auth_headers: dict[str, str]):
    fields = _fields(_read(client, auth_headers, samples.pdf_form()))

    assert {name: field['value'] for name, field in fields.items() if 'value' in field} == {
        'privacy': False,
        'colors': [],
    }


@pytest.mark.parametrize(
    ('name', 'stored', 'value'),
    [
        ('name', String('Ada'), 'Ada'),
        ('name', String('Zoë 李'), 'Zoë 李'),
        ('name', String(''), None),
        ('privacy', Name.Yes, True),
        ('privacy', Name.Off, False),
        ('size', Name.large, 'large'),
        ('size', Name.Off, None),
        ('country', String('FR'), 'FR'),
        ('country', Array(['FR']), 'FR'),
        ('city', String('Turin'), 'Turin'),
        ('colors', Array(['red', 'blue']), ['red', 'blue']),
        ('colors', String('red'), ['red']),
    ],
)
def test_values_are_the_ones_a_form_filling_takes(
    client: TestClient, auth_headers: dict[str, str], name: str, stored: pikepdf.Object, value: Any
):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, name).V = stored

    assert _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))[name].get('value') == value


def test_long_text_is_read_from_a_stream(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, 'name').V = document.make_stream(b'Ada Lovelace')

    assert _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))['name']['value'] == 'Ada Lovelace'


def test_button_names_outside_utf8_are_readable(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, 'size').V = Name.small

    # a Latin-1 name, as older writers store it
    content = edited(samples.pdf_form(), edit).replace(b'/small', b'/gr#F6')
    size = _fields(_read(client, auth_headers, content))['size']

    assert size['value'] == 'grö'
    assert size['options'] == _same('grö', 'large')


# - - - Refusals


def _add_xfa(document: pikepdf.Pdf) -> None:
    document.Root.AcroForm.XFA = document.make_stream(b'<xdp/>')


def _sign(document: pikepdf.Pdf) -> None:
    _field(document, 'signature').V = Dictionary(Type=Name.Sig, Contents=String(b'signed'))


def _keep_push_button(document: pikepdf.Pdf) -> None:
    document.Root.AcroForm.Fields = Array([_field(document, 'submit')])


@pytest.mark.parametrize(
    ('content', 'reason'),
    [
        (lambda: edited(samples.pdf_form(), _add_xfa), 'XFA'),
        (lambda: edited(samples.pdf_form(), _sign), 'signed'),
        (lambda: edited(samples.pdf_form(), _keep_push_button), 'no form fields'),
        (samples.pdf, 'no form fields'),
    ],
    ids=['xfa', 'signed', 'push button only', 'no form'],
)
def test_forms_that_cannot_be_filled_are_refused(
    client: TestClient, auth_headers: dict[str, str], work_dir: Path, content: Callable[[], bytes], reason: str
):
    response = _read(client, auth_headers, content())

    body = response.json()
    assert (response.status_code, body['code'], body['retryable']) == (422, 'unsupported_form', False)
    assert reason in body['detail']
    assert _leftovers(work_dir) == []


@pytest.mark.parametrize(
    ('name', 'content', 'status', 'code'),
    [
        ('form.pdf', b'%PDF-1.7\n' + b'garbage ' * 40, 422, 'unreadable_file'),
        ('form.pdf', samples.pdf_bundle(user_password='secret'), 422, 'unreadable_file'),
        ('form.docx', samples.docx(), 415, 'unsupported_format'),
    ],
    ids=['corrupt', 'password', 'office'],
)
def test_sources_that_cannot_be_read_are_refused(
    client: TestClient, auth_headers: dict[str, str], name: str, content: bytes, status: int, code: str
):
    response = _read(client, auth_headers, content, name)

    assert (response.status_code, response.json()['code']) == (status, code)


# - - - Request


def test_requires_api_key(client: TestClient, app: FastAPI):
    response = client.post('/v1/form-fields', files={'file': ('form.pdf', samples.pdf_form())})

    assert response.status_code == 401
    assert app.state.admission.in_flight == 0


def test_reads_a_stored_source(client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem):
    s3_fs.pipe('docs/form.pdf', samples.pdf_form())

    response = client.post('/v1/form-fields', headers=auth_headers, json={'source': 's3://store/docs/form.pdf'})

    assert 'applicant.address.zip' in _fields(response)
    assert response.json()['source']['uri'] == 's3://store/docs/form.pdf'


@pytest.mark.parametrize('field', [{'output': 'json'}, {'destination': 's3://store/out/a.json'}])
def test_output_fields_are_rejected(client: TestClient, auth_headers: dict[str, str], field: dict[str, str]):
    response = _read(client, auth_headers, samples.pdf_form(), **field)

    assert (response.status_code, response.json()['code']) == (422, 'validation_error')
