import base64
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem
from httpx import Response
from pikepdf import Array, Dictionary, Name, String

from test.fixtures import samples
from test.fixtures.pdfs import add_xfa, edited, everything, flattened, form_field, page_texts

JOB_APPLICATION = Path('test/data/job_application.pdf')
VALUES = {
    'name': 'Ada Lovelace',
    'email': 'ada@axelered.com',
    'city': 'Zürich',
    'country': 'IT',
    'languages': ['English', 'French'],
    'privacy': True,
    'contract': 'part-time',
}


def _fill(
    client: TestClient,
    headers: dict[str, str],
    content: bytes,
    values: dict[str, Any],
    name: str = 'form.pdf',
    **metadata: Any,
) -> Response:
    data = {'metadata': json.dumps({'values': values, **metadata})}
    return client.post('/v1/fill', headers=headers, data=data, files={'file': (name, content)})


def _filled(response: Response) -> bytes:
    assert response.status_code == 200, response.text
    return response.content


def _values(client: TestClient, headers: dict[str, str], content: bytes) -> dict[str, Any]:
    """What a form reading finds, without the empty fields"""
    response = client.post('/v1/form-fields', headers=headers, files={'file': ('form.pdf', content)})
    assert response.status_code == 200, response.text
    return {field['name']: field['value'] for field in response.json()['formFields'] if 'value' in field}


def _set(name: str, **entries: Any) -> Callable[[pikepdf.Pdf], None]:
    def edit(document: pikepdf.Pdf) -> None:
        for key, value in entries.items():
            form_field(document, name)[f'/{key}'] = value

    return edit


def _leftovers(work_dir: Path) -> list[Path]:
    return list(work_dir.iterdir()) if work_dir.exists() else []


# - - - Values


def test_fills_every_kind_of_a_real_form(client: TestClient, auth_headers: dict[str, str]):
    content = _filled(_fill(client, auth_headers, JOB_APPLICATION.read_bytes(), VALUES))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert str(form_field(result, 'name').V) == 'Ada Lovelace'
        assert str(form_field(result, 'city').V) == 'Zürich'
        assert str(form_field(result, 'country').V) == 'IT'
        assert [str(item) for item in form_field(result, 'languages').V] == ['English', 'French']
        privacy, contract = form_field(result, 'privacy'), form_field(result, 'contract')
        # names, not text: viewers match them with the appearances
        assert (privacy.V, privacy.AS) == (Name.Yes, Name.Yes)
        assert contract.V == Name('/part-time')
        assert [kid.AS for kid in contract.Kids] == [Name.Off, Name('/part-time'), Name.Off]
        assert result.Root.AcroForm.NeedAppearances
    assert _values(client, auth_headers, content) == VALUES


def test_fills_nested_fields_by_full_name(client: TestClient, auth_headers: dict[str, str]):
    values = {'applicant.address.zip': '20121', 'signer': 'Ada'}
    content = _filled(_fill(client, auth_headers, samples.pdf_form(), values))

    assert _values(client, auth_headers, content) == {**values, 'privacy': False, 'colors': []}


