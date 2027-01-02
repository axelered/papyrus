"""The sync client against the server under test, relying only on the defaults of a clean server"""

import io
import subprocess
import sys
from pathlib import Path

import pytest
from papyrus_sdk import (
    APIError,
    ChunkingOptions,
    ChunkKind,
    ConvertFormat,
    CutRange,
    Encoding,
    Fit,
    FormatGroup,
    FormFieldBox,
    FormFieldKind,
    FormFieldOption,
    HeaderBlock,
    ImageFormat,
    ImageMode,
    MergeSource,
    OcrOptions,
    Papyrus,
    ReadMode,
    S3Locator,
    TextBlock,
    Tokenizer,
)
from support import BINARY, CSV, HTML, JPEG, PNG, RTF, WEBP, form, pdf

PAGE = (200, 100)


def test_markdown_upload(sdk: Papyrus, tmp_path: Path):
    path = tmp_path / 'report.html'
    path.write_bytes(HTML)

    response = sdk.markdown(path)

    assert response.result.text.startswith('# Report')
    assert (response.result.name, response.result.encoding) == ('report.md', Encoding.UTF8)
    assert (response.source.uri, response.source.name) == ('file://file', 'report.html')
    assert response.source.group is FormatGroup.MARKUP
    assert response.source.title == 'Quarterly'
    assert (response.options.read_mode, response.options.chunking) == (ReadMode.TEXT, None)
    assert response.chunks is None
    assert response.request_id


def test_markdown_chunks(sdk: Papyrus):
    chunking = ChunkingOptions(max_tokens=64, tokenizer=Tokenizer.WORD)

    response = sdk.markdown(b'# Title\n\nSome prose.\n', filename='a.md', chunking=chunking)

    assert response.options.chunking == ChunkingOptions(max_tokens=64, overlap=0, tokenizer=Tokenizer.WORD)
    assert response.chunks and response.chunks[0].kind is ChunkKind.TEXT
    chunk = response.chunks[0]
    assert response.result.text[chunk.start : chunk.end] in chunk.text


def test_markdown_page_range(sdk: Papyrus):
    response = sdk.markdown(pdf(PAGE, PAGE, PAGE), filename='a.pdf', read_mode='text', page_range='3, 2')

    assert response.options.page_range == '2-3'
    assert response.result.text.startswith('<!-- Page number: 2 -->')
    assert '<!-- Page number: 1 -->' not in response.result.text
    assert response.source.page_count == 3


def test_markdown_blocks(sdk: Papyrus):
    response = sdk.markdown(b'# Title\n\nSome *text*\n', filename='a.md', blocks=True)

    assert response.options.blocks is True and response.options.images == ImageMode.OMIT
    document = response.document
    assert document is not None and document.offset == (0, len(response.result.text))
    [page] = document.children
    header, text = page.children
    assert page.index is None
    assert isinstance(header, HeaderBlock) and (header.level, header.content) == (1, 'Title')
    assert isinstance(text, TextBlock) and text.bbox is None
    assert text.offset is not None and response.result.text[text.offset[0] : text.offset[1]] == 'Some *text*'


def test_markdown_blocks_of_pdf_pages(sdk: Papyrus):
    response = sdk.markdown(pdf(PAGE, PAGE, PAGE), filename='a.pdf', read_mode='text', page_range='2-3', blocks=True)

    assert response.document is not None
    assert [page.index for page in response.document.children] == [1, 2]


def test_markdown_without_blocks_has_no_document(sdk: Papyrus):
    assert sdk.markdown(CSV, filename='a.csv').document is None


def test_markdown_page_range_needs_pages(sdk: Papyrus):
    with pytest.raises(APIError) as unsupported:
        sdk.markdown(CSV, filename='a.csv', page_range='1')

    assert (unsupported.value.status, unsupported.value.code) == (422, 'page_range_unsupported')


def test_markdown_through_libreoffice(sdk: Papyrus):
    assert 'Hello from rtf' in sdk.markdown(RTF, filename='a.rtf').result.text


def test_markdown_of_a_non_ascii_name(sdk: Papyrus):
    response = sdk.markdown(CSV, filename='prezzi è.csv')

    assert (response.source.name, response.source.label) == ('prezzi è.csv', 'csv')
    assert (response.result.name, response.options.read_mode) == ('prezzi è.md', ReadMode.TEXT)


