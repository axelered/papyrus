import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem

from server.types.convert import ConvertFormat
from test.fixtures import samples
from test.fixtures.browser import FakeBrowser

PDF = samples.pdf_pages((595, 842))


class FakeConvert:
    """Stands in for LibreOffice on the host: writes a PDF, or text for text targets"""

    def __init__(self):
        self.calls: list[tuple[str, ConvertFormat]] = []

    async def convert(self, source: Path, target: Path, format: ConvertFormat, page: int | None = None) -> None:
        self.calls.append((source.suffix, format))
        target.write_bytes(PDF if format == ConvertFormat.PDF else b'Revenue grew.\n')

    def close(self) -> None:
        pass


@pytest.fixture
def fake(client: TestClient) -> FakeConvert:
    fake = FakeConvert()
    client.app.state.services.convert = fake
    return fake


def _upload(client: TestClient, headers: dict[str, str], name: str, content: bytes, metadata: dict):
    return client.post(
        '/v1/convert', files={'file': (name, content)}, data={'metadata': json.dumps(metadata)}, headers=headers
    )


def test_defaults_to_the_converted_file(client: TestClient, auth_headers: dict[str, str], fake: FakeConvert):
    response = _upload(client, auth_headers, 'report.docx', samples.docx(), {'options': {'format': 'pdf'}})

    assert response.status_code == 200, response.text
    assert response.headers['content-type'] == 'application/pdf'
    assert 'filename="report.pdf"' in response.headers['content-disposition']
    assert response.content == PDF
    assert fake.calls == [('.docx', ConvertFormat.PDF)]


def test_json_carries_binary_targets_as_base64(client: TestClient, auth_headers: dict[str, str], fake: FakeConvert):
    response = _upload(
        client, auth_headers, 'report.docx', samples.docx(), {'output': 'json', 'options': {'format': 'pdf'}}
    )

    body = response.json()
    assert body['options'] == {'format': 'pdf'}
    assert (body['source']['label'], body['source']['name']) == ('docx', 'report.docx')
    result = body['result']
    assert (result['name'], result['mimeType'], result['label'], result['encoding']) == (
        'report.pdf',
        'application/pdf',
        'pdf',
        'base64',
    )
    assert base64.b64decode(result['content']) == PDF


def test_json_carries_text_targets_as_utf8(client: TestClient, auth_headers: dict[str, str], fake: FakeConvert):
    response = _upload(
        client, auth_headers, 'report.docx', samples.docx(), {'output': 'json', 'options': {'format': 'txt'}}
    )

    result = response.json()['result']
    assert (result['encoding'], result['content'], result['mimeType']) == ('utf-8', 'Revenue grew.\n', 'text/plain')


