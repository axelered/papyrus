import base64
import threading
import time
import zipfile
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from server.errors import PageOutOfRange, UnreadableFile
from server.services.convert import REGISTRY, ConvertService
from server.types.convert import ConvertFormat
from server.utils.pool import PoolTimeout, ProcessPool
from test.fixtures import samples
from test.fixtures.documents import BINARY, DocumentFactory
from test.services import workers

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.full,
]


@pytest.fixture(scope='module')
async def service(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[ConvertService]:
    async with ConvertService(processes=1, profiles=tmp_path_factory.mktemp('work') / 'profiles') as service:
        yield service


@pytest.fixture
def requests_seen() -> Iterator[tuple[str, list[str]]]:
    """Local HTTP server that records every path LibreOffice asks for"""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}', seen
    server.shutdown()
    server.server_close()


def _entry(path: Path, name: str) -> str:
    with zipfile.ZipFile(path) as archive:
        return archive.read(name).decode('utf-8')


@pytest.mark.parametrize(
    ('key', 'format', 'entry', 'text'),
    [
        ('doc', ConvertFormat.DOCX, 'word/document.xml', 'Revenue grew.'),
        ('ppt', ConvertFormat.PPTX, 'ppt/slides/slide1.xml', 'Roadmap'),
        ('xls', ConvertFormat.XLSX, 'xl/sharedStrings.xml', 'region'),
    ],
)
async def test_converts_legacy_binaries_to_ooxml(
    service: ConvertService,
    legacy: dict[str, Path],
    tmp_path: Path,
    key: str,
    format: ConvertFormat,
    entry: str,
    text: str,
):
    target = tmp_path / f'out.{format}'

    await service.convert(legacy[key], target, format)

    assert text in _entry(target, entry)


async def test_converts_odt_keeping_headings(service: ConvertService, make_document: DocumentFactory, tmp_path: Path):
    target = tmp_path / 'out.docx'

    await service.convert(make_document('report.odt', samples.odt()), target, ConvertFormat.DOCX)

    document = _entry(target, 'word/document.xml')
    assert 'Revenue grew.' in document
    assert 'w:val="Heading1"' in document


async def test_converts_rtf_to_docx(service: ConvertService, make_document: DocumentFactory, tmp_path: Path):
    target = tmp_path / 'out.docx'

    await service.convert(make_document('report.rtf', samples.RTF), target, ConvertFormat.DOCX)

    assert 'Revenue grew.' in _entry(target, 'word/document.xml')


async def test_converts_to_pdf(service: ConvertService, make_document: DocumentFactory, tmp_path: Path):
    target = tmp_path / 'out.pdf'

    await service.convert(make_document('report.odt', samples.odt()), target, ConvertFormat.PDF)

    assert target.read_bytes().startswith(b'%PDF-')


# - - - Public targets (specs/convert.md)


_TEXT_ENTRIES = {
    ConvertFormat.DOCX: 'word/document.xml',
    ConvertFormat.XLSX: 'xl/sharedStrings.xml',
    ConvertFormat.PPTX: 'ppt/slides/slide1.xml',
    ConvertFormat.ODT: 'content.xml',
    ConvertFormat.ODS: 'content.xml',
    ConvertFormat.ODP: 'content.xml',
}


def _text(path: Path, format: ConvertFormat) -> str:
    if format == ConvertFormat.PDF:
        return '\n'.join(_pdf_texts(path))
    if format in _TEXT_ENTRIES:
        return _entry(path, _TEXT_ENTRIES[format])
    return path.read_text(encoding='utf-8-sig')


