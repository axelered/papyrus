import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

from server.blocks.block import CodeBlock, HeaderBlock, ImageBlock, TableBlock, TextBlock
from server.ocr.base import OcrRejected, OcrThrottled, OcrTimeout, OcrTransient
from server.ocr.mistral import MistralAdapter
from test.fixtures.ocr import Handler, markdown, mock_client

pytestmark = pytest.mark.anyio


def _adapter(handler: Handler, **options: Any) -> MistralAdapter:
    return MistralAdapter('mistral-ocr-latest', 'secret', http_client=mock_client(handler), **options)


CORNERS = dict.fromkeys(('top_left_x', 'top_left_y', 'bottom_right_x', 'bottom_right_y'), 1)


def _answer(markdown: str, *images: dict[str, Any], blocks: list[dict[str, Any]] | None = None) -> httpx2.Response:
    page = {
        'index': 0,
        'markdown': markdown,
        'images': [{**CORNERS, **image} for image in images],
        'dimensions': {'dpi': 200, 'height': 1000, 'width': 500},
        'blocks': blocks,
    }
    return _pages(page)


def _block(type: str, content: str, box: tuple[int, int, int, int] = (50, 100, 250, 200), **fields: Any) -> dict:
    corners = dict(zip(('top_left_x', 'top_left_y', 'bottom_right_x', 'bottom_right_y'), box, strict=True))
    return {'type': type, 'content': content, **corners, **fields}


def _pages(*pages: dict[str, Any]) -> httpx2.Response:
    body = {'pages': pages, 'model': 'mistral-ocr-latest', 'usage_info': {'pages_processed': len(pages)}}
    return httpx2.Response(200, json=body)


@pytest.mark.parametrize(
    ('options', 'url'),
    [
        ({}, 'https://api.mistral.ai/v1/ocr'),
        ({'url': 'https://ocr.axelered.com'}, 'https://ocr.axelered.com/v1/ocr'),
    ],
)
async def test_sends_the_image(page_image: Path, options: dict[str, str], url: str):
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return _answer('# Title')

    assert markdown(await _adapter(handler, **options).read(page_image)) == '# Title'

    body = json.loads(requests[0].content)
    assert str(requests[0].url) == url
    assert requests[0].headers['authorization'] == 'Bearer secret'
    assert body['model'] == 'mistral-ocr-latest'
    assert body['document']['type'] == 'image_url'
    assert body['document']['image_url'].startswith('data:image/jpeg;base64,/9j/')
    assert (body['include_image_base64'], body['include_blocks']) == (False, True)


async def test_asks_for_images_only_when_embedded(page_image: Path):
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return _answer('')

    await _adapter(handler).read(page_image, images=True)

    assert bodies[0]['include_image_base64'] is True


async def test_maps_native_blocks(page_image: Path):
    blocks = [
        _block('title', '## Section'),
        _block('text', 'Some text', (-10, 0, 600, 100)),
        _block('text', '  '),
        _block('table', '| a |\n|---|\n| 1 |'),
        _block('code', '```py\nx = 1\n```'),
        _block('image', '![img-0.jpeg](img-0.jpeg)', image_id='img-0.jpeg'),
        _block('footer', 'Page 1 of 2'),
        _block('marginalia', 'unknown kind with text'),
        {'type': 'shape', 'points': []},
    ]
    image = {'id': 'img-0.jpeg', 'image_base64': 'data:image/jpeg;base64,AA', 'image_annotation': 'A chart'}

    page = await _adapter(lambda _: _answer('ignored', image, blocks=blocks)).read(page_image, images=True)

    header, text, table, code, picture, footer, unknown = page.children
    assert isinstance(header, HeaderBlock) and (header.level, header.content) == (2, 'Section')
    assert header.bbox == (0.1, 0.1, 0.5, 0.2)
    assert isinstance(text, TextBlock) and text.bbox == (0, 0, 1, 0.1)
    assert isinstance(table, TableBlock) and table.content == '| a |\n|---|\n| 1 |'
    assert isinstance(code, CodeBlock) and (code.language, code.content) == ('py', 'x = 1\n')
    assert isinstance(picture, ImageBlock)
    assert (picture.image_url, picture.annotation) == ('data:image/jpeg;base64,AA', 'A chart')
    assert footer.content == 'Page 1 of 2'
    assert type(unknown) is TextBlock and unknown.content == 'unknown kind with text'


async def test_without_blocks_parses_the_markdown(page_image: Path):
    content = '# Title\n\n![img-0.jpeg](img-0.jpeg)\n\ntext ![logo](https://axelered.com/logo.png)'
    image = {'id': 'img-0.jpeg', 'image_base64': 'AA'}

    page = await _adapter(lambda _: _answer(content, image)).read(page_image, images=True)

    assert markdown(page) == '# Title\n\n![]()\n\ntext ![logo](https://axelered.com/logo.png)'
    assert page.children[1].image_url == 'data:image/jpeg;base64,AA'
    assert all(block.bbox is None for block in page.children)


async def test_blank_page_is_empty(page_image: Path):
    assert (await _adapter(lambda _: _answer('')).read(page_image)).children == []


@pytest.mark.parametrize(
    ('response', 'error'),
    [
        (_pages(), OcrTransient),
        (httpx2.Response(200, json={'unexpected': True}), OcrTransient),
        (httpx2.Response(401, json={'message': 'bad key'}), OcrRejected),
        (httpx2.Response(422, json={'detail': []}), OcrRejected),
        (httpx2.Response(500, text='busy'), OcrTransient),
        (httpx2.Response(429, headers={'retry-after': '3'}), OcrThrottled),
    ],
)
async def test_maps_failures_without_sdk_retries(page_image: Path, response: httpx2.Response, error: type[Exception]):
    calls = 0

    def handler(_: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return response

    with pytest.raises(error) as raised:
        await _adapter(handler).read(page_image)

    assert calls == 1
    assert raised.value.__cause__ is None
    assert 'bad' not in str(raised.value) and 'busy' not in str(raised.value)
    assert getattr(raised.value, 'retry_after', 3.0) == 3.0


@pytest.mark.parametrize(
    ('failure', 'error'), [(httpx2.ConnectError('refused'), OcrTransient), (httpx2.ReadTimeout('slow'), OcrTimeout)]
)
async def test_maps_network_failures(page_image: Path, failure: Exception, error: type[Exception]):
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise failure

    with pytest.raises(error):
        await _adapter(handler).read(page_image)
