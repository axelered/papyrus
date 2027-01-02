from uuid import UUID, uuid5

from server.blocks.block import (
    CodeBlock,
    DataBlock,
    HeaderBlock,
    ImageBlock,
    PagedDocument,
    TextBlock,
    TextOffset,
)
from server.utils.text import fence

# fixed namespace of block ids: changing it changes every id clients may have stored
NAMESPACE = UUID('6f1d0c2e-5b7a-4f3e-9c41-2a8e7d3b9f60')

_SEPARATOR = '\n\n'


def to_markdown(document: PagedDocument, sha256: str, reader: str) -> str:
    """Markdown of the document; fills `offset` and `id` of the document, its pages and blocks in place

    Ids derive from the source hash and the `reader` (`liteparse`, `markitdown`, `code`, or the name of the OCR
    backend): the same file read by another reader has other blocks, so it gets other ids.

    Block content is normalized before it is written, so `content[lower:upper]` is the block as written.
    """
    parts: list[str] = []
    length = 0

    def write(text: str) -> TextOffset:
        nonlocal length
        if parts:
            parts.append(_SEPARATOR)
            length += len(_SEPARATOR)
        parts.append(text)
        length += len(text)
        return TextOffset(length - len(text), length)

    source = f'{sha256}:{reader}'
    document.id = uuid5(NAMESPACE, source)
    for position, page in enumerate(document.children):
        # pages without index are keyed apart, a cover before the first marker must not take the id of page 1
        key = f'{source}:{page.index}' if page.index is not None else f'{source}:-{position}'
        page.id = uuid5(NAMESPACE, key)
        start = None
        if page.index is not None:
            start = write(f'<!-- {document.unit} number: {page.index + 1} -->').lower
        page.children = [block for block in page.children if _normalize(block)]
        for number, block in enumerate(page.children):
            block.offset = write(_render(block))
            block.id = uuid5(NAMESPACE, f'{key}:{number}')
            start = block.offset.lower if start is None else start
        page.offset = None if start is None else TextOffset(start, length)
    document.offset = TextOffset(0, length)
    return ''.join(parts)


def _normalize(block: DataBlock) -> bool:
    """Normalizes the content in place; False for an empty block, which is not written (an empty code file is)"""
    if isinstance(block, ImageBlock):
        block.annotation = ' '.join((block.annotation or '').split()) or None
        return True
    content = (block.content or '').replace('\r\n', '\n')
    if isinstance(block, HeaderBlock):
        # readers give the heading text without its `#` run, a leading `#` is text (`#1 Priority`)
        content = ' '.join(content.split())
    else:
        # the indent of the first line is kept: it is code, or a nested list item written by a reader
        content = content.strip('\n').rstrip()
    block.content = content or None
    return bool(content) or isinstance(block, CodeBlock)


def _render(block: DataBlock) -> str:
    if isinstance(block, HeaderBlock):
        return f'{"#" * max(block.level, 1)} {block.content}'
    if isinstance(block, CodeBlock):
        return fence(block.content or '', block.language or '').rstrip('\n')
    if isinstance(block, TextBlock):
        return block.content or ''
    return f'![{_escape(block.annotation or "")}]()'


def _escape(alt: str) -> str:
    return alt.replace('\\', '\\\\').replace('[', '\\[').replace(']', '\\]')