@pytest.mark.parametrize(
    ('name', 'content', 'format', 'text'),
    [
        ('report.html', samples.HTML, ConvertFormat.DOCX, 'Revenue grew'),
        ('report.html', samples.HTML, ConvertFormat.ODT, 'Revenue grew'),
        ('report.docx', samples.docx(), ConvertFormat.ODT, 'Revenue grew.'),
        ('report.docx', samples.docx(), ConvertFormat.HTML, 'Revenue grew.'),
        ('report.odt', samples.odt(), ConvertFormat.TXT, 'Revenue grew.'),
        ('notes.txt', b'Revenue grew.\n', ConvertFormat.DOCX, 'Revenue grew.'),
        ('data.csv', samples.CSV, ConvertFormat.XLSX, 'alpha'),
        ('data.csv', samples.CSV, ConvertFormat.ODS, 'alpha'),
        ('data.csv', samples.CSV, ConvertFormat.PDF, 'alpha'),
        ('sheet.xlsx', samples.xlsx(), ConvertFormat.CSV, 'region,q1,q2'),
        ('sheet.xlsx', samples.xlsx(), ConvertFormat.HTML, 'region'),
        ('deck.pptx', samples.pptx(), ConvertFormat.ODP, 'Roadmap'),
    ],
)
async def test_converts_to_public_targets(
    service: ConvertService,
    make_document: DocumentFactory,
    tmp_path: Path,
    name: str,
    content: bytes,
    format: ConvertFormat,
    text: str,
):
    target = tmp_path / f'out.{format}'

    await service.convert(make_document(name, content), target, format)

    assert text in _text(target, format)


@pytest.mark.parametrize('name', ['data.csv', 'DATA.CSV'])
async def test_csv_input_opens_as_a_sheet(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path, name: str
):
    """LOK picks the import filter from the extension: cells, not one text paragraph per line"""
    target = tmp_path / 'out.xlsx'

    await service.convert(make_document(name, samples.CSV), target, ConvertFormat.XLSX)

    strings = _entry(target, 'xl/sharedStrings.xml')
    assert '>alpha<' in strings
    assert 'alpha,1,eu' not in strings


