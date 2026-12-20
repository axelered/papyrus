import base64
import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem
from httpx import Response

from server.config import Config, LimitsConfig, LocationsConfig
from test.fixtures import samples

BUNDLE = samples.pdf_bundle()
# a broken page and no page count: qpdf opens the file, then fails on its page tree
DAMAGED = BUNDLE.replace(b'/Count 3', b'/Cxunt 3').replace(b'/Properties <', b'/Proper[ies <', 1)


@pytest.fixture
def max_file_size() -> int | None:
    return None


@pytest.fixture
def locations() -> LocationsConfig:
    return LocationsConfig()


@pytest.fixture
def config(config: Config, max_file_size: int | None, locations: LocationsConfig) -> Config:
    config = config.model_copy(update={'locations': locations})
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


def _edited(content: bytes, edit: Callable[[pikepdf.Pdf], None]) -> bytes:
    buffer = io.BytesIO()
    with pikepdf.open(io.BytesIO(content)) as document:
        edit(document)
        document.save(buffer)
    return buffer.getvalue()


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


# - - - Destinations


@pytest.mark.parametrize('output', [{}, {'output': 'file'}, {'output': 'json'}], ids=['default', 'file', 'json'])
def test_destinations_receive_every_result(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, work_dir: Path, output: dict[str, str]
):
    ranges = [
        {'pageRange': '2-3', 'destination': 's3://store/out/last.pdf'},
        {'pageRange': '1', 'destination': 's3://store/docs/first.pdf'},
    ]
    response = _split(client, auth_headers, ranges=ranges, **output)

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {'source', 'options', 'results'}
    assert (body['source']['pageCount'], body['options']) == (3, {})
    stored = [s3_fs.cat('out/last.pdf'), s3_fs.cat('docs/first.pdf')]
    facts = {'mimeType': 'application/pdf', 'extension': 'pdf', 'label': 'pdf', 'group': 'document'}
    assert body['results'] == [
        {
            'uri': 's3://store/out/last.pdf',
            'name': 'bundle-2-3.pdf',
            'size': len(stored[0]),
            'pageCount': 2,
            'pageRange': '2-3',
            **facts,
        },
        {
            'uri': 's3://store/docs/first.pdf',
            'name': 'bundle-1.pdf',
            'size': len(stored[1]),
            'pageCount': 1,
            'pageRange': '1',
            **facts,
        },
    ]
    assert [_texts(content) for content in stored] == [['Page text 2', 'Page text 3'], ['Page text 1']]
    assert s3_fs.info('out/last.pdf')['ContentType'] == 'application/pdf'
    assert _leftovers(work_dir) == []


@pytest.mark.parametrize('locations', [LocationsConfig(objects=True)])
def test_destination_objects_keep_their_secrets(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, s3_endpoint: str
):
    inline = {'type': 's3', 'endpoint': s3_endpoint, 'region': 'eu-central-1', 'bucket': 'out', 'key': 'a.pdf'}
    inline |= {'accessKeyId': 'inline-id', 'secretAccessKey': 'inline-secret'}
    signed = s3_fs.url('out/b.pdf', expires=60, client_method='put_object')
    ranges = [
        {'pageRange': '1', 'destination': inline},
        {'pageRange': '2', 'destination': {'type': 's3presigned', 'url': signed}},
    ]
    response = _split(client, auth_headers, ranges=ranges)

    assert response.status_code == 200, response.text
    uris = [result['uri'] for result in response.json()['results']]
    assert uris == [f'{s3_endpoint}/out/a.pdf', signed.split('?')[0]]
    for secret in ('inline-id', 'inline-secret', 'Signature'):
        assert secret not in response.text
    assert [_texts(s3_fs.cat(path)) for path in ('out/a.pdf', 'out/b.pdf')] == [['Page text 1'], ['Page text 2']]


def test_destination_on_some_ranges_only(client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem):
    ranges = [{'pageRange': '1', 'destination': 's3://store/out/a.pdf'}, {'pageRange': '2'}]
    response = _split(client, auth_headers, ranges=ranges)

    body = response.json()
    assert (response.status_code, body['code']) == (422, 'validation_error')
    assert body['errors'][0]['loc'] == ['ranges']
    assert s3_fs.ls('out') == []


@pytest.mark.parametrize(
    ('destination', 'status', 'code'),
    [
        ('s3://unknown/out/b.pdf', 422, 'unknown_connector'),
        ('https://example.com/b.pdf', 403, 'location_forbidden'),
        ('s3://store/out', 422, 'unsupported_uri'),
        ('', 422, 'unsupported_uri'),
    ],
    ids=['unknown connector', 'url', 'no key', 'empty'],
)
def test_invalid_destination_fails_before_the_source_is_read(
    client: TestClient,
    auth_headers: dict[str, str],
    s3_fs: AbstractFileSystem,
    destination: str,
    status: int,
    code: str,
):
    ranges = [
        {'pageRange': '1', 'destination': 's3://store/out/a.pdf'},
        {'pageRange': '2', 'destination': destination},
    ]
    # a source that would fail on its own
    response = _split(client, auth_headers, ranges=ranges, content=BUNDLE[:200])

    assert (response.status_code, response.json()['code']) == (status, code)
    assert s3_fs.ls('out') == []