def test_fills_a_child_without_a_link_to_its_parent(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        children = [document.make_indirect(Dictionary(T=name)) for name in ('city', 'zip')]
        group = document.make_indirect(Dictionary(T='billing', FT=Name.Tx, V='Turin', Kids=Array(children)))
        document.Root.AcroForm.Fields.append(group)

    content = _filled(_fill(client, auth_headers, edited(samples.pdf_form(), edit), {'billing.city': 'Rome'}))

    values = _values(client, auth_headers, content)
    assert (values['billing.city'], values['billing.zip']) == ('Rome', 'Turin')


def test_fills_every_copy_of_a_repeated_field(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.Fields.append(document.make_indirect(Dictionary(T='name', FT=Name.Tx, V='old')))

    content = _filled(_fill(client, auth_headers, edited(samples.pdf_form(), edit), {'name': 'Ada'}))

    with pikepdf.open(io.BytesIO(content)) as result:
        copies = [field for field in result.Root.AcroForm.Fields if str(field.T) == 'name']
        assert [str(field.V) for field in copies] == ['Ada', 'Ada']


def test_a_field_of_another_kind_with_the_same_name_is_left_alone(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        privacy = form_field(document, 'privacy')
        privacy.T, privacy.V, privacy.AS = 'name', Name.Yes, Name.Yes

    content = _filled(_fill(client, auth_headers, edited(samples.pdf_form(), edit), {'name': 'Ada'}))

    with pikepdf.open(io.BytesIO(content)) as result:
        text, checkbox = (field for field in result.Root.AcroForm.Fields if str(field.T) == 'name')
        assert str(text.V) == 'Ada'
        assert (checkbox.V, checkbox.AS, '/Yes' in checkbox.AP.N) == (Name.Yes, Name.Yes, True)


def test_a_radio_group_moves_to_the_new_button(client: TestClient, auth_headers: dict[str, str]):
    first = _filled(_fill(client, auth_headers, samples.pdf_form(), {'size': 'small'}))
    second = _filled(_fill(client, auth_headers, first, {'size': 'large'}))

    with pikepdf.open(io.BytesIO(second)) as result:
        size = form_field(result, 'size')
        assert (size.V, [kid.AS for kid in size.Kids]) == (Name.large, [Name.Off, Name.large])


def test_a_button_name_outside_utf8_is_selected(client: TestClient, auth_headers: dict[str, str]):
    # a Latin-1 name, as older writers store it
    source = edited(samples.pdf_form(), _set('size', V=Name.small)).replace(b'/small', b'/gr#F6')
    source = _filled(_fill(client, auth_headers, source, {'size': 'large'}))

    content = _filled(_fill(client, auth_headers, source, {'size': 'grö'}))

    with pikepdf.open(io.BytesIO(content)) as result:
        size = form_field(result, 'size')
        assert bytes(size.V) == bytes(size.Kids[0].AS) == b'/gr\xf6'


def test_a_checkbox_is_unticked(client: TestClient, auth_headers: dict[str, str]):
    ticked = _filled(_fill(client, auth_headers, samples.pdf_form(), {'privacy': True}))
    content = _filled(_fill(client, auth_headers, ticked, {'privacy': False}))

    with pikepdf.open(io.BytesIO(content)) as result:
        privacy = form_field(result, 'privacy')
        assert (privacy.V, privacy.AS) == (Name.Off, Name.Off)


def test_a_ticked_checkbox_keeps_the_box_it_has(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        # two boxes under one name, the second one ticked
        size = form_field(document, 'size')
        size.Ff, size.V, size.Kids[1].AS = 0, Name.large, Name.large

    content = _filled(_fill(client, auth_headers, edited(samples.pdf_form(), edit), {'size': True}))

    with pikepdf.open(io.BytesIO(content)) as result:
        size = form_field(result, 'size')
        assert (size.V, [kid.AS for kid in size.Kids]) == (Name.large, [Name.Off, Name.large])


def test_a_list_drops_its_old_selection(client: TestClient, auth_headers: dict[str, str]):
    source = edited(samples.pdf_form(), _set('colors', V=String('red'), I=Array([0])))
    content = _filled(_fill(client, auth_headers, source, {'colors': ['green', 'blue']}))

    with pikepdf.open(io.BytesIO(content)) as result:
        colors = form_field(result, 'colors')
        assert [str(item) for item in colors.V] == ['green', 'blue']
        # the positions of the old picks, which viewers can prefer to the value
        assert '/I' not in colors


def test_text_drops_its_old_rich_text(client: TestClient, auth_headers: dict[str, str]):
    source = edited(samples.pdf_form(), _set('name', V=String('old'), RV=String('<p>old</p>')))
    content = _filled(_fill(client, auth_headers, source, {'name': 'Ada'}))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert '/RV' not in form_field(result, 'name')


@pytest.mark.parametrize('values', [{}, {'city': 'Oslo'}], ids=['empty', 'one'])
def test_fields_not_named_keep_their_values(client: TestClient, auth_headers: dict[str, str], values: dict[str, Any]):
    source = edited(samples.pdf_form(), _set('name', V=String('Ada')))
    content = _filled(_fill(client, auth_headers, source, values))

    assert _values(client, auth_headers, content) == {'name': 'Ada', 'privacy': False, 'colors': [], **values}


def test_empty_text_and_lists_are_values(client: TestClient, auth_headers: dict[str, str]):
    filled = _filled(_fill(client, auth_headers, samples.pdf_form(), {'name': 'Ada', 'colors': ['red']}))
    content = _filled(_fill(client, auth_headers, filled, {'name': '', 'colors': []}))

    assert _values(client, auth_headers, content) == {'privacy': False, 'colors': []}


def test_read_only_fields_are_filled(client: TestClient, auth_headers: dict[str, str]):
    source = edited(samples.pdf_form(), _set('name', Ff=1))
    content = _filled(_fill(client, auth_headers, source, {'name': 'Ada'}))

    assert _values(client, auth_headers, content)['name'] == 'Ada'


# - - - Appearances


def _shown(content: bytes) -> list[str]:
    return page_texts(flattened(content))


def _real(edit: Callable[[pikepdf.Pdf], None]) -> bytes:
    """The real form edited: its fields have a font to be drawn with"""
    return edited(JOB_APPLICATION.read_bytes(), edit)


def test_the_page_shows_the_values(client: TestClient, auth_headers: dict[str, str]):
    content = _filled(_fill(client, auth_headers, JOB_APPLICATION.read_bytes(), VALUES))

    [text] = _shown(content)
    # a choice shows its label, not the value it holds
    for shown in ('Ada Lovelace', 'ada@axelered.com', 'Zürich', 'Italy'):
        assert shown in text


def test_a_list_box_shows_its_labels(client: TestClient, auth_headers: dict[str, str]):
    source = _real(_set('country', Ff=0, Rect=Array([190, 500, 390, 585])))
    [text] = _shown(_filled(_fill(client, auth_headers, source, {'country': 'FR'})))

    assert 'France' in text and 'FR' not in text


def test_every_widget_shows_the_value(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica, Encoding=Name.WinAnsiEncoding)
        document.Root.AcroForm.DR = Dictionary(Font=Dictionary(Helv=font))

    texts = _shown(_filled(_fill(client, auth_headers, edited(samples.pdf_form(), edit), {'signer': 'Ada'})))

    assert texts == ['Ada', 'Ada']


def test_a_new_value_replaces_the_old_one_on_the_page(client: TestClient, auth_headers: dict[str, str]):
    first = _filled(_fill(client, auth_headers, JOB_APPLICATION.read_bytes(), {'name': 'Grace'}))
    [text] = _shown(_filled(_fill(client, auth_headers, first, {'name': 'Ada'})))

    assert 'Ada' in text and 'Grace' not in text


def test_multiline_text_breaks_into_lines(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        _set('position', Ff=1 << 12, Rect=Array([190, 480, 290, 525]))(document)
        font = document.Root.AcroForm.DR.Font.Helv
        font.FirstChar, font.LastChar, font.Widths = 32, 126, Array([500] * 95)

    source = _real(edit)
    [text] = _shown(_filled(_fill(client, auth_headers, source, {'position': 'Head of\nresearch and development'})))

    lines = text.splitlines()
    assert 'Head of' in lines
    # wrapped at the edge of the field
    assert 'development' in lines


def test_comb_text_is_spread_over_its_cells(client: TestClient, auth_headers: dict[str, str]):
    # 10 cells of 30 points
    source = _real(_set('name', Ff=1 << 24, MaxLen=10))
    content = _filled(_fill(client, auth_headers, source, {'name': 'ZQX'}))

    assert [int(x // 30) for x in _left_edges(content, 'ZQX')] == [0, 1, 2]


def _left_edges(content: bytes, characters: str) -> list[float]:
    """Where each character starts, from the left edge of the `name` field"""
    page = pdfium.PdfDocument(flattened(content))[0].get_textpage()
    text = page.get_text_range()
    return [page.get_charbox(text.index(character))[0] - 190 for character in characters]


@pytest.mark.parametrize(
    'entries',
    [
        {'Ff': 1 << 12},
        {'Ff': 1 << 24, 'MaxLen': 10},
        {'Ff': 1 << 24},
        {'Ff': 1 << 24, 'MaxLen': Name.x},
        {'Ff': 1 << 12, 'DA': String('0 g')},
        {'Ff': 1 << 12, 'DA': String('(')},
    ],
    ids=['multiline', 'comb', 'comb without a limit', 'comb with a malformed limit', 'no font', 'malformed style'],
)
def test_a_field_that_names_no_usable_font_is_filled(
    client: TestClient, auth_headers: dict[str, str], entries: dict[str, Any]
):
    source = edited(samples.pdf_form(), _set('name', **entries))
    content = _filled(_fill(client, auth_headers, source, {'name': 'Ada'}))

    assert _values(client, auth_headers, content)['name'] == 'Ada'


@pytest.mark.parametrize('font', ['Helv', 'Other'], ids=['text outside the font', 'font not in the form'])
def test_multiline_text_that_cannot_be_drawn_is_filled(client: TestClient, auth_headers: dict[str, str], font: str):
    source = _real(_set('name', Ff=1 << 12, DA=String(f'/{font} 10 Tf')))
    content = _filled(_fill(client, auth_headers, source, {'name': 'Ada\n李'}))

    assert _values(client, auth_headers, content)['name'] == 'Ada\n李'


# - - - Flattening


def _flat(client: TestClient, headers: dict[str, str], content: bytes, values: dict[str, Any]) -> bytes:
    return _filled(_fill(client, headers, content, values, options={'flatten': True}))


def _pictures(content: bytes) -> list[bytes]:
    return [page.render(scale=2).to_pil().tobytes() for page in pdfium.PdfDocument(content)]


def _annotations(document: pikepdf.Pdf) -> list[pikepdf.Object]:
    return [item for page in document.pages for item in page.obj.get('/Annots', [])]


def test_flattening_turns_the_form_into_page_content(client: TestClient, auth_headers: dict[str, str]):
    content = _flat(client, auth_headers, JOB_APPLICATION.read_bytes(), VALUES)

    [text] = page_texts(content)
    for shown in ('Ada Lovelace', 'ada@axelered.com', 'Zürich', 'Italy'):
        assert shown in text
    with pikepdf.open(io.BytesIO(content)) as result:
        assert '/AcroForm' not in result.Root
        assert _annotations(result) == []
    refused = client.post('/v1/form-fields', headers=auth_headers, files={'file': ('form.pdf', content)})
    assert refused.json()['code'] == 'unsupported_form'


@pytest.mark.parametrize('rotation', [0, 90, 180, 270])
def test_a_flattened_page_looks_like_the_form_printed(client: TestClient, auth_headers: dict[str, str], rotation: int):
    source = _real(lambda document: document.pages[0].rotate(rotation, relative=False))
    form = _filled(_fill(client, auth_headers, source, VALUES))

    pictures = _pictures(_flat(client, auth_headers, source, VALUES))

    assert pictures == _pictures(flattened(form))
    assert pictures != _pictures(source)


def test_flattening_without_values_keeps_the_form_as_it_is(client: TestClient, auth_headers: dict[str, str]):
    form = _filled(_fill(client, auth_headers, JOB_APPLICATION.read_bytes(), VALUES))
    expected = _pictures(flattened(form))
    with pikepdf.open(io.BytesIO(form)) as document:
        # a form whose appearances are up to date
        del document.Root.AcroForm.NeedAppearances
        buffer = io.BytesIO()
        document.save(buffer)

    assert _pictures(_flat(client, auth_headers, buffer.getvalue(), {})) == expected


def test_a_form_filled_before_keeps_its_appearances(client: TestClient, auth_headers: dict[str, str]):
    source = _real(_set('position', Ff=1 << 12, Rect=Array([190, 480, 390, 525])))
    form = _filled(_fill(client, auth_headers, source, {**VALUES, 'position': 'Head of\nresearch'}))

    [text] = page_texts(_flat(client, auth_headers, form, {}))

    # the label and the line break, not the value as it is stored
    assert 'Italy' in text
    assert {'Head of', 'research'} <= set(text.splitlines())


def test_values_stored_without_an_appearance_are_drawn(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        # as writers that leave the drawing to the viewer
        _set('name', V=String('Grace Hopper'))(document)
        _set('country', V=String('FR'))(document)
        _set('privacy', V=Name.Yes)(document)
        document.Root.AcroForm.NeedAppearances = True

    expected = {'name': 'Grace Hopper', 'country': 'FR', 'privacy': True}
    drawn = _filled(_fill(client, auth_headers, JOB_APPLICATION.read_bytes(), expected))

    assert _pictures(_flat(client, auth_headers, _real(edit), {})) == _pictures(flattened(drawn))


def test_a_field_without_an_appearance_is_drawn(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        name = form_field(document, 'name')
        name.V = String('Grace Hopper')
        del name.AP

    [text] = page_texts(_flat(client, auth_headers, _real(edit), {'city': 'Rome'}))

    assert 'Grace Hopper' in text and 'Rome' in text


def test_fields_that_cannot_be_drawn_leave_no_widget(client: TestClient, auth_headers: dict[str, str]):
    content = _flat(client, auth_headers, samples.pdf_form(), {'colors': ['red']})

    with pikepdf.open(io.BytesIO(content)) as result:
        assert '/AcroForm' not in result.Root
        assert _annotations(result) == []


def test_a_ticked_checkbox_that_cannot_show_it_is_flattened(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        _set('privacy', V=Name.Yes, AP=Dictionary())(document)
        document.Root.AcroForm.NeedAppearances = True

    assert len(page_texts(_flat(client, auth_headers, edited(samples.pdf_form(), edit), {}))) == 2


@pytest.mark.parametrize('flags', [1 << 1 | 1 << 2, 0, 1 << 5], ids=['hidden', 'not printed', 'no view'])
def test_fields_that_do_not_print_are_left_out(client: TestClient, auth_headers: dict[str, str], flags: int):
    content = _flat(client, auth_headers, _real(_set('name', F=flags)), {'name': 'Ada', 'city': 'Rome'})

    [text] = page_texts(content)
    assert 'Ada' not in text and 'Rome' in text
    # not kept in the file either
    assert b'Ada' not in everything(content)


def _drop_name(document: pikepdf.Pdf) -> None:
    del form_field(document, 'name').T


def _share_name(document: pikepdf.Pdf) -> None:
    # a text field after a checkbox of the same name
    fields = document.Root.AcroForm.Fields
    name, privacy = form_field(document, 'name'), form_field(document, 'privacy')
    name.T = 'privacy'
    document.Root.AcroForm.Fields = Array([privacy, *(item for item in fields if item != privacy)])


def _unlist(document: pikepdf.Pdf) -> None:
    fields = document.Root.AcroForm.Fields
    document.Root.AcroForm.Fields = Array([item for item in fields if str(item.T) != 'name'])


def _store_in_page(document: pikepdf.Pdf) -> None:
    page = document.pages[0].obj
    page.Annots = Array([Dictionary(dict(widget.items())) for widget in page.Annots])


@pytest.mark.parametrize('edit', [_drop_name, _share_name, _unlist, _store_in_page])
def test_fields_a_form_reading_leaves_out_are_drawn(
    client: TestClient, auth_headers: dict[str, str], edit: Callable[[pikepdf.Pdf], None]
):
    def store(document: pikepdf.Pdf) -> None:
        _set('name', V=String('Grace Hopper'))(document)
        edit(document)
        document.Root.AcroForm.NeedAppearances = True

    [text] = page_texts(_flat(client, auth_headers, _real(store), {}))

    assert 'Grace Hopper' in text


@pytest.mark.parametrize('redraw', [True, False], ids=['outdated', 'missing'])
def test_long_text_kept_in_a_stream_is_drawn(client: TestClient, auth_headers: dict[str, str], redraw: bool):
    def edit(document: pikepdf.Pdf) -> None:
        name = form_field(document, 'name')
        name.V = document.make_stream(b'Grace Hopper')
        if redraw:
            document.Root.AcroForm.NeedAppearances = True
        else:
            del name.AP

    [text] = page_texts(_flat(client, auth_headers, _real(edit), {}))

    assert 'Grace Hopper' in text


def test_a_tagged_pdf_keeps_no_hidden_values(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        _set('name', F=2)(document)
        _set('email', F=2, V=String('grace@axelered.com'))(document)
        # the tags of a page point to its widgets
        tags = [Dictionary(Type=Name.OBJR, Obj=form_field(document, name)) for name in ('name', 'email')]
        document.Root.StructTreeRoot = document.make_indirect(Dictionary(Type=Name.StructTreeRoot, K=Array(tags)))

    content = everything(_flat(client, auth_headers, _real(edit), {'name': 'Ada'}))

    assert b'Ada' not in content and b'grace@' not in content


def test_flattening_leaves_comments_and_links(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        for kind, flags in ((Name.Square, 4), (Name.Text, 0), (Name.Link, 0)):
            look = document.make_stream(b'0 0 9 9 re f', Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 9, 9])
            comment = Dictionary(Type=Name.Annot, Subtype=kind, F=flags, Rect=[10, 10, 19, 19], AP=Dictionary(N=look))
            document.pages[0].obj.Annots.append(document.make_indirect(comment))

    content = _flat(client, auth_headers, _real(edit), VALUES)

    with pikepdf.open(io.BytesIO(content)) as result:
        assert [item.Subtype for item in _annotations(result)] == [Name.Square, Name.Text, Name.Link]


def test_a_flattened_form_in_json(client: TestClient, auth_headers: dict[str, str]):
    options = {'flatten': True}
    body = _fill(client, auth_headers, JOB_APPLICATION.read_bytes(), VALUES, options=options, output='json').json()

    assert body['options'] == options
    assert body['result']['name'] == 'form-filled.pdf'
    assert 'Ada Lovelace' in page_texts(base64.b64decode(body['result']['content']))[0]


def test_destination_receives_the_flattened_form(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem
):
    destination, options = 's3://store/out/ada.pdf', {'flatten': True}
    response = _fill(
        client, auth_headers, JOB_APPLICATION.read_bytes(), VALUES, options=options, destination=destination
    )

    assert response.json()['options'] == options
    assert 'Ada Lovelace' in page_texts(s3_fs.cat('out/ada.pdf'))[0]


def test_a_refused_value_flattens_nothing(client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem):
    destination, options = 's3://store/out/ada.pdf', {'flatten': True}
    response = _fill(
        client, auth_headers, samples.pdf_form(), {'missing': 'x'}, options=options, destination=destination
    )

    assert (response.status_code, response.json()['code']) == (422, 'invalid_form_values')
    assert not s3_fs.exists('out/ada.pdf')


# - - - Output


def test_returns_the_filled_pdf_by_default(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _fill(client, auth_headers, samples.pdf_form(), {'name': 'Ada'}, 'job.pdf')

    assert _values(client, auth_headers, _filled(response))['name'] == 'Ada'
    assert response.headers['content-type'] == 'application/pdf'
    assert 'filename="job-filled.pdf"' in response.headers['content-disposition']
    assert _leftovers(work_dir) == []


def test_json_returns_the_pdf_without_the_values(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _fill(client, auth_headers, samples.pdf_form(), {'name': 'Ada Lovelace'}, 'job.pdf', output='json')

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'source', 'options', 'result'}
    assert body['options'] == {'flatten': False}
    assert (body['source']['name'], body['source']['pageCount']) == ('job.pdf', 2)
    content = base64.b64decode(body['result'].pop('content'))
    assert body['result'] == {
        'name': 'job-filled.pdf',
        'size': len(content),
        'mimeType': 'application/pdf',
        'extension': 'pdf',
        'label': 'pdf',
        'group': 'document',
        'pageCount': 2,
        'encoding': 'base64',
    }
    assert 'Lovelace' not in json.dumps(body)
    assert _values(client, auth_headers, content)['name'] == 'Ada Lovelace'
    assert _leftovers(work_dir) == []


@pytest.mark.parametrize('output', [{}, {'output': 'file'}, {'output': 'json'}], ids=['default', 'file', 'json'])
def test_destination_receives_the_result(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, work_dir: Path, output: dict[str, str]
):
    s3_fs.pipe('docs/job.pdf', samples.pdf_form())
    request = {'source': 's3://store/docs/job.pdf', 'values': {'name': 'Ada'}, 'destination': 's3://store/out/ada.pdf'}
    response = client.post('/v1/fill', headers=auth_headers, json={**request, **output})

    assert response.status_code == 200, response.text
    stored = s3_fs.cat('out/ada.pdf')
    result = response.json()['result']
    assert (result['uri'], result['name'], result['size']) == ('s3://store/out/ada.pdf', 'job-filled.pdf', len(stored))
    assert 'content' not in result
    assert _values(client, auth_headers, stored)['name'] == 'Ada'
    assert _leftovers(work_dir) == []


def test_long_names_keep_their_suffix(client: TestClient, auth_headers: dict[str, str]):
    response = _fill(client, auth_headers, samples.pdf_form(), {}, f'{"x" * 200}.pdf', output='json')

    name = response.json()['result']['name']
    assert name.endswith('x-filled.pdf') and len(name) <= 128


# - - - Refused Values


def test_every_refused_value_is_listed_in_request_order(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, work_dir: Path
):
    refused = {
        'size': 'secret',
        'missing': 'secret',
        'signature': 'secret',
        'applicant': 'secret',
        'country': 'secret',
        'privacy': 'secret',
        'colors': ['red', 'secret'],
    }
    destination = 's3://store/out/ada.pdf'
    response = _fill(client, auth_headers, samples.pdf_form(), {'name': 'Ada', **refused}, destination=destination)

    body = response.json()
    assert (response.status_code, body['code'], body['retryable']) == (422, 'invalid_form_values', False)
    places = [body['detail'].index(f'`{name}`') for name in refused]
    assert places == sorted(places)
    assert '`name`' not in body['detail']
    # form values are often personal data
    assert 'secret' not in response.text
    assert not s3_fs.exists('out/ada.pdf')
    assert _leftovers(work_dir) == []


def test_a_name_that_is_no_valid_text_is_refused(client: TestClient, auth_headers: dict[str, str]):
    response = _fill(client, auth_headers, samples.pdf_form(), {'\ud800': 'x'})

    assert (response.status_code, response.json()['code']) == (422, 'invalid_form_values')


@pytest.mark.parametrize(
    ('name', 'value'),
    [
        ('name', True),
        ('name', ['Ada']),
        ('privacy', 'Yes'),
        ('size', 'Off'),
        ('size', True),
        ('country', 'Italy'),
        ('country', ['IT']),
        ('city', ['Rome']),
        ('colors', 'red'),
        ('submit', 'x'),
    ],
)
def test_a_value_of_another_kind_is_refused(client: TestClient, auth_headers: dict[str, str], name: str, value: Any):
    response = _fill(client, auth_headers, samples.pdf_form(), {name: value})

    assert (response.status_code, response.json()['code']) == (422, 'invalid_form_values')


@pytest.mark.parametrize(
    ('entries', 'value', 'status'),
    [
        ({'MaxLen': 3}, 'Ada', 200),
        ({'MaxLen': 3}, 'Ada L', 422),
        ({'MaxLen': Name.x}, 'Ada L', 200),
        ({}, 'Ada\nLovelace', 422),
        ({}, 'Ada\rLovelace', 422),
        ({'Ff': 1 << 12}, 'Ada\nLovelace', 200),
    ],
    ids=['fits', 'too long', 'malformed limit', 'line feed', 'carriage return', 'multiline'],
)
def test_text_the_field_cannot_hold_is_refused(
    client: TestClient, auth_headers: dict[str, str], entries: dict[str, Any], value: str, status: int
):
    source = edited(samples.pdf_form(), _set('name', **entries))
    response = _fill(client, auth_headers, source, {'name': value}, output='json')

    assert response.status_code == status, response.text
    if status == 422:
        assert response.json()['code'] == 'invalid_form_values'


def test_a_checkbox_that_cannot_show_a_tick_refuses_it(client: TestClient, auth_headers: dict[str, str]):
    source = edited(samples.pdf_form(), _set('privacy', AP=Dictionary()))

    assert _fill(client, auth_headers, source, {'privacy': True}).json()['code'] == 'invalid_form_values'
    assert _fill(client, auth_headers, source, {'privacy': False}).status_code == 200


# - - - Request


def test_limits_of_the_values(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        fields = [document.make_indirect(Dictionary(T=f'f{number}', FT=Name.Tx)) for number in range(1000)]
        document.Root.AcroForm.Fields.extend(fields)

    source = edited(samples.pdf_form(), edit)
    many = {f'f{number}': 'x' for number in range(1000)}

    assert _fill(client, auth_headers, source, many).status_code == 200
    assert _fill(client, auth_headers, source, {'name': 'x' * 10_000}).status_code == 200


@pytest.mark.parametrize(
    'values',
    [
        {f'f{number}': 'x' for number in range(1001)},
        {'name': 'x' * 10_001},
        {'colors': ['x' * 10_001]},
        {'name': None},
        {'privacy': 1},
        {'colors': [True]},
        None,
    ],
    ids=['too many', 'too long', 'too long in a list', 'null', 'number', 'list of booleans', 'no values'],
)
def test_malformed_values_are_rejected(client: TestClient, auth_headers: dict[str, str], values: Any):
    response = _fill(client, auth_headers, samples.pdf_form(), values)

    assert (response.status_code, response.json()['code']) == (422, 'validation_error')


def test_requires_api_key(client: TestClient, app: FastAPI):
    response = _fill(client, {}, samples.pdf_form(), {})

    assert response.status_code == 401
    assert app.state.admission.in_flight == 0


# - - - Refused Sources


@pytest.mark.parametrize(
    ('name', 'content', 'status', 'code'),
    [
        ('form.pdf', lambda: edited(samples.pdf_form(), add_xfa), 422, 'unsupported_form'),
        (
            'form.pdf',
            lambda: edited(samples.pdf_form(), _set('signature', V=Dictionary(Type=Name.Sig))),
            422,
            'unsupported_form',
        ),
        ('form.pdf', samples.pdf, 422, 'unsupported_form'),
        ('form.pdf', lambda: b'%PDF-1.7\n' + b'garbage ' * 40, 422, 'unreadable_file'),
        ('form.pdf', lambda: samples.pdf_bundle(user_password='secret'), 422, 'unreadable_file'),
        ('form.docx', samples.docx, 415, 'unsupported_format'),
    ],
    ids=['xfa', 'signed', 'no form', 'corrupt', 'password', 'office'],
)
def test_sources_that_cannot_be_filled_are_refused(
    client: TestClient,
    auth_headers: dict[str, str],
    work_dir: Path,
    name: str,
    content: Callable[[], bytes],
    status: int,
    code: str,
):
    # the form is refused before its values are
    response = _fill(client, auth_headers, content(), {'missing': 'x'}, name)

    assert (response.status_code, response.json()['code']) == (status, code)
    assert _leftovers(work_dir) == []
