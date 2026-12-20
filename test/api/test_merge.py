import base64
import io
import json
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem
from httpx import Response

from server.io.http import Fetched
from test.fixtures import samples
from test.fixtures.pdfs import edited, everything, page_texts


def _pages(*texts: str) -> bytes:
    return samples.pdf_streams(*(samples.pdf_text(text.encode()) for text in texts))


A = _pages('A1', 'A2', 'A3')
B = _pages('B1', 'B2')


def _merge(
    client: TestClient,
    headers: dict[str, str],
    sources: list[Any],
    files: dict[str, tuple[str, bytes]] | None = None,
    **metadata: Any,
) -> Response:
    """Multipart with `files`, else JSON; a string in `sources` is a whole Source"""
    items = [{'source': item} if isinstance(item, str) else item for item in sources]
    data = {'sources': items, **metadata}
    if files is None:
        return client.post('/v1/merge', json=data, headers=headers)
    return client.post('/v1/merge', files=files, data={'metadata': json.dumps(data)}, headers=headers)


def _merged(response: Response) -> bytes:
    assert response.status_code == 200, response.text
    return response.content


def _leftovers(work_dir: Path) -> list[Path]:
    return list(work_dir.iterdir()) if work_dir.exists() else []


UPLOADS = {'a': ('first.pdf', A), 'b': ('second.pdf', B)}


# - - - Output