def test_page_past_the_end_uploads_nothing(client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem):
    ranges = [
        {'pageRange': '1', 'destination': 's3://store/out/a.pdf'},
        {'pageRange': '2-4', 'destination': 's3://store/out/b.pdf'},
    ]
    response = _split(client, auth_headers, ranges=ranges)

    assert (response.status_code, response.json()['code']) == (422, 'page_out_of_range')
    assert s3_fs.ls('out') == []


def test_failed_upload_stops_the_split(
    client: TestClient, auth_headers: dict[str, str], s3_fs: AbstractFileSystem, work_dir: Path
):
    ranges = [
        {'pageRange': '1', 'destination': 's3://store/out/a.pdf'},
        {'pageRange': '2', 'destination': 's3://store/missing/b.pdf'},
        {'pageRange': '3', 'destination': 's3://store/out/c.pdf'},
    ]
    response = _split(client, auth_headers, ranges=ranges)

    assert (response.status_code, response.json()['code']) == (502, 'destination_failed')
    assert 's3://store/missing/b.pdf' in response.json()['detail']
    assert s3_fs.ls('out', detail=False) == ['out/a.pdf']
    assert _leftovers(work_dir) == []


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


def test_fields_of_excluded_pages_are_dropped_from_their_group(client: TestClient, auth_headers: dict[str, str]):
    content = _one(client, auth_headers, '2', content=samples.pdf_shared_form())

    with pikepdf.open(io.BytesIO(content)) as result:
        group, total = result.Root.AcroForm.Fields
        assert [(str(field.T), str(field.V)) for field in group.Kids] == [('line2', 'value 2')]
        # one field shown on every page: its value is on this page too
        assert (str(total.T), str(total.V), len(total.Kids)) == ('total', 'sum', 1)
        assert [a.objgen for a in result.pages[0].Annots] == [group.Kids[0].objgen, total.Kids[0].objgen]
    everything = _everything(content)
    for leak in (b'line1', b'value 1', b'line3', b'value 3'):
        assert leak not in everything


def test_each_range_keeps_its_own_fields(client: TestClient, auth_headers: dict[str, str]):
    files = _unzip(_split(client, auth_headers, '1', '1-3', '3', content=samples.pdf_shared_form()))

    names = []
    for content in files.values():
        with pikepdf.open(io.BytesIO(content)) as result:
            names.append([str(field.T) for field in result.Root.AcroForm.Fields[0].Kids])
    assert names == [['line1'], ['line1', 'line2', 'line3'], ['line3']]


