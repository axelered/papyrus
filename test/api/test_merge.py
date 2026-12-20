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

from server.config import Config, LimitsConfig
from server.io.http import Fetched
from test.fixtures import samples
from test.fixtures.pdfs import page_texts


def _pages(*texts: str) -> bytes:
    return samples.pdf_streams(*(samples.pdf_text(text.encode()) for text in texts))


A = _pages('A1', 'A2', 'A3')
B = _pages('B1', 'B2')


@pytest.fixture
def max_file_size() -> int | None:
    return None


@pytest.fixture
def config(config: Config, max_file_size: int | None) -> Config:
    if max_file_size is None:
        return config
    limits = LimitsConfig(tmp_dir=config.limits.tmp_dir, max_file_size=max_file_size)
    return config.model_copy(update={'limits': limits})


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