def test_returns_one_pdf_by_default(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _merge(client, auth_headers, ['file://b', 'file://a'], UPLOADS)

    assert page_texts(_merged(response)) == ['B1', 'B2', 'A1', 'A2', 'A3']
    assert response.headers['content-type'] == 'application/pdf'
    assert 'filename="second-merged.pdf"' in response.headers['content-disposition']
    assert _leftovers(work_dir) == []


def test_json_lists_the_sources_in_order(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    sources = ['file://a', {'source': 'file://b', 'pageRange': '2, 1'}, {'source': 'file://a', 'pageRange': '3'}]
    response = _merge(client, auth_headers, sources, UPLOADS, output='json')

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'sources', 'options', 'result'}
    assert body['options'] == {}
    assert [(s['uri'], s['name'], s['label'], s['pageCount'], s.get('pageRange')) for s in body['sources']] == [
        ('file://a', 'first.pdf', 'pdf', 3, None),
        ('file://b', 'second.pdf', 'pdf', 2, '1-2'),
        ('file://a', 'first.pdf', 'pdf', 3, '3'),
    ]
    result = body['result']
    content = base64.b64decode(result.pop('content'))
    assert result == {
        'name': 'first-merged.pdf',
        'size': len(content),
        'mimeType': 'application/pdf',
        'extension': 'pdf',
        'label': 'pdf',
        'group': 'document',
        'pageCount': 6,
        'encoding': 'base64',
    }
    assert page_texts(content) == ['A1', 'A2', 'A3', 'B1', 'B2', 'A3']
    assert _leftovers(work_dir) == []


@pytest.mark.parametrize('output', [{}, {'output': 'file'}, {'output': 'json'}], ids=['default', 'file', 'json'])
def test_destination_receives_the_result(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, work_dir: Path, output: dict[str, str]
):
    s3_fs.pipe({'docs/a.pdf': A, 'docs/b.pdf': B})
    sources = ['s3://store/docs/a.pdf', 's3://store/docs/b.pdf']
    response = _merge(client, auth_headers, sources, destination='s3://store/out/all.pdf', **output)

    assert response.status_code == 200, response.text
    body = response.json()
    stored = s3_fs.cat('out/all.pdf')
    assert page_texts(stored) == ['A1', 'A2', 'A3', 'B1', 'B2']
    assert [source['uri'] for source in body['sources']] == sources
    assert body['result'] == {
        'uri': 's3://store/out/all.pdf',
        'name': 'a-merged.pdf',
        'size': len(stored),
        'mimeType': 'application/pdf',
        'extension': 'pdf',
        'label': 'pdf',
        'group': 'document',
        'pageCount': 5,
    }
    assert _leftovers(work_dir) == []


def test_long_names_keep_their_suffix(client: TestClient, auth_headers: dict[str, str]):
    response = _merge(client, auth_headers, ['file://a'], {'a': (f'{"x" * 200}.pdf', A)}, output='json')

    name = response.json()['result']['name']
    assert name.endswith('x-merged.pdf') and len(name) <= 128


# - - - Sources


def test_one_part_listed_twice(client: TestClient, auth_headers: dict[str, str]):
    # detection renames the file to .pdf, the second Source must still find it
    files = {'a': ('scan.bin', A)}
    sources = [{'source': 'file://a', 'pageRange': '3'}, {'source': 'file://a', 'pageRange': '1'}]

    assert page_texts(_merged(_merge(client, auth_headers, sources, files))) == ['A3', 'A1']


def test_uploads_mix_with_remote_sources(client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem):
    async def fetch(url: str, workspace) -> Fetched:
        path = workspace.new_file('web.pdf')
        path.write_bytes(_pages('W1'))
        return Fetched(path, url, 200)

    client.app.state.http.fetch = fetch
    s3_fs.pipe('docs/b.pdf', B)
    sources = ['https://example.com/web.pdf', 'file://a', 's3://store/docs/b.pdf']
    response = _merge(client, auth_headers, sources, UPLOADS, output='json')

    assert response.status_code == 200, response.text
    body = response.json()
    assert page_texts(base64.b64decode(body['result']['content'])) == ['W1', 'A1', 'A2', 'A3', 'B1', 'B2']
    assert [source.get('fetch') for source in body['sources']] == [
        {'url': 'https://example.com/web.pdf', 'status': 200},
        None,
        None,
    ]


def test_a_part_named_file_is_an_ordinary_part(client: TestClient, auth_headers: dict[str, str]):
    files = {'file': ('a.pdf', A), 'b': ('b.pdf', B)}

    assert page_texts(_merged(_merge(client, auth_headers, ['file://b', 'file://file'], files))) == [
        'B1',
        'B2',
        'A1',
        'A2',
        'A3',
    ]


def test_there_is_no_default_part(client: TestClient, auth_headers: dict[str, str]):
    response = client.post('/v1/merge', files={'file': ('a.pdf', A)}, headers=auth_headers)

    body = response.json()
    assert (response.status_code, body['code']) == (422, 'validation_error')
    assert [error['loc'] for error in body['errors']] == [['sources']]


def test_fifty_sources_are_accepted(client: TestClient, auth_headers: dict[str, str]):
    files = {f'part{number}': (f'{number}.pdf', _pages(f'P{number}')) for number in range(50)}
    content = _merged(_merge(client, auth_headers, [f'file://{name}' for name in files], files))

    assert page_texts(content) == [f'P{number}' for number in range(50)]


def test_more_than_fifty_parts_are_refused(client: TestClient, auth_headers: dict[str, str]):
    files = {f'part{number}': (f'{number}.pdf', A) for number in range(51)}

    response = _merge(client, auth_headers, ['file://part0'], files)

    assert (response.status_code, response.json()['code']) == (400, 'bad_request')


# - - - What Survives


def test_bookmarks_lead_to_the_merged_pages(client: TestClient, auth_headers: dict[str, str]):
    files = {'a': ('a.pdf', A), 'c': ('c.pdf', samples.pdf_bundle())}
    content = _merged(_merge(client, auth_headers, ['file://a', {'source': 'file://c', 'pageRange': '2-3'}], files))

    with pikepdf.open(io.BytesIO(content)) as result, result.open_outline() as outline:
        pages = [page.objgen for page in result.pages]
        targets = [(item.title, pages.index(item.destination[0].objgen)) for item in outline.root]
    assert targets == [('Bookmark 2', 3), ('Bookmark 3', 4)]


def test_properties_and_restrictions_are_dropped(client: TestClient, auth_headers: dict[str, str]):
    files = {'a': ('a.pdf', samples.pdf_bundle(restricted=True)), 'b': ('b.pdf', B)}
    content = _merged(_merge(client, auth_headers, ['file://a', 'file://b'], files))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert not result.is_encrypted
        assert '/Title' not in result.docinfo
    assert page_texts(content)[3:] == ['B1', 'B2']


# - - - Forms


def _two(client: TestClient, headers: dict[str, str], first: bytes, second: bytes, *ranges: str) -> bytes:
    sources = [{'source': 'file://a'}, {'source': 'file://b'}]
    for item, value in zip(sources, ranges, strict=False):
        item['pageRange'] = value
    return _merged(_merge(client, headers, sources, {'a': ('a.pdf', first), 'b': ('b.pdf', second)}))


def _filled(text: str) -> bytes:
    """A one page PDF with `field1` filled with `text`"""

    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.Fields[0].V = text

    return edited(samples.pdf_bundle(pages=1), edit)


def test_fields_with_the_same_name_keep_their_values(client: TestClient, auth_headers: dict[str, str]):
    content = _two(client, auth_headers, _filled('first'), _filled('second'))

    with pikepdf.open(io.BytesIO(content)) as result:
        fields = result.Root.AcroForm.Fields
        assert [(str(field.T), str(field.V)) for field in fields] == [('field1', 'first'), ('field1+1', 'second')]
        # the field of the form is the one shown on the page, so filling it changes the page
        assert [field.objgen for field in fields] == [page.Annots[0].objgen for page in result.pages]


def test_renamed_fields_avoid_every_name_in_use(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.Fields[1].T = 'field1+1'

    taken = edited(samples.pdf_bundle(pages=2), edit)
    content = _two(client, auth_headers, samples.pdf_bundle(pages=1), taken)

    with pikepdf.open(io.BytesIO(content)) as result:
        # `field1+1` is free when the second Source starts, but one of its own fields has it
        assert [str(field.T) for field in result.Root.AcroForm.Fields] == ['field1', 'field1+2', 'field1+1']


def test_a_source_listed_twice_gets_its_own_fields(client: TestClient, auth_headers: dict[str, str]):
    content = _merged(
        _merge(
            client,
            auth_headers,
            [{'source': 'file://a', 'pageRange': '2'}, {'source': 'file://a', 'pageRange': '1'}],
            {'a': ('a.pdf', samples.pdf_shared_form())},
        )
    )

    with pikepdf.open(io.BytesIO(content)) as result:
        fields = result.Root.AcroForm.Fields
        assert [str(field.T) for field in fields] == ['group', 'total', 'group+1', 'total+1']
        assert [[str(kid.T) for kid in fields[index].Kids] for index in (0, 2)] == [['line2'], ['line1']]


def test_field_shown_on_several_pages_stays_one_field(client: TestClient, auth_headers: dict[str, str]):
    content = _two(client, auth_headers, B, samples.pdf_shared_form())

    with pikepdf.open(io.BytesIO(content)) as result:
        group, total = result.Root.AcroForm.Fields
        assert (str(group.T), str(total.T)) == ('group', 'total')
        assert [kid.P.objgen for kid in total.Kids] == [page.objgen for page in list(result.pages)[2:]]


def test_values_of_excluded_pages_are_not_in_the_result(client: TestClient, auth_headers: dict[str, str]):
    shared = samples.pdf_shared_form()
    content = everything(_two(client, auth_headers, shared, samples.pdf_bundle(), '2', '3'))

    assert b'value 2' in content and b'value 3' in content
    for leak in (b'value 1', b'line1', b'line3', b'field1', b'field2'):
        assert leak not in content


def _styled(font: str, appearance: str, alignment: int | None = None) -> bytes:
    """A one page PDF whose form calls `font` /F1 and styles its fields with `appearance`"""

    def edit(document: pikepdf.Pdf) -> None:
        form = document.Root.AcroForm
        base = pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name(font))
        form.DR = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=document.make_indirect(base)))
        form.DA = appearance
        if alignment is not None:
            form.Q = alignment

    return edited(samples.pdf_bundle(pages=1), edit)