async def test_rejects_truncated_legacy_input(
    service: ConvertService, legacy: dict[str, Path], make_document: DocumentFactory, tmp_path: Path
):
    content = legacy['doc'].read_bytes()
    target = tmp_path / 'out.docx'

    with pytest.raises(UnreadableFile):
        await service.convert(make_document('broken.doc', content[: len(content) // 2]), target, ConvertFormat.DOCX)

    assert not target.exists()


async def test_imports_unrecognized_bytes_as_text(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path
):
    """LibreOffice falls back to its text filter; routing only sends magika-detected legacy formats here"""
    target = tmp_path / 'out.docx'

    await service.convert(make_document('random.doc', BINARY), target, ConvertFormat.DOCX)

    assert target.is_file()


async def test_rejects_encrypted_input_without_hanging(
    service: ConvertService, legacy: dict[str, Path], tmp_path: Path
):
    started = time.monotonic()

    with pytest.raises(UnreadableFile):
        await service.convert(legacy['encrypted'], tmp_path / 'out.docx', ConvertFormat.DOCX)

    assert time.monotonic() - started < 10


async def test_rejects_target_without_export_filter(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path
):
    # the API checks pairs first (api/convert.py): a failed export behind it is the content, not the format
    with pytest.raises(UnreadableFile, match='could not be exported as pptx'):
        await service.convert(make_document('sheet.xlsx', samples.xlsx()), tmp_path / 'out.pptx', ConvertFormat.PPTX)


async def test_does_not_fetch_remote_images(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path, requests_seen: tuple[str, list[str]]
):
    base, seen = requests_seen
    source = make_document(
        'linked.odt', samples.odt(samples.ODT_REPORT + samples.odt_linked_image(f'{base}/pixel.png'))
    )

    await service.convert(source, tmp_path / 'out.pdf', ConvertFormat.PDF)
    await service.convert(source, tmp_path / 'out.docx', ConvertFormat.DOCX)

    assert seen == []


@pytest.mark.parametrize(
    ('network', 'registry', 'fetched'),
    [(True, workers.BARE_REGISTRY, True), (False, workers.BARE_REGISTRY, False), (True, REGISTRY, False)],
    ids=['control', 'filter', 'registry'],
)
async def test_each_layer_alone_keeps_linked_images_local(
    make_document: DocumentFactory,
    tmp_path: Path,
    requests_seen: tuple[str, list[str]],
    network: bool,
    registry: str,
    fetched: bool,
):
    """Defense in depth: without the host allowlist, the network filter and the registry keys each block the fetch"""
    base, seen = requests_seen
    source = make_document(
        'linked.odt', samples.odt(samples.ODT_REPORT + samples.odt_linked_image(f'{base}/pixel.png'))
    )
    target = tmp_path / 'out.pdf'

    async with ProcessPool('unguarded', processes=1, timeout=120, network=network) as pool:
        await pool.run(
            workers.convert_without_allowlist, str(source), str(target), str(tmp_path / 'profiles'), registry
        )

    assert target.read_bytes().startswith(b'%PDF-')
    assert bool(seen) is fetched


async def test_link_hardening_keeps_embedded_charts(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path
):
    """`DisableActiveContent` would also drop charts: the bars are dozens of page objects, a dropped chart leaves 2"""
    import pypdfium2 as pdfium

    target = tmp_path / 'chart.pdf'

    await service.convert(make_document('chart.pptx', samples.pptx_chart()), target, ConvertFormat.PDF)

    document = pdfium.PdfDocument(target)
    try:
        assert len(list(document[0].get_objects())) > 20
    finally:
        document.close()


async def test_does_not_embed_local_files(service: ConvertService, make_document: DocumentFactory, tmp_path: Path):
    secret = tmp_path / 'secret.txt'
    secret.write_text('TOPSECRET', encoding='utf-8')
    source = make_document('leak.odt', samples.odt(samples.odt_linked_section(secret.as_uri())))
    target = tmp_path / 'out.docx'

    await service.convert(source, target, ConvertFormat.DOCX)

    assert 'TOPSECRET' not in _entry(target, 'word/document.xml')


def _pdf_image_sizes(path: Path) -> list[tuple[int, int]]:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(path)
    try:
        return [
            item.get_bitmap().to_pil().size
            for index in range(len(document))
            for item in document[index].get_objects()
            if item.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE
        ]
    finally:
        document.close()


@pytest.fixture
def local_image(tmp_path: Path) -> Path:
    """An image outside the workspace of the documents, at a path a document can guess"""
    path = tmp_path / 'private' / 'secret.png'
    path.parent.mkdir()
    path.write_bytes(samples.image('PNG', size=(8, 8)))
    return path


def _html_image(src: str) -> bytes:
    return f'<html><body><p>Report</p><img src="{src}" width="40" height="40"></body></html>'.encode()


def _data_uri(content: bytes, mime_type: str) -> str:
    return f'data:{mime_type};base64,{base64.b64encode(content).decode()}'


@pytest.mark.parametrize(
    ('name', 'build'),
    [
        ('absolute.html', lambda uri: _html_image(uri)),
        # make_document writes into `<tmp_path>/docs`, so this resolves to the `local_image` fixture
        ('relative.html', lambda _: _html_image('../private/secret.png')),
        ('linked.odt', lambda uri: samples.odt(samples.ODT_REPORT + samples.odt_linked_image(uri))),
        ('linked.docx', samples.docx_linked_image),
    ],
)
async def test_does_not_embed_local_linked_images(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path, local_image: Path, name: str, build
):
    """BlockUntrustedRefererLinks: without it each of these PDFs carries the 8x8 image read from disk"""
    target = tmp_path / 'out.pdf'

    await service.convert(make_document(name, build(local_image.as_uri())), target, ConvertFormat.PDF)

    assert _pdf_image_sizes(target) == []


@pytest.mark.xfail(strict=True, reason='SVG import loads <image href> outside the link manager (specs/convert.md)')
async def test_does_not_embed_local_images_referenced_by_svg(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path, local_image: Path
):
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="40" height="40">'
        f'<image xlink:href="{local_image.as_uri()}" width="40" height="40"/></svg>'
    )
    target = tmp_path / 'out.pdf'

    source = make_document('svg.html', _html_image(_data_uri(svg.encode(), 'image/svg+xml')))
    await service.convert(source, target, ConvertFormat.PDF)

    assert _pdf_image_sizes(target) == []


PICTURE = samples.image('PNG', size=(16, 16))
_ODT_PICTURE = (
    '<text:p><draw:frame svg:width="1cm" svg:height="1cm" text:anchor-type="as-char">'
    '<draw:image xlink:href="Pictures/a.png" xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/>'
    '</draw:frame></text:p>'
)


@pytest.mark.parametrize(
    ('name', 'content'),
    [
        ('deck.pptx', samples.pptx_picture(PICTURE)),
        ('report.odt', samples.odt(samples.ODT_REPORT + _ODT_PICTURE, {'a.png': PICTURE})),
        ('page.html', _html_image(_data_uri(PICTURE, 'image/png'))),
    ],
)
async def test_keeps_embedded_images(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path, name: str, content: bytes
):
    """Pictures stored in the document, by package path or data URI, are not links and stay"""
    target = tmp_path / 'out.pdf'

    await service.convert(make_document(name, content), target, ConvertFormat.PDF)

    assert _pdf_image_sizes(target) == [(16, 16)]


async def test_recycles_libreoffice_in_fresh_workers(make_document: DocumentFactory, tmp_path: Path):
    service = ConvertService(processes=1, profiles=tmp_path / 'profiles', max_tasks=1)
    source = make_document('report.odt', samples.odt())
    try:
        for index in range(2):
            await service.convert(source, tmp_path / f'out{index}.docx', ConvertFormat.DOCX)
    finally:
        await service.aclose()

    assert (tmp_path / 'out1.docx').is_file()
    assert not (tmp_path / 'profiles').exists()


async def test_timeout_kills_worker_and_next_worker_converts(make_document: DocumentFactory, tmp_path: Path):
    profiles = tmp_path / 'profiles'
    service = ConvertService(processes=1, profiles=profiles, timeout=0.2)
    source = make_document('report.odt', samples.odt())
    try:
        # a real conversion raced the 0.2s budget and finished in time on CI; the initializer has already
        # started LibreOffice and created the profile, so a sleeping task is killed with the same cleanup
        # todo: kill a worker mid-load deterministically to cover the disabled lock files again
        with pytest.raises(PoolTimeout):
            await service._pool.run(time.sleep, 5)
        service._pool.timeout = 120

        await service.convert(source, tmp_path / 'out.docx', ConvertFormat.DOCX)

        assert (tmp_path / 'out.docx').is_file()
        assert len(list(profiles.iterdir())) == 1
    finally:
        await service.aclose()


# - - - Single page PDF export (specs/render.md)


def _pdf_texts(path: Path) -> list[str]:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(path)
    try:
        return [document[index].get_textpage().get_text_range().strip() for index in range(len(document))]
    finally:
        document.close()


@pytest.mark.parametrize(
    ('name', 'content', 'page', 'text'),
    [
        ('doc.docx', samples.docx_pages(3), 2, 'Page 2'),
        ('deck.pptx', samples.pptx_slides(3), 3, 'Slide 3'),
        ('sheet.xlsx', samples.xlsx(), 1, 'region'),
        ('long.html', samples.LONG_HTML, 2, 'lorem ipsum'),
    ],
)
async def test_exports_only_the_requested_page(
    service: ConvertService,
    make_document: DocumentFactory,
    tmp_path: Path,
    name: str,
    content: bytes,
    page: int,
    text: str,
):
    target = tmp_path / 'page.pdf'

    await service.convert(make_document(name, content), target, ConvertFormat.PDF, page=page)

    texts = _pdf_texts(target)
    assert len(texts) == 1
    assert text in texts[0]


async def test_html_paginates_into_pages(service: ConvertService, make_document: DocumentFactory, tmp_path: Path):
    target = tmp_path / 'long.pdf'

    await service.convert(make_document('long.html', samples.LONG_HTML), target, ConvertFormat.PDF)

    assert len(_pdf_texts(target)) > 1


@pytest.mark.parametrize(
    ('name', 'content'), [('doc.docx', samples.docx_pages(2)), ('deck.pptx', samples.pptx_slides(2))]
)
async def test_page_past_the_end_is_out_of_range(
    service: ConvertService, make_document: DocumentFactory, tmp_path: Path, name: str, content: bytes
):
    with pytest.raises(PageOutOfRange, match='page 9'):
        await service.convert(make_document(name, content), tmp_path / 'o.pdf', ConvertFormat.PDF, page=9)


async def test_page_requires_pdf_target(service: ConvertService, tmp_path: Path):
    with pytest.raises(ValueError, match='pdf'):
        await service.convert(tmp_path / 'a.doc', tmp_path / 'a.docx', ConvertFormat.DOCX, page=1)
