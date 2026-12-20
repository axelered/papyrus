import base64
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from httpx import Response

from server.config import Config, LimitsConfig
from test.fixtures import samples

BUNDLE = samples.pdf_bundle()
# a broken page and no page count: qpdf opens the file, then fails on its page tree
DAMAGED = BUNDLE.replace(b'/Count 3', b'/Cxunt 3').replace(b'/Properties <', b'/Proper[ies <', 1)


@pytest.fixture
def max_file_size() -> int | None:
    return None


@pytest.fixture
def config(config: Config, max_file_size: int | None) -> Config:
    if max_file_size is None:
        return config
    limits = LimitsConfig(tmp_dir=config.limits.tmp_dir, max_file_size=max_file_size)
    return config.model_copy(update={'limits': limits})


def _split(
    client: TestClient,
    headers: dict[str, str],
    *ranges: str,
    content: bytes = BUNDLE,
    name: str = 'bundle.pdf',
    **metadata: Any,
) -> Response:
    data = {'ranges': [{'pageRange': value} for value in ranges], **metadata}
    return client.post(
        '/v1/split', files={'file': (name, content)}, data={'metadata': json.dumps(data)}, headers=headers
    )


def _one(client: TestClient, headers: dict[str, str], page_range: str, content: bytes = BUNDLE) -> bytes:
    """The only Result of a split"""
    return next(iter(_unzip(_split(client, headers, page_range, content=content)).values()))


def _unzip(response: Response) -> dict[str, bytes]:
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert len(set(archive.namelist())) == len(archive.namelist())
        return {name: archive.read(name) for name in archive.namelist()}


def _texts(content: bytes) -> list[str]:
    document = pdfium.PdfDocument(content)
    return [page.get_textpage().get_text_range().strip() for page in document]


def _everything(content: bytes) -> bytes:
    """Every object and decompressed stream of a PDF, to look for data no viewer shows"""
    with pikepdf.open(io.BytesIO(content)) as document:
        streams = [item.read_bytes() for item in document.objects if isinstance(item, pikepdf.Stream)]
        return b'\n'.join([*(repr(item).encode() for item in document.objects), *streams])


def _leftovers(work_dir: Path) -> list[Path]:
    return [path for path in work_dir.iterdir() if path.name.startswith('req-')] if work_dir.exists() else []


# - - - Output