def _style(result: pikepdf.Pdf, index: int) -> tuple[str, str, int]:
    """Font, rest of the default appearance and alignment a viewer uses to fill the field of a page"""
    form = result.Root.AcroForm
    field = form.Fields[index]
    name, rest = str(field.get('/DA', form.get('/DA'))).split(' ', 1)
    return str(form.DR.Font[name].BaseFont), rest, int(field.get('/Q', form.get('/Q', 0)))


def test_each_source_keeps_its_text_style(client: TestClient, auth_headers: dict[str, str]):
    first, second = _styled('/Helvetica', '/F1 12 Tf 0 g'), _styled('/Courier', '/F1 9 Tf 1 g', alignment=2)

    for sources, expected in (
        ((first, second), [('/Helvetica', '12 Tf 0 g', 0), ('/Courier', '9 Tf 1 g', 2)]),
        ((second, first), [('/Courier', '9 Tf 1 g', 2), ('/Helvetica', '12 Tf 0 g', 0)]),
    ):
        with pikepdf.open(io.BytesIO(_two(client, auth_headers, *sources))) as result:
            assert [_style(result, index) for index in (0, 1)] == expected


def test_fields_with_their_own_style_follow_a_renamed_font(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.Fields[0].DA = '0.5 g /F1 7 Tf'

    second = edited(_styled('/Courier', '/F1 9 Tf 1 g'), edit)
    content = _two(client, auth_headers, _styled('/Helvetica', '/F1 12 Tf 0 g'), second)

    with pikepdf.open(io.BytesIO(content)) as result:
        form = result.Root.AcroForm
        gray, _, font, size, _ = str(form.Fields[1].DA).split()
        assert (gray, size, str(form.DR.Font[font].BaseFont)) == ('0.5', '7', '/Courier')


def test_fonts_with_escaped_names_keep_their_style(client: TestClient, auth_headers: dict[str, str]):
    def named(font: str) -> bytes:
        def edit(document: pikepdf.Pdf) -> None:
            form = document.Root.AcroForm
            form.DR.Font = pikepdf.Dictionary({'/Arial Bold': form.DR.Font.F1})
            form.DA = '/Arial#20Bold 9 Tf 0 g'

        return edited(_styled(font, '/F1 9 Tf 0 g'), edit)

    content = _two(client, auth_headers, named('/Helvetica'), named('/Courier'))

    with pikepdf.open(io.BytesIO(content)) as result:
        form = result.Root.AcroForm
        names = [str(field.DA).split(' ', 1)[0].replace('#20', ' ') for field in form.Fields]
        assert [str(form.DR.Font[name].BaseFont) for name in names] == ['/Helvetica', '/Courier']
        # a space ends a name, so it must stay escaped
        assert all(str(field.DA).split(' ')[1] == '9' for field in form.Fields)


def test_fields_under_a_nameless_parent_are_renamed_too(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        form = document.Root.AcroForm
        child = form.Fields[0]
        parent = document.make_indirect(pikepdf.Dictionary(Kids=pikepdf.Array([child])))
        child.Parent = parent
        form.Fields = pikepdf.Array([parent])

    nameless = edited(_filled('second'), edit)
    content = _two(client, auth_headers, _filled('first'), nameless)

    with pikepdf.open(io.BytesIO(content)) as result:
        first, parent = result.Root.AcroForm.Fields
        assert [(str(f.T), str(f.V)) for f in (first, parent.Kids[0])] == [('field1', 'first'), ('field1+1', 'second')]


def test_fields_sharing_a_name_in_one_source_still_share_it(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.Fields[1].T = 'field1'

    content = _two(client, auth_headers, _filled('first'), edited(samples.pdf_bundle(pages=2), edit))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert [str(field.T) for field in result.Root.AcroForm.Fields] == ['field1', 'field1+1', 'field1+1']


def test_form_comes_from_any_source(client: TestClient, auth_headers: dict[str, str]):
    for sources in ((B, _filled('kept')), (_filled('kept'), B)):
        with pikepdf.open(io.BytesIO(_two(client, auth_headers, *sources))) as result:
            assert [str(field.V) for field in result.Root.AcroForm.Fields] == ['kept']
    with pikepdf.open(io.BytesIO(_two(client, auth_headers, B, A))) as result:
        assert '/AcroForm' not in result.Root


def test_viewers_are_asked_to_draw_values_when_a_source_does(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.AcroForm.NeedAppearances = True

    content = _two(client, auth_headers, _filled('first'), edited(_filled('second'), edit))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert result.Root.AcroForm.NeedAppearances


# - - - Errors


@pytest.mark.parametrize(
    ('source', 'content', 'status', 'code'),
    [
        ({'source': 'file://b'}, B[:200], 422, 'unreadable_file'),
        ({'source': 'file://b'}, samples.pdf_bundle(user_password='secret'), 422, 'unreadable_file'),
        ({'source': 'file://b'}, samples.docx(), 415, 'unsupported_format'),
        ({'source': 'file://b', 'pageRange': '2-3'}, B, 422, 'page_out_of_range'),
        ({'source': 'file://missing'}, B, 422, 'validation_error'),
        ({'source': 's3://unknown/docs/b.pdf'}, B, 422, 'unknown_connector'),
        ({'source': 's3://store/docs/b.pdf'}, B, 404, 'source_not_found'),
    ],
    ids=['corrupt', 'password', 'office', 'past the end', 'missing part', 'unknown connector', 'not found'],
)
def test_errors_name_the_source(
    client: TestClient,
    auth_headers: dict[str, str],
    s3_fs: AbstractFileSystem,
    work_dir: Path,
    source: dict[str, str],
    content: bytes,
    status: int,
    code: str,
):
    files = {'a': ('a.pdf', A), 'b': ('b.pdf', content)}
    response = _merge(client, auth_headers, ['file://a', source], files, destination='s3://store/out/all.pdf')

    body = response.json()
    assert (response.status_code, body['code']) == (status, code)
    assert body['detail'].startswith('sources[1]: ')
    assert s3_fs.ls('out') == []
    assert _leftovers(work_dir) == []


def test_shared_link_returning_a_web_page_names_the_source(client: TestClient, auth_headers: dict[str, str]):
    async def fetch(url: str, workspace) -> Fetched:
        path = workspace.new_file('view')
        path.write_bytes(b'<html><head><title>Sign in</title></head><body><form>Sign in</form></body></html>')
        return Fetched(path, url, 200, 'google-drive')

    client.app.state.http.fetch = fetch
    response = _merge(client, auth_headers, ['https://drive.google.com/file/d/1AbC/view'])

    assert (response.status_code, response.json()['code']) == (403, 'source_forbidden')
    assert response.json()['detail'].startswith('sources[0]: google-drive')


def test_json_body_cannot_reference_parts(client: TestClient, auth_headers: dict[str, str]):
    response = _merge(client, auth_headers, ['https://example.com/a.pdf', 'file://a'])

    body = response.json()
    assert (response.status_code, body['code']) == (422, 'unsupported_uri')
    assert body['detail'].startswith('sources[1]: ')


@pytest.mark.parametrize(
    ('data', 'loc'),
    [
        ({'sources': []}, ['sources']),
        ({'sources': [{'source': 'file://a'}] * 51}, ['sources']),
        ({'sources': ['file://a']}, ['sources', 0]),
        ({'sources': [{'pageRange': '1'}]}, ['sources', 0, 'source']),
        ({'sources': [{'source': 'file://a', 'pageRange': '3-1'}]}, ['sources', 0, 'pageRange']),
        ({'sources': [{'source': 'file://a', 'pages': '1'}]}, ['sources', 0, 'pages']),
        ({'sources': [{'source': 'file://a'}], 'source': 'file://a'}, ['source']),
    ],
    ids=['none', 'too many', 'bare string', 'no source', 'descending', 'unknown field', 'source too'],
)
def test_invalid_requests(client: TestClient, auth_headers: dict[str, str], data: dict[str, Any], loc: list[Any]):
    response = client.post(
        '/v1/merge', files={'a': ('a.pdf', A)}, data={'metadata': json.dumps(data)}, headers=auth_headers
    )

    body = response.json()
    assert (response.status_code, body['code']) == (422, 'validation_error')
    assert body['errors'][0]['loc'] == loc


@pytest.mark.parametrize('max_file_size', [2 * len(A)])
def test_sources_over_the_file_size_limit_in_total(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, work_dir: Path
):
    s3_fs.pipe('docs/a.pdf', A)
    uri = 's3://store/docs/a.pdf'
    assert _merge(client, auth_headers, [uri] * 2).status_code == 200

    # the last Source does not exist: the total stops the request before it is fetched
    response = _merge(client, auth_headers, [uri] * 3 + ['s3://store/docs/missing.pdf'])

    assert (response.status_code, response.json()['code']) == (413, 'source_too_large')
    assert 'in total' in response.json()['detail']
    assert _leftovers(work_dir) == []


@pytest.mark.parametrize('max_file_size', [2 * len(A)])
def test_upload_over_the_file_size_limit(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    files = {'a': ('a.pdf', A), 'b': ('b.pdf', A * 3)}

    response = _merge(client, auth_headers, ['file://a', 'file://b'], files)

    assert (response.status_code, response.json()['code']) == (413, 'payload_too_large')
    assert _leftovers(work_dir) == []