def test_fields_shown_on_no_page_are_dropped(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        group = document.Root.AcroForm.Fields[0]
        hidden = pikepdf.Dictionary(FT=pikepdf.Name.Tx, T='hidden', V='unseen value', Parent=group)
        group.Kids.append(document.make_indirect(hidden))

    content = _everything(_one(client, auth_headers, '2', content=_edited(samples.pdf_shared_form(), edit)))

    assert b'value 2' in content
    assert b'unseen value' not in content


def test_widgets_without_a_form_leave_nothing_behind(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        del document.Root.AcroForm

    content = _everything(_one(client, auth_headers, '2', content=_edited(samples.pdf_shared_form(), edit)))

    assert b'value 2' in content
    assert b'value 1' not in content and b'value 3' not in content


def test_actions_do_not_carry_excluded_fields(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        fields = document.Root.AcroForm.Fields
        # a reset button names the fields it clears by reference
        fields[1].A = pikepdf.Dictionary(S=pikepdf.Name.ResetForm, Fields=pikepdf.Array([fields[0], fields[1]]))

    content = _everything(_one(client, auth_headers, '2', content=_edited(BUNDLE, edit)))

    assert b'value 2' in content
    assert b'value 1' not in content


@pytest.mark.parametrize(('page', 'selected'), [('2', '/choice2'), ('1', '/Off')], ids=['copied', 'excluded'])
def test_radio_group_does_not_tell_a_choice_of_an_excluded_page(
    client: TestClient, auth_headers: dict[str, str], page: str, selected: str
):
    content = _one(client, auth_headers, page, content=samples.pdf_radio_group())

    with pikepdf.open(io.BytesIO(content)) as result:
        group = result.Root.AcroForm.Fields[0]
        assert (str(group.V), len(group.Kids)) == (selected, 1)
        assert str(group.Kids[0].AS) == selected
    assert (b'choice2' in _everything(content)) == (page == '2')


def test_actions_do_not_carry_fields_typed_by_their_group(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        group = document.Root.AcroForm.Fields[0]
        first, second = group.Kids[0], group.Kids[1]
        group.FT = pikepdf.Name.Tx
        field = document.make_indirect(pikepdf.Dictionary(T='line1', V='value 1', Parent=group, Kids=[first]))
        for key in ('/FT', '/T', '/V'):
            del first[key]
        first.Parent = group.Kids[0] = field
        second.A = pikepdf.Dictionary(S=pikepdf.Name.ResetForm, Fields=pikepdf.Array([field]))

    content = _everything(_one(client, auth_headers, '2', content=_edited(samples.pdf_shared_form(), edit)))

    assert b'value 2' in content
    assert b'line1' not in content and b'value 1' not in content


def test_resources_named_like_a_field_key_are_kept(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        resources = document.pages[0].Resources
        resources.Font = document.make_indirect(pikepdf.Dictionary(F1=resources.Font.F1, FT=resources.Font.F1))

    with pikepdf.open(io.BytesIO(_one(client, auth_headers, '1', content=_edited(BUNDLE, edit)))) as result:
        assert set(result.pages[0].Resources.Font.keys()) == {'/F1', '/FT'}


def test_signature_does_not_carry_the_source_document(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        document.Root.StructTreeRoot = document.make_indirect(pikepdf.Dictionary(ActualText='spoken text'))
        field = document.Root.AcroForm.Fields[1]
        reference = pikepdf.Dictionary(Type=pikepdf.Name.SigRef, Data=document.Root)
        field.FT = pikepdf.Name.Sig
        field.V = pikepdf.Dictionary(Type=pikepdf.Name.Sig, Name='Signer', Reference=pikepdf.Array([reference]))

    content = _everything(_one(client, auth_headers, '2', content=_edited(BUNDLE, edit)))

    assert b'Signer' in content
    for leak in (b'spoken text', b'Page text 1', b'value 1'):
        assert leak not in content


@pytest.mark.parametrize('as_text', [False, True], ids=['name', 'text'])
def test_radio_group_drops_excluded_value_and_default(client: TestClient, auth_headers: dict[str, str], as_text: bool):
    def edit(document: pikepdf.Pdf) -> None:
        group = document.Root.AcroForm.Fields[0]
        group.V = group.DV = pikepdf.String('choice2') if as_text else pikepdf.Name.choice2

    source = _edited(samples.pdf_radio_group(), edit)

    assert b'choice2' not in _everything(_one(client, auth_headers, '1', content=source))
    with pikepdf.open(io.BytesIO(_one(client, auth_headers, '2', content=source))) as result:
        group = result.Root.AcroForm.Fields[0]
        assert [str(group[key]).lstrip('/') for key in ('/V', '/DV')] == ['choice2', 'choice2']


def test_checkbox_without_appearance_keeps_its_value(client: TestClient, auth_headers: dict[str, str]):
    def edit(document: pikepdf.Pdf) -> None:
        box = document.Root.AcroForm.Fields[0]
        box.Ff, box.V = 0, pikepdf.Name.Yes
        for widget in box.Kids:
            del widget.AP
            widget.AS = pikepdf.Name.Yes

    content = _one(client, auth_headers, '1', content=_edited(samples.pdf_radio_group(), edit))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert str(result.Root.AcroForm.Fields[0].V) == '/Yes'


@pytest.mark.parametrize(('page', 'selected'), [('2', '/choice2'), ('1', '/Off')], ids=['copied', 'excluded'])
def test_nested_radio_group_keeps_a_copied_choice(
    client: TestClient, auth_headers: dict[str, str], page: str, selected: str
):
    def edit(document: pikepdf.Pdf) -> None:
        group = document.Root.AcroForm.Fields[0]
        for index, widget in enumerate(list(group.Kids)):
            widget.Parent = group.Kids[index] = document.make_indirect(
                pikepdf.Dictionary(Parent=group, Kids=pikepdf.Array([widget]))
            )

    content = _one(client, auth_headers, page, content=_edited(samples.pdf_radio_group(), edit))

    with pikepdf.open(io.BytesIO(content)) as result:
        assert str(result.Root.AcroForm.Fields[0].V) == selected


def test_radio_choices_with_the_same_name_do_not_tell_the_excluded_one(
    client: TestClient, auth_headers: dict[str, str]
):
    def edit(document: pikepdf.Pdf) -> None:
        group = document.Root.AcroForm.Fields[0]
        group.V = pikepdf.Name.Yes
        for number, widget in enumerate(group.Kids, 1):
            widget.AP.N = pikepdf.Dictionary(Yes=widget.AP.N[f'/choice{number}'], Off=widget.AP.N.Off)
            widget.AS = pikepdf.Name.Yes if number == 2 else pikepdf.Name.Off

    source = _edited(samples.pdf_radio_group(), edit)

    for page, selected in (('1', '/Off'), ('2', '/Yes')):
        with pikepdf.open(io.BytesIO(_one(client, auth_headers, page, content=source))) as result:
            assert str(result.Root.AcroForm.Fields[0].V) == selected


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