def test_markdown_ocr_without_a_backend(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.markdown(pdf(PAGE), filename='scan.pdf', read_mode='ocr')

    assert (error.value.status, error.value.code) == (422, 'ocr_not_configured')


def test_markdown_ocr_backend_reaches_the_server(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.markdown(pdf(PAGE), filename='scan.pdf', ocr=OcrOptions(backend='mistral'))

    assert error.value.code == 'ocr_not_configured'
    assert error.value.detail is not None and "'mistral'" in error.value.detail


def test_every_upload_form_sends_the_same_document(sdk: Papyrus, tmp_path: Path):
    path = tmp_path / 'data.csv'
    path.write_bytes(CSV)
    partly_read = io.BytesIO(CSV)
    partly_read.read(5)
    # a pipe, not a file: no size, no seek; the interpreter is the only program every host has
    copy = 'import shutil, sys; shutil.copyfileobj(open(sys.argv[1], "rb"), sys.stdout.buffer)'
    process = subprocess.Popen([sys.executable, '-c', copy, str(path)], stdout=subprocess.PIPE)

    with path.open('rb') as opened, process:
        responses = [
            sdk.inspect(path),
            sdk.inspect(str(path)),
            sdk.inspect(opened),
            sdk.inspect(CSV, filename='data.csv'),
            sdk.inspect(file=str(path)),
            sdk.inspect(file=path),
            sdk.inspect(file=partly_read, filename='data.csv'),
            sdk.inspect(file=process.stdout, filename='data.csv'),
        ]

    assert {(r.source.name, r.source.size, r.source.label) for r in responses} == {('data.csv', len(CSV), 'csv')}


def test_render(sdk: Papyrus):
    response = sdk.render(pdf(PAGE, PAGE), filename='report.pdf', page=2, width=400, format='webp')

    assert (response.result.name, response.source.page_count) == ('report-2.webp', 2)
    assert (response.options.page, response.options.format, response.options.dpi) == (2, ImageFormat.WEBP, None)
    assert (response.result.width, response.result.height) == (400, 200)
    assert response.result.data.startswith(WEBP) and len(response.result.data) == response.result.size


def test_render_options_left_out_take_the_server_defaults(sdk: Papyrus):
    options = sdk.render(pdf(PAGE)).options

    assert (options.page, options.dpi, options.format) == (1, 150, ImageFormat.PNG)


def test_thumbnail(sdk: Papyrus, tmp_path: Path):
    response = sdk.thumbnail(pdf(PAGE), width=64, height=64, fit=Fit.COVER, format=ImageFormat.JPEG)

    assert response.result.encoding is Encoding.BASE64
    assert response.options.fit is Fit.COVER
    assert (response.result.width, response.result.height) == (64, 64)
    assert response.result.save(tmp_path / 'a.jpg').read_bytes().startswith(JPEG)


def test_thumbnail_through_chromium(sdk: Papyrus):
    assert sdk.thumbnail(HTML, filename='a.html', format='png').result.data.startswith(PNG)


def test_convert(sdk: Papyrus, tmp_path: Path):
    response = sdk.convert(CSV, filename='data.csv', format='xlsx')

    assert (response.result.name, response.result.label, response.result.encoding) == (
        'data.xlsx',
        'xlsx',
        Encoding.BASE64,
    )
    assert response.options.format is ConvertFormat.XLSX
    assert response.source.label == 'csv'
    assert response.result.save(tmp_path / 'data.xlsx').read_bytes().startswith(b'PK')


def test_convert_to_text_is_utf8(sdk: Papyrus):
    response = sdk.convert(HTML, filename='report.html', format=ConvertFormat.TXT)

    assert response.result.encoding is Encoding.UTF8
    assert 'Revenue grew.' in response.result.text


def test_convert_outside_the_family_is_unsupported(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.convert(CSV, filename='data.csv', format='docx')

    assert (error.value.status, error.value.code) == (415, 'unsupported_format')


def test_cut(sdk: Papyrus, tmp_path: Path):
    response = sdk.cut(pdf(PAGE, PAGE, PAGE), filename='bundle.pdf', ranges=['3,1', '2'])

    assert response.source.page_count == 3
    assert [(r.name, r.page_range, r.page_count) for r in response.results] == [
        ('bundle-1_3.pdf', '1,3', 2),
        ('bundle-2.pdf', '2', 1),
    ]
    assert response.results[0].data.startswith(b'%PDF')
    assert response.results[1].save(tmp_path / 'b.pdf').read_bytes() == response.results[1].data


def test_cut_to_an_unknown_connector(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.cut(pdf(PAGE), ranges=[CutRange('1', destination='s3://nope/docs/a.pdf')])

    assert (error.value.status, error.value.code) == (422, 'unknown_connector')


def test_cut_past_the_end(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.cut(pdf(PAGE), ranges=['1-2'])

    assert (error.value.status, error.value.code) == (422, 'page_out_of_range')


def test_merge(sdk: Papyrus, tmp_path: Path):
    path = tmp_path / 'cover.pdf'
    path.write_bytes(pdf(PAGE))

    response = sdk.merge([path, MergeSource(pdf(PAGE, PAGE, PAGE), filename='contract.pdf', page_range='3,1')])

    assert [(s.name, s.page_count, s.page_range) for s in response.sources] == [
        ('cover.pdf', 1, None),
        ('contract.pdf', 3, '1,3'),
    ]
    assert (response.result.name, response.result.page_count) == ('cover-merged.pdf', 3)
    assert response.result.save(tmp_path / 'all.pdf').read_bytes().startswith(b'%PDF')
    assert response.request_id


def test_merge_errors_name_the_document(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.merge([pdf(PAGE), MergeSource(pdf(PAGE), page_range='2')])

    assert (error.value.status, error.value.code) == (422, 'page_out_of_range')
    assert error.value.detail and error.value.detail.startswith('sources[1]: ')


def test_form_fields(sdk: Papyrus):
    response = sdk.form_fields(form(), filename='job.pdf')

    assert (response.source.name, response.source.page_count) == ('job.pdf', 1)
    assert [(field.name, field.kind, field.value) for field in response.form_fields] == [
        ('name', FormFieldKind.TEXT, None),
        ('privacy', FormFieldKind.CHECKBOX, False),
        ('languages', FormFieldKind.MULTI_CHOICE, []),
    ]
    assert response.form_fields[0].boxes == [FormFieldBox(page_index=0, bbox=(0.1, 0.1, 0.6, 0.3))]
    assert response.form_fields[2].options[0] == FormFieldOption(value='en', label='English')
    assert response.request_id


def test_fill(sdk: Papyrus, tmp_path: Path):
    values = {'name': 'Ada Lovelace', 'privacy': True, 'languages': ['en', 'fr']}

    response = sdk.fill(form(), filename='job.pdf', values=values)

    assert (response.result.name, response.options.flatten) == ('job-filled.pdf', False)
    path = response.result.save(tmp_path / 'ada.pdf')
    assert {field.name: field.value for field in sdk.form_fields(path).form_fields} == values


def test_fill_flattened(sdk: Papyrus):
    response = sdk.fill(form(), values={'name': 'Ada Lovelace'}, flatten=True)

    assert response.options.flatten is True
    assert 'Ada Lovelace' in sdk.markdown(response.result.data, filename='ada.pdf', read_mode='text').result.text
    with pytest.raises(APIError) as error:
        sdk.form_fields(response.result.data)
    assert (error.value.status, error.value.code) == (422, 'unsupported_form')


def test_fill_refuses_values_the_form_does_not_take(sdk: Papyrus):
    with pytest.raises(APIError) as error:
        sdk.fill(form(), values={'name': True, 'surname': 'Lovelace'})

    assert (error.value.status, error.value.code) == (422, 'invalid_form_values')
    assert error.value.detail and '`name`' in error.value.detail and '`surname`' in error.value.detail


def test_inspect(sdk: Papyrus):
    response = sdk.inspect(CSV, filename='wrong.pdf')

    assert response.checks.extension_match is False


def test_problems_become_api_errors(sdk: Papyrus):
    with pytest.raises(APIError) as unsupported:
        sdk.markdown(BINARY, filename='a.bin')
    with pytest.raises(APIError) as invalid:
        sdk.render(pdf(PAGE), page=0)
    with pytest.raises(APIError) as out_of_range:
        sdk.render(pdf(PAGE), page=9)
    with pytest.raises(APIError) as unknown:
        sdk.markdown(source='s3://nope/bucket/a.pdf')
    with pytest.raises(APIError) as forbidden:
        sdk.markdown(S3Locator(type='s3', connector='nope', bucket='bucket', key='a.pdf'))

    assert (unsupported.value.status, unsupported.value.code) == (415, 'unsupported_format')
    assert unsupported.value.detail and unsupported.value.request_id
    assert (invalid.value.code, invalid.value.errors[0].loc) == ('validation_error', ['options', 'page'])
    assert (out_of_range.value.status, out_of_range.value.code) == (422, 'page_out_of_range')
    assert unknown.value.code == 'unknown_connector'
    assert (forbidden.value.status, forbidden.value.code) == (403, 'location_forbidden')


@pytest.mark.parametrize('operation', ['markdown', 'screenshot'])
def test_private_addresses_are_refused(sdk: Papyrus, operation: str):
    with pytest.raises(APIError) as error:
        getattr(sdk, operation)('http://127.0.0.1:8000/')

    assert (error.value.status, error.value.code) == (403, 'source_forbidden')


def test_source_never_reads_the_disk(sdk: Papyrus, tmp_path: Path):
    secret = tmp_path / 'secret.txt'
    secret.write_text('token')

    for uri in (str(secret), secret.as_uri(), 'file://file'):
        with pytest.raises(APIError) as error:
            sdk.markdown(source=uri)
        assert error.value.code == 'unsupported_uri'


def test_wrong_key_is_unauthorized(server: tuple[str, str]):
    with pytest.raises(APIError) as error, Papyrus(server[0], f'{server[1]}x') as client:
        client.inspect(CSV)

    assert (error.value.status, error.value.code) == (401, 'unauthorized')


def test_probes(sdk: Papyrus):
    assert sdk.health().status == 'ok'
    assert sdk.ready() is True