def test_destination_returns_light_envelope(
    client: TestClient, auth_headers: dict[str, str], fake: FakeConvert, s3_fs: AbstractFileSystem
):
    s3_fs.pipe('docs/report.docx', samples.docx())

    response = client.post(
        '/v1/convert',
        json={
            'source': 's3://store/docs/report.docx',
            'destination': 's3://store/out/report.pdf',
            'options': {'format': 'pdf'},
        },
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    result = response.json()['result']
    assert result['uri'] == 's3://store/out/report.pdf'
    assert 'content' not in result
    assert s3_fs.cat('out/report.pdf') == PDF


@pytest.mark.parametrize(
    ('name', 'content', 'format', 'suffix'),
    [
        ('report.html', samples.HTML, ConvertFormat.DOCX, '.html'),
        ('report.rtf', samples.RTF, ConvertFormat.PDF, '.rtf'),
        ('notes.txt', b'Revenue grew in every region this quarter.\n', ConvertFormat.ODT, '.txt'),
        ('data.csv', samples.CSV, ConvertFormat.XLSX, '.csv'),
        ('sheet.xlsx', samples.xlsx(), ConvertFormat.CSV, '.xlsx'),
        ('sheet.xlsx', samples.xlsx(), ConvertFormat.HTML, '.xlsx'),
        ('deck.pptx', samples.pptx(), ConvertFormat.ODP, '.pptx'),
    ],
)
def test_converts_within_the_family(
    client: TestClient,
    auth_headers: dict[str, str],
    fake: FakeConvert,
    name: str,
    content: bytes,
    format: ConvertFormat,
    suffix: str,
):
    response = _upload(client, auth_headers, name, content, {'options': {'format': format}})

    assert response.status_code == 200, response.text
    assert fake.calls == [(suffix, format)]


@pytest.mark.parametrize(
    ('name', 'content', 'format', 'detail'),
    [
        ('report.docx', samples.docx(), 'docx', 'already docx'),
        ('deck.pptx', samples.pptx(), 'docx', 'pptx cannot be converted to docx'),
        ('report.docx', samples.docx(), 'csv', 'docx cannot be converted to csv'),
        ('report.pdf', PDF, 'docx', 'not supported for conversion'),
        ('photo.png', samples.image('PNG'), 'pdf', 'not supported for conversion'),
        ('notes.md', samples.MARKDOWN, 'docx', 'not supported for conversion'),
    ],
)
def test_rejects_pairs_outside_the_matrix(
    client: TestClient,
    auth_headers: dict[str, str],
    fake: FakeConvert,
    name: str,
    content: bytes,
    format: str,
    detail: str,
):
    response = _upload(client, auth_headers, name, content, {'options': {'format': format}})

    body = response.json()
    assert (response.status_code, body['code']) == (415, 'unsupported_format')
    assert detail in body['detail']
    assert fake.calls == []


@pytest.mark.parametrize('metadata', [{'options': {'format': 'doc'}}, {'options': {}}, {}])
def test_requires_a_known_target(client: TestClient, auth_headers: dict[str, str], fake: FakeConvert, metadata: dict):
    response = _upload(client, auth_headers, 'report.docx', samples.docx(), metadata)

    assert response.status_code == 422, response.text
    assert fake.calls == []


def test_html_to_pdf_is_printed_by_the_browser(client: TestClient, auth_headers: dict[str, str], fake: FakeConvert):
    browser = client.app.state.services.browser = FakeBrowser()

    response = _upload(client, auth_headers, 'page.html', samples.HTML, {'options': {'format': 'pdf'}})

    assert response.status_code == 200, response.text
    assert 'filename="page.pdf"' in response.headers['content-disposition']
    assert response.content.startswith(b'%PDF')
    assert browser.prints == [('http://document.invalid/page.html', samples.HTML)]
    assert fake.calls == []


# - - - End to end with LibreOffice and Chromium


@pytest.mark.full
def test_converts_real_documents(client: TestClient, auth_headers: dict[str, str]):
    response = _upload(client, auth_headers, 'data.csv', samples.CSV, {'output': 'json', 'options': {'format': 'html'}})

    assert response.status_code == 200, response.text
    result = response.json()['result']
    assert (result['name'], result['encoding']) == ('data.html', 'utf-8')
    assert 'alpha' in result['content']


@pytest.mark.full
def test_converts_real_html_to_pdf(client: TestClient, auth_headers: dict[str, str]):
    import pypdfium2 as pdfium

    html = (
        b'<!DOCTYPE html><html><head><title>Quarterly</title></head><body style="background:#c00"><p id="out"></p>'
        b'<script>document.getElementById("out").textContent = "SCRIPT-MARKER"</script></body></html>'
    )

    response = _upload(client, auth_headers, 'page.html', html, {'options': {'format': 'pdf'}})

    assert response.status_code == 200, response.text
    document = pdfium.PdfDocument(response.content)
    page = document[0]
    text = page.get_textpage().get_text_range()
    assert page.get_size() == pytest.approx(samples.A4, abs=1)
    assert 'SCRIPT-MARKER' in text
    # no print header: the <title> would show there
    assert 'Quarterly' not in text
    image = page.render(scale=0.5).to_pil().convert('RGB')
    red, green, blue = image.getpixel((image.width // 2, image.height // 2))
    assert red > 150 and green < 80 and blue < 80
