import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem

from test.fixtures import samples

DATA = Path(__file__).parents[1] / 'data'


def _post(client: TestClient, headers: dict[str, str], name: str, content: bytes, options: Any = None, **fields: Any):
    metadata = {'options': {'readMode': 'text', 'blocks': True, **(options or {})}, **fields}
    return client.post(
        '/v1/markdown', headers=headers, data={'metadata': json.dumps(metadata)}, files={'file': (name, content)}
    )


def _blocks(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [block for page in document['children'] for block in page['children']]


def _assert_offsets(body: dict[str, Any]) -> None:
    """Every block points at its own text in the markdown"""
    content = body['result']['content']
    assert body['document']['offset'] == [0, len(content)]
    for block in _blocks(body['document']):
        lower, upper = block['offset']
        text = content[lower:upper]
        if block['type'] == 'header':
            assert text == f'{"#" * max(block["level"], 1)} {block["content"]}'
        elif block['type'] in ('text', 'table'):
            assert text == block['content']
        elif block['type'] == 'code':
            assert block['content'] in text
        else:
            assert text.startswith('![') and text.endswith(']()')


def test_pdf_blocks_have_boxes(client: TestClient, auth_headers: dict[str, str]):
    response = _post(client, auth_headers, 'bill.pdf', (DATA / 'bill_of_lading.pdf').read_bytes())

    body = response.json()
    assert response.status_code == 200, response.text
    document = body['document']
    assert document['type'] == 'document'
    assert [page['index'] for page in document['children']] == [0]
    blocks = _blocks(document)
    assert blocks[0] == {
        'type': 'header',
        'id': blocks[0]['id'],
        'offset': [25, 46],
        'bbox': blocks[0]['bbox'],
        'metadata': {},
        'content': 'Acme BILL OF LADING',
        'level': 1,
    }
    assert {block['type'] for block in blocks} >= {'header', 'text', 'table'}
    assert all(len(block['bbox']) == 4 and 0 <= min(block['bbox']) <= max(block['bbox']) <= 1 for block in blocks)
    _assert_offsets(body)


def test_ids_are_stable_across_requests(client: TestClient, auth_headers: dict[str, str]):
    content = (DATA / 'bill_of_lading.pdf').read_bytes()

    first, second = (_post(client, auth_headers, 'bill.pdf', content).json()['document'] for _ in range(2))

    assert first == second


def test_page_range_keeps_document_indexes(client: TestClient, auth_headers: dict[str, str]):
    pdf = samples.pdf_pages((200, 200), (200, 200), (200, 200))

    body = _post(client, auth_headers, 'three.pdf', pdf, {'pageRange': '2-3'}).json()

    assert [page['index'] for page in body['document']['children']] == [1, 2]
    assert body['result']['content'] == '<!-- Page number: 2 -->\n\n<!-- Page number: 3 -->'


def test_docx_is_one_page_without_index_or_boxes(client: TestClient, auth_headers: dict[str, str]):
    body = _post(client, auth_headers, 'report.docx', samples.docx()).json()

    [page] = body['document']['children']
    # null fields are omitted, as everywhere in the API
    assert 'index' not in page
    assert page['children'] and all('bbox' not in block for block in page['children'])
    _assert_offsets(body)


def test_pptx_pages_are_slides(client: TestClient, auth_headers: dict[str, str]):
    body = _post(client, auth_headers, 'deck.pptx', samples.pptx_slides(2)).json()

    assert body['result']['content'].startswith('<!-- Slide number: 1 -->')
    assert [page['index'] for page in body['document']['children']] == [0, 1]
    _assert_offsets(body)


def test_code_is_one_code_block(client: TestClient, auth_headers: dict[str, str]):
    body = _post(client, auth_headers, 'loader.py', samples.PYTHON).json()

    [block] = _blocks(body['document'])
    assert (block['type'], block['language']) == ('code', 'python')
    assert block['offset'] == [0, len(body['result']['content'])]


def test_chunks_map_to_the_blocks_they_overlap(client: TestClient, auth_headers: dict[str, str]):
    # a paragraph over the budget is split inside its block
    long = ' '.join(f'Sentence number {n} of the long paragraph.' for n in range(40))
    markdown = f'# Title\n\n{long}\n\n## Section\n\nShort closing text.\n'.encode()

    body = _post(client, auth_headers, 'notes.md', markdown, {'chunking': {'maxTokens': 64}}).json()

    blocks = [block['offset'] for block in _blocks(body['document'])]
    spans = [(chunk['start'], chunk['end']) for chunk in body['chunks']]
    assert any(lower < start < upper for start, _ in spans for lower, upper in blocks)
    for start, end in spans:
        assert any(lower < end and start < upper for lower, upper in blocks)
    _assert_offsets(body)


def test_images_are_embedded_only_on_request(client: TestClient, auth_headers: dict[str, str]):
    content = (DATA / 'appalto.pdf').read_bytes()

    omitted = _post(client, auth_headers, 'appalto.pdf', content, {'pageRange': '1'}).json()
    embedded = _post(client, auth_headers, 'appalto.pdf', content, {'pageRange': '1', 'images': 'embed'}).json()

    [image] = [block for block in _blocks(omitted['document']) if block['type'] == 'img']
    assert 'imageUrl' not in image
    [image] = [block for block in _blocks(embedded['document']) if block['type'] == 'img']
    assert image['imageUrl'].startswith('data:image/png;base64,')
    assert embedded['result']['content'] == omitted['result']['content']
    assert 'base64' not in embedded['result']['content']


def test_images_need_blocks(client: TestClient, auth_headers: dict[str, str]):
    body = _post(client, auth_headers, 'notes.md', samples.MARKDOWN, {'blocks': False, 'images': 'embed'}).json()

    assert 'document' not in body
    assert body['options']['images'] == 'embed'


def test_without_blocks_has_no_document(client: TestClient, auth_headers: dict[str, str]):
    assert 'document' not in _post(client, auth_headers, 'notes.md', samples.MARKDOWN, {'blocks': False}).json()


def test_file_output_is_the_json_document(client: TestClient, auth_headers: dict[str, str]):
    response = _post(client, auth_headers, 'notes.md', samples.MARKDOWN, output='file')

    assert response.headers['content-type'].startswith('application/json')
    body = response.json()
    assert body['document']['children'] and body['result']['content'].startswith('# Title')


def test_destination_receives_the_document(
    client: TestClient, auth_headers: dict[str, str], memory_fs: AbstractFileSystem
):
    response = _post(client, auth_headers, 'notes.md', samples.MARKDOWN, destination='memory://mem/out/notes.json')

    body = response.json()
    assert set(body) == {'source', 'options', 'result'}
    stored = json.loads(memory_fs.cat('out/notes.json'))
    assert stored['document']['children'][0]['children'][0]['content'] == 'Title'
