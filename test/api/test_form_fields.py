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


def test_children_inherit_without_a_link_to_their_parent(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        child = document.make_indirect(Dictionary(T='city'))
        group = document.make_indirect(Dictionary(T='billing', FT=Name.Tx, V='Turin', Kids=Array([child])))
        document.Root.AcroForm.Fields.append(group)

    field = _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))['billing.city']

    assert (field['kind'], field['value']) == ('text', 'Turin')


@pytest.mark.parametrize(
    ('name', 'key', 'value', 'options'),
    [
        ('country', '/Opt', Array([Array(['IT', 'Italy']), Array(['FR']), Array(['a', 'b', 'c']), 7]), ['IT']),
        ('country', '/Opt', String('IT'), []),
        ('name', '/F', Name.Print, []),
        ('name', '/Ff', String('x'), []),
        ('name', '/V', Dictionary(), []),
        ('name', '/Rect', String('x'), []),
        ('name', '/Rect', Array([72, Name.x, 300, 710]), []),
    ],
    ids=['options', 'options not a list', 'flags', 'field flags', 'value', 'box', 'box corner'],
)
def test_malformed_entries_are_skipped(
    client: TestClient, auth_headers: dict[str, str], name: str, key: str, value: pikepdf.Object, options: list[str]
):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, name)[key] = value

    fields = _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))

    assert len(fields) == 9
    assert 'value' not in fields[name]
    assert [option['value'] for option in fields[name]['options']] == options


def test_a_button_with_malformed_appearances_is_no_option(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, 'size').Kids[0].AP = Name.x

    fields = _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))

    assert fields['size']['options'] == _same('large')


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
        ('colors', String(''), []),
    ],
)
def test_values_are_the_ones_a_form_filling_takes(
    client: TestClient, auth_headers: dict[str, str], name: str, stored: pikepdf.Object, value: Any
):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, name).V = stored

    assert _fields(_read(client, auth_headers, edited(samples.pdf_form(), edit)))[name].get('value') == value