def test_returns_a_zip_in_request_order(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _split(client, auth_headers, '2-3', '3, 1')

    assert response.headers['content-type'] == 'application/zip'
    assert 'filename="bundle.zip"' in response.headers['content-disposition']
    files = _unzip(response)
    assert list(files) == ['bundle-2-3.pdf', 'bundle-1_3.pdf']
    assert [_texts(content) for content in files.values()] == [
        ['Page text 2', 'Page text 3'],
        ['Page text 1', 'Page text 3'],
    ]
    assert _leftovers(work_dir) == []


def test_a_single_range_is_a_zip_too(client: TestClient, auth_headers: dict[str, str]):
    response = _split(client, auth_headers, '1')

    assert response.headers['content-type'] == 'application/zip'
    assert list(_unzip(response)) == ['bundle-1.pdf']


def test_json_lists_one_result_per_range(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _split(client, auth_headers, '3,1-2', '2', output='json')

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'source', 'options', 'results'}
    assert (body['source']['name'], body['source']['label'], body['source']['pageCount']) == ('bundle.pdf', 'pdf', 3)
    assert body['options'] == {}
    facts = [(r['name'], r['pageRange'], r['pageCount'], r['label'], r['encoding']) for r in body['results']]
    assert facts == [
        ('bundle-1-3.pdf', '1-3', 3, 'pdf', 'base64'),
        ('bundle-2.pdf', '2', 1, 'pdf', 'base64'),
    ]
    contents = [base64.b64decode(result['content']) for result in body['results']]
    assert [len(content) for content in contents] == [result['size'] for result in body['results']]
    assert _texts(contents[1]) == ['Page text 2']
    assert _leftovers(work_dir) == []


def test_repeated_ranges_get_their_own_file(client: TestClient, auth_headers: dict[str, str]):
    files = _unzip(_split(client, auth_headers, '1', '1', '1-2', '1'))

    assert list(files) == ['bundle-1.pdf', 'bundle-1 (2).pdf', 'bundle-1-2.pdf', 'bundle-1 (3).pdf']
    assert [len(_texts(content)) for content in files.values()] == [1, 1, 2, 1]


def test_long_names_stay_unique(client: TestClient, auth_headers: dict[str, str]):
    files = _unzip(_split(client, auth_headers, '1', '2', '2', name=f'{"x" * 200}.pdf'))

    assert [_texts(content) for content in files.values()] == [['Page text 1'], ['Page text 2'], ['Page text 2']]
    assert all(name.endswith('.pdf') and len(name) <= 128 for name in files)


def test_names_of_long_ranges_end_at_a_whole_page(client: TestClient, auth_headers: dict[str, str]):
    ranges = ','.join(str(page) for page in range(101, 140, 2))
    files = _unzip(_split(client, auth_headers, ranges, content=samples.pdf_pages(*[(200, 200)] * 140)))

    assert list(files) == ['bundle-101_103_105_107_109_111_113_115_117_119_121_123.pdf']


# - - - What Survives


def test_fields_stay_fillable(client: TestClient, auth_headers: dict[str, str]):
    with pikepdf.open(io.BytesIO(_one(client, auth_headers, '2-3'))) as result:
        fields = {str(field.T): str(field.V) for field in result.Root.AcroForm.Fields}
        widgets = [a for page in result.pages for a in page.Annots if a.Subtype == pikepdf.Name.Widget]

    assert fields == {'field2': 'value 2', 'field3': 'value 3'}
    assert len(widgets) == 2


def test_form_spanning_pages_is_copied_once(client: TestClient, auth_headers: dict[str, str]):
    content = _one(client, auth_headers, '1-3', content=samples.pdf_shared_form())

    with pikepdf.open(io.BytesIO(content)) as result:
        form = result.Root.AcroForm
        assert [str(field.T) for field in form.Fields] == ['group', 'total']
        group, total = form.Fields
        assert [(str(field.T), str(field.V)) for field in group.Kids] == [
            ('line1', 'value 1'),
            ('line2', 'value 2'),
            ('line3', 'value 3'),
        ]
        # one value behind the widget of every page, so filling one fills all
        assert (str(total.V), len(total.Kids)) == ('sum', 3)
        for number, page in enumerate(result.pages):
            assert [a.objgen for a in page.Annots] == [group.Kids[number].objgen, total.Kids[number].objgen]
            assert all(a.P.objgen == page.obj.objgen for a in page.Annots)
        assert str(form.DA) == '/Helv 12 Tf 0 g'
        # a second copy of every value, which would go stale and cover excluded pages too
        assert '/XFA' not in form


def test_annotations_and_layers_are_kept(client: TestClient, auth_headers: dict[str, str]):
    with pikepdf.open(io.BytesIO(_one(client, auth_headers, '2'))) as result:
        annotations = result.pages[0].Annots
        comments = [str(a.Contents) for a in annotations if a.Subtype == pikepdf.Name.Text]
        layers = result.Root.OCProperties
        assert [str(layer.Name) for layer in layers.OCGs] == ['Layer 2']
        # still hidden, as in the source
        assert [str(layer.Name) for layer in layers.D.OFF] == ['Layer 2']

    assert comments == ['comment 2']


def test_bookmarks_follow_their_page(client: TestClient, auth_headers: dict[str, str]):
    with pikepdf.open(io.BytesIO(_one(client, auth_headers, '1,3'))) as result, result.open_outline() as outline:
        assert [item.title for item in outline.root] == ['Bookmark 1', 'Bookmark 3']


def test_excluded_pages_leave_nothing_behind(client: TestClient, auth_headers: dict[str, str]):
    content = _everything(_one(client, auth_headers, '2'))

    assert b'Page text 2' in content and b'value 2' in content
    for leak in (b'Page text 1', b'value 1', b'comment 1', b'Bookmark 1', b'Page text 3', b'value 3'):
        assert leak not in content


def test_document_properties_are_dropped(client: TestClient, auth_headers: dict[str, str]):
    with pikepdf.open(io.BytesIO(_one(client, auth_headers, '1-3'))) as result:
        assert '/Title' not in result.docinfo
        assert '/Metadata' not in result.Root


def test_open_restrictions_are_dropped(client: TestClient, auth_headers: dict[str, str]):
    content = _one(client, auth_headers, '1', content=samples.pdf_bundle(restricted=True))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert not result.is_encrypted
    assert _texts(content) == ['Page text 1']


# - - - Errors


def test_page_past_the_end_fails_the_request(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    response = _split(client, auth_headers, '1', '2-4')

    assert (response.status_code, response.json()['code']) == (422, 'page_out_of_range')
    assert _leftovers(work_dir) == []


@pytest.mark.parametrize(
    ('name', 'content', 'status', 'code'),
    [
        ('broken.pdf', BUNDLE[:200], 422, 'unreadable_file'),
        ('damaged.pdf', DAMAGED, 422, 'unreadable_file'),
        ('locked.pdf', samples.pdf_bundle(user_password='secret'), 422, 'unreadable_file'),
        ('report.docx', samples.docx(), 415, 'unsupported_format'),
        ('photo.png', samples.image('PNG'), 415, 'unsupported_format'),
    ],
    ids=['corrupt', 'damaged page tree', 'password', 'office', 'image'],
)
def test_sources_that_cannot_be_split(
    client: TestClient, auth_headers: dict[str, str], name: str, content: bytes, status: int, code: str
):
    response = _split(client, auth_headers, '1', name=name, content=content)

    assert (response.status_code, response.json()['code']) == (status, code)


@pytest.mark.parametrize(
    'ranges',
    [
        [],
        [{'pageRange': '1'}] * 101,
        [{'pageRange': '0'}],
        [{'pageRange': '3-1'}],
        [{'pageRange': ''}],
        [{}],
        [{'pageRange': '1', 'pages': '2'}],
        ['1'],
    ],
    ids=['none', 'too many', 'page zero', 'descending', 'empty', 'missing', 'unknown field', 'bare string'],
)
def test_invalid_ranges(client: TestClient, auth_headers: dict[str, str], ranges: list[Any]):
    response = _split(client, auth_headers, ranges=ranges)

    body = response.json()
    assert (response.status_code, body['code']) == (422, 'validation_error')
    assert body['errors'][0]['loc'][0] == 'ranges'


def test_a_hundred_ranges_are_accepted(client: TestClient, auth_headers: dict[str, str]):
    assert len(_unzip(_split(client, auth_headers, *['1'] * 100))) == 100


def test_takes_no_top_level_destination(client: TestClient, auth_headers: dict[str, str]):
    response = _split(client, auth_headers, '1', destination='s3://store/out/a.pdf')

    assert (response.status_code, response.json()['code']) == (422, 'validation_error')


@pytest.mark.parametrize('max_file_size', [len(BUNDLE)])
def test_results_over_twice_the_file_size_limit(client: TestClient, auth_headers: dict[str, str], work_dir: Path):
    assert _split(client, auth_headers, '1').status_code == 200

    response = _split(client, auth_headers, *['1-3'] * 10)

    body = response.json()
    assert (response.status_code, body['code'], body['retryable']) == (413, 'result_too_large', False)
    assert _leftovers(work_dir) == []
