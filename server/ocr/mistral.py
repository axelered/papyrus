import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx2
from mistralai.client import Mistral
from mistralai.client.errors import MistralError, NoResponseError, ResponseValidationError
from mistralai.client.models import (
    OCRCodeBlock,
    OCRImageBlock,
    OCRImageObject,
    OCRPageObject,
    OCRTableBlock,
    OCRTextBlock,
    OCRTitleBlock,
    UnknownBlock,
)
from pydantic import ValidationError

from server.blocks.bbox import BoundingBox
from server.blocks.block import CodeBlock, DataBlock, HeaderBlock, ImageBlock, PageBlock, TableBlock, TextBlock
from server.blocks.markdown import markdown_to_page
from server.ocr.base import OcrAdapter, OcrTimeout, OcrTransient, data_url, status_error

logger = logging.getLogger('papyrus.ocr')


class MistralAdapter(OcrAdapter):
    """Mistral OCR; the SDK does not retry unless given a retry config"""

    name = 'mistral'

    # the API gives no truncation signal: a very dense page comes back cut or empty with 200 (adr/ocr.md)

    def __init__(self, model: str, api_key: str, url: str | None = None, http_client: httpx2.AsyncClient | None = None):
        self._model = model
        self._client = Mistral(api_key=api_key, server_url=url, async_client=http_client)

    async def read(self, image: Path, images: bool = False) -> PageBlock:
        try:
            response = await self._client.ocr.process_async(
                model=self._model,
                document={'type': 'image_url', 'image_url': await data_url(image)},
                include_image_base64=images,
                include_blocks=True,
            )
        except ResponseValidationError:
            raise OcrTransient('the OCR backend answer cannot be read') from None
        except MistralError as e:
            raise status_error(e.status_code, e.headers) from None
        except httpx2.TimeoutException:
            raise OcrTimeout('the OCR backend timed out') from None
        except (httpx2.HTTPError, NoResponseError) as e:
            raise OcrTransient(f'the OCR backend failed ({type(e).__name__})') from None
        if not response.pages:
            raise OcrTransient('the OCR backend answer has no pages')
        return _page(response.pages[0])

    async def aclose(self) -> None:
        await self._client.__aexit__(None, None, None)


def _page(page: OCRPageObject) -> PageBlock:
    """Native blocks; models without blocks fall back to the page markdown"""
    images = {image.id: image for image in page.images}
    if not page.blocks:
        return _fallback(page.markdown, images)
    size = BoundingBox(0, 0, page.dimensions.width, page.dimensions.height) if page.dimensions else None
    blocks = (_block(block, images, size) for block in page.blocks)
    return PageBlock(children=[block for block in blocks if block is not None])


def _block(raw: Any, images: Mapping[str, OCRImageObject], size: BoundingBox | None) -> DataBlock | None:
    """A Mistral block with its bbox as page fractions (idp `_to_block`); None for an empty or unreadable block"""
    if isinstance(raw, UnknownBlock):
        try:
            raw = OCRTextBlock.model_validate({**raw.raw, 'type': 'text'})
        except ValidationError:
            logger.warning('dropped unknown Mistral block of type %s', raw.type)
            return None
    block = _data(raw, images)
    if block is not None and size is not None:
        corners = BoundingBox(raw.top_left_x, raw.top_left_y, raw.bottom_right_x, raw.bottom_right_y)
        block.bbox = corners.normalize(size)
    return block


def _data(raw: Any, images: Mapping[str, OCRImageObject]) -> DataBlock | None:
    if isinstance(raw, OCRImageBlock):
        return _image(images.get(raw.image_id))
    content = (raw.content or '').strip()
    if not content:
        return None
    if isinstance(raw, OCRTitleBlock):
        # markdown heading: the leading # give the level
        text = content.lstrip('#').strip()
        return HeaderBlock(content=text, level=min(len(content) - len(content.lstrip('#')), 6) or 1) if text else None
    if isinstance(raw, OCRTableBlock):
        return TableBlock(content=content)
    if isinstance(raw, OCRCodeBlock):
        return _code(content)
    # text, list, caption, equation, page header and footer, aside, references, signature
    return TextBlock(content=content)


def _code(content: str) -> CodeBlock:
    """The code without its fence when the model wrote one"""
    parsed = markdown_to_page(content).children
    if len(parsed) == 1 and isinstance(parsed[0], CodeBlock):
        return parsed[0]
    return CodeBlock(content=content)


def _image(image: OCRImageObject | None) -> ImageBlock:
    if image is None:
        return ImageBlock()
    url = image.image_base64 or None
    # documented as a data URL; a bare base64 answer is a JPEG crop
    url = url if url is None or url.startswith('data:') else f'data:image/jpeg;base64,{url}'
    return ImageBlock(image_url=url, annotation=image.image_annotation or None)


def _fallback(markdown: str, images: Mapping[str, OCRImageObject]) -> PageBlock:
    """Blocks parsed from the markdown; image references name the response images by id, in the alt and the url"""
    page = markdown_to_page(markdown)
    for index, block in enumerate(page.children):
        if isinstance(block, ImageBlock) and block.annotation in images:
            page.children[index] = _image(images[block.annotation])
    return page