def test_a_repeated_field_takes_the_value_of_its_copy(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.Fields.append(document.make_indirect(Dictionary(T='name', FT=Name.Tx, V='Ada')))

    response = _read(client, auth_headers, edited(samples.pdf_form(), edit))

    assert [field['name'] for field in response.json()['formFields']].count('name') == 1
    assert _fields(response)['name']['value'] == 'Ada'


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


# - - - Boxes

# `name` spans x 72-300 and y 690-710 from the bottom left of a 612 x 792 page
_NAME = [0.1176, 0.1035, 0.4902, 0.1288]
_CROPPED = [0.0625, 0.1139, 0.4583, 0.1417]
_CROP = Array([36, 72, 612, 792])


def _boxes(response: Response, name: str) -> list[tuple[int, list[float]]]:
    return [(box['pageIndex'], box['bbox']) for box in _fields(response)[name]['boxes']]


def test_boxes_are_fractions_of_the_page_from_its_top_left(client: TestClient, auth_headers: dict[str, str]):
    response = _read(client, auth_headers, samples.pdf_form())

    assert _boxes(response, 'name') == [(0, _NAME)]
    # one per button
    assert _boxes(response, 'size') == [(0, [0.1176, 0.1793, 0.1503, 0.2045]), (0, [0.1176, 0.2172, 0.1503, 0.2424])]
    # one per place the field shows
    assert _boxes(response, 'signer') == [(0, [0.1176, 0.8485, 0.4902, 0.8737]), (1, _NAME)]


@pytest.mark.parametrize(
    ('keys', 'bbox'),
    [
        ({'Rotate': 90}, [0.8712, 0.1176, 0.8965, 0.4902]),
        ({'Rotate': 180}, [0.5098, 0.8712, 0.8824, 0.8965]),
        ({'Rotate': 270}, [0.1035, 0.5098, 0.1288, 0.8824]),
        ({'Rotate': -90}, [0.1035, 0.5098, 0.1288, 0.8824]),
        ({'CropBox': _CROP}, _CROPPED),
        # the part of the crop outside the page is not shown
        ({'CropBox': Array([36, 72, 900, 900])}, _CROPPED),
        ({'CropBox': _CROP, 'Rotate': 90}, [0.8583, 0.0625, 0.8861, 0.4583]),
    ],
    ids=['90', '180', '270', '-90', 'cropped', 'crop past the page', 'cropped and rotated'],
)
@pytest.mark.parametrize('inherited', [False, True], ids=['page', 'inherited'])
def test_boxes_follow_the_page_as_shown(
    client: TestClient, auth_headers: dict[str, str], keys: dict[str, Any], bbox: list[float], inherited: bool
):
    def edit(document: pikepdf.Pdf) -> None:
        target = document.Root.Pages if inherited else document.pages[0].obj
        for key, value in keys.items():
            target[f'/{key}'] = value

    assert _boxes(_read(client, auth_headers, edited(samples.pdf_form(), edit)), 'name') == [(0, bbox)]


@pytest.mark.parametrize(
    ('key', 'value'),
    [('/F', 1 << 1), ('/F', 1 << 5), ('/Rect', Array([700, 100, 800, 120])), ('/Rect', Array([0, 0, 0, 0]))],
    ids=['hidden', 'no view', 'off the page', 'empty'],
)
def test_widgets_not_shown_have_no_box(
    client: TestClient, auth_headers: dict[str, str], key: str, value: pikepdf.Object
):
    def edit(document: pikepdf.Pdf) -> None:
        _field(document, 'name')[key] = value
        _field(document, 'signer').Kids[0][key] = value

    response = _read(client, auth_headers, edited(samples.pdf_form(), edit))

    assert _boxes(response, 'name') == []
    assert _boxes(response, 'signer') == [(1, _NAME)]


def test_a_widget_stored_in_the_page_has_a_box(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        for page in document.pages:
            page.obj.Annots = Array([Dictionary(dict(widget.items())) for widget in page.obj.Annots])

    response = _read(client, auth_headers, edited(samples.pdf_form(), edit))

    assert _boxes(response, 'name') == [(0, _NAME)]
    assert _boxes(response, 'signer') == [(0, [0.1176, 0.8485, 0.4902, 0.8737]), (1, _NAME)]


def test_a_widget_listed_on_two_pages_has_two_boxes(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.pages[1].obj.Annots.append(_field(document, 'name'))

    response = _read(client, auth_headers, edited(samples.pdf_form(), edit))

    assert _boxes(response, 'name') == [(0, _NAME), (1, _NAME)]


# - - - Refusals


def _add_xfa(document: pikepdf.Pdf) -> None:
    document.Root.AcroForm.XFA = document.make_stream(b'<xdp/>')


def _sign(document: pikepdf.Pdf) -> None:
    _field(document, 'signature').V = Dictionary(Type=Name.Sig, Contents=String(b'signed'))


def _sign_unnamed(document: pikepdf.Pdf) -> None:
    _sign(document)
    del _field(document, 'signature').T


def _sign_copy(document: pikepdf.Pdf) -> None:
    signed = Dictionary(T='signature', FT=Name.Sig, V=Dictionary(Type=Name.Sig))
    document.Root.AcroForm.Fields.append(document.make_indirect(signed))


def _sign_widget(document: pikepdf.Pdf) -> None:
    widget = document.make_indirect(Dictionary(Subtype=Name.Widget, V=Dictionary(Type=Name.Sig)))
    _field(document, 'signature').Kids = Array([widget])


def _keep_push_button(document: pikepdf.Pdf) -> None:
    document.Root.AcroForm.Fields = Array([_field(document, 'submit')])


@pytest.mark.parametrize(
    ('content', 'reason'),
    [
        (lambda: edited(samples.pdf_form(), _add_xfa), 'XFA'),
        (lambda: edited(samples.pdf_form(), _sign), 'signed'),
        (lambda: edited(samples.pdf_form(), _sign_unnamed), 'signed'),
        (lambda: edited(samples.pdf_form(), _sign_copy), 'signed'),
        (lambda: edited(samples.pdf_form(), _sign_widget), 'signed'),
        (lambda: edited(samples.pdf_form(), _keep_push_button), 'no form fields'),
        (samples.pdf, 'no form fields'),
    ],
    ids=['xfa', 'signed', 'signed unnamed', 'signed copy', 'signed widget', 'push button only', 'no form'],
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
