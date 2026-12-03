import base64
from collections.abc import Iterable, Mapping
from typing import Any

from server.blocks.bbox import BoundingBox
from server.blocks.block import CodeBlock, DataBlock, HeaderBlock, ImageBlock, PageBlock, TableBlock, TextBlock

# LiteParse page and layout blocks are duck typed (liteparse.types.ParsedPage, LayoutBlock): only the markdown worker
# imports LiteParse (specs/blocks.md, LiteParse)


def page_blocks(page: Any, images: Mapping[str, Any] | None = None) -> PageBlock:
    """Blocks of a LiteParse page parsed with `extract_blocks`; `images` maps figure ids to extracted images"""
    size = BoundingBox(0, 0, page.width, page.height)
    children: list[DataBlock] = []
    items: list[Any] = []

    def flush() -> None:
        if items:
            children.append(_list(items, size))
            items.clear()

    for layout in page.blocks or []:
        if layout.kind == 'list_item':
            items.append(layout)
            continue
        flush()
        block = _block(layout, images or {})
        if block is not None:
            block.bbox = _bbox(layout.bbox, size)
            children.append(block)
    flush()
    return PageBlock(index=page.page_num - 1, children=children)


def _block(layout: Any, images: Mapping[str, Any]) -> DataBlock | None:
    kind = layout.kind
    if kind == 'heading':
        return HeaderBlock(level=min(max(layout.level or 1, 1), 6), content=layout.text)
    if kind == 'paragraph':
        return TextBlock(content=_emphasis(layout))
    if kind == 'table':
        return TableBlock(content=_table(layout))
    if kind in ('code', 'grid_fallback'):
        return CodeBlock(content='\n'.join(layout.lines or []), language=layout.lang)
    if kind == 'figure':
        image = _image(images, layout.id)
        return ImageBlock(image_url=_data_url(image) if image is not None else None)
    # rule
    return None


def _image(images: Mapping[str, Any], id: str | None) -> Any:
    """The extracted image of a figure; one LiteParse deduplicated is followed to the image it repeats"""
    image = images.get(id) if id else None
    if image is not None and not image.bytes and image.duplicate_of:
        image = images.get(image.duplicate_of)
    return image if image is not None and image.bytes else None


def _emphasis(layout: Any) -> str | None:
    """A paragraph set wholly in bold or italic, marked as LiteParse writes it; inline emphasis is already in `text`"""
    marker = ('**' if layout.bold else '') + ('*' if layout.italic else '')
    return f'{marker}{layout.text}{marker[::-1]}' if marker and layout.text else layout.text


def _list(items: list[Any], size: BoundingBox) -> TextBlock:
    """Consecutive items as one tight list, as LiteParse writes them; `level` is the nesting depth from 0"""
    lines = [f'{"  " * (item.level or 0)}{_marker(item)} {item.text}' for item in items]
    return TextBlock(content='\n'.join(lines), bbox=_union([_bbox(item.bbox, size) for item in items]))


def _marker(item: Any) -> str:
    """Ordered markers as on the page, bullets (`•`, `-`) as `-`"""
    return item.marker if item.ordered and item.marker else '-'


def _union(boxes: list[BoundingBox | None]) -> BoundingBox | None:
    found = [box for box in boxes if box is not None]
    if not found:
        return None
    return BoundingBox(
        min(box.x1 for box in found),
        min(box.y1 for box in found),
        max(box.x2 for box in found),
        max(box.y2 for box in found),
    )


def _table(layout: Any) -> str:
    rows = [[cell.text for cell in row] for row in ([layout.header] if layout.header else []) + list(layout.rows or [])]
    if not rows:
        return ''
    width = max(len(row) for row in rows)
    lines = [_row(row + [''] * (width - len(row))) for row in rows]
    return '\n'.join([lines[0], '|' + '---|' * width, *lines[1:]])


def _row(cells: Iterable[str]) -> str:
    return '| ' + ' | '.join(' '.join(cell.replace('|', '\\|').split()) for cell in cells) + ' |'


def _bbox(rect: Any, size: BoundingBox) -> BoundingBox | None:
    if rect is None:
        return None
    return BoundingBox(rect.x, rect.y, rect.x + rect.width, rect.y + rect.height).normalize(size)


def _data_url(image: Any) -> str:
    kind = 'jpeg' if image.format == 'jpg' else image.format
    return f'data:image/{kind};base64,{base64.b64encode(image.bytes).decode("ascii")}'
