import re
from functools import cache

from markdown_it import MarkdownIt
from markdown_it.token import Token

from server.blocks.block import (
    CodeBlock,
    DataBlock,
    HeaderBlock,
    ImageBlock,
    PageBlock,
    PagedDocument,
    TableBlock,
    TextBlock,
)

# page markers (specs/ocr.md, Page Markers): the unit and the page number from 1
MARKER = re.compile(r'<!--\s*(Page|Slide) number:\s*(\d+)\s*-->')
# line breaks as markdown-it reads them, so its line numbers index our lines
_NEWLINE = re.compile(r'\r\n?')
_TEXT = frozenset({'paragraph_open', 'bullet_list_open', 'ordered_list_open', 'blockquote_open', 'html_block'})


@cache
def _parser() -> MarkdownIt:
    return MarkdownIt('commonmark').enable('table')


def markdown_to_document(markdown: str, title: str | None = None, images: bool = False) -> PagedDocument:
    """Blocks of markdown, one per top level token (specs/blocks.md, Markdown Parser)

    Page markers split the pages; without markers the document is one page without `index`. Lines no token covers
    (link reference definitions) become text blocks, so no source text is lost. `images` keeps `data:` image URLs.
    """
    lines = _NEWLINE.sub('\n', markdown).split('\n')
    document = PagedDocument(title=title)
    page = PageBlock()
    cursor = 0

    def gap(end: int) -> None:
        text = '\n'.join(lines[cursor:end]).strip('\n')
        if text.strip():
            page.children.append(TextBlock(content=text))

    tokens = _parser().parse('\n'.join(lines))
    for index, token in enumerate(tokens):
        if token.level != 0 or token.nesting < 0 or token.map is None:
            continue
        start, end = token.map
        gap(start)
        cursor = end
        marker = _marker(token)
        if marker is not None:
            if page.children or page.index is not None:
                document.children.append(page)
            document.unit, number = marker
            page = PageBlock(index=number - 1)
            continue
        block = _block(token, tokens[index + 1] if index + 1 < len(tokens) else None, lines[start:end], images)
        if block is not None:
            page.children.append(block)
    gap(len(lines))
    if page.children or page.index is not None or not document.children:
        document.children.append(page)
    return document


def _marker(token: Token) -> tuple[str, int] | None:
    match = MARKER.fullmatch(token.content.strip()) if token.type == 'html_block' else None
    return None if match is None else (match.group(1), int(match.group(2)))


def _block(token: Token, inline: Token | None, lines: list[str], images: bool) -> DataBlock | None:
    # a list map covers the blank line after it
    source = '\n'.join(lines).strip('\n')
    if token.type == 'heading_open':
        return HeaderBlock(level=int(token.tag[1]), content=inline.content if inline else '')
    if token.type == 'table_open':
        return TableBlock(content=source)
    if token.type in ('fence', 'code_block'):
        return CodeBlock(content=token.content, language=token.info.strip() or None)
    if token.type == 'paragraph_open' and inline is not None and (image := _image(inline)) is not None:
        url = str(image.attrs.get('src', ''))
        return ImageBlock(
            annotation=image.content or None, image_url=url if images and url.startswith('data:') else None
        )
    if token.type in _TEXT:
        return TextBlock(content=source)
    # hr and unknown tokens
    return None


def _image(inline: Token) -> Token | None:
    """The image of a paragraph holding only one image"""
    children = [
        child
        for child in inline.children or []
        if child.type not in ('softbreak', 'hardbreak') and not (child.type == 'text' and not child.content.strip())
    ]
    return children[0] if len(children) == 1 and children[0].type == 'image' else None


def markdown_to_page(markdown: str, images: bool = False) -> PageBlock:
    """Blocks of one page of markdown (an OCR answer); page markers written by a model are dropped"""
    document = markdown_to_document(markdown, images=images)
    return PageBlock(children=[block for page in document.children for block in page.children])
