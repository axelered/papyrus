from pathlib import Path
from types import SimpleNamespace as Fake

from liteparse import LiteParse

from server.blocks.block import CodeBlock, HeaderBlock, ImageBlock, PagedDocument, TableBlock, TextBlock
from server.blocks.liteparse import page_blocks
from server.blocks.serialize import to_markdown

DATA = Path(__file__).parents[1] / 'data'


def _rect(x: float, y: float, width: float, height: float) -> Fake:
    return Fake(x=x, y=y, width=width, height=height)


def _layout(kind: str, **fields) -> Fake:
    values = {'text': None, 'level': None, 'ordered': None, 'marker': None, 'lines': None, 'lang': None}
    values |= {'header': None, 'rows': None, 'id': None, 'bbox': None, 'bold': False, 'italic': False}
    return Fake(kind=kind, **(values | fields))


def _cells(*texts: str) -> list[Fake]:
    return [Fake(text=text) for text in texts]


def _page(*blocks: Fake) -> Fake:
    return Fake(page_num=3, width=200, height=100, blocks=list(blocks))


def test_renders_each_kind():
    page = page_blocks(
        _page(
            _layout('heading', text='Title', level=2, bbox=_rect(10, 10, 100, 10)),
            _layout('paragraph', text='Some **bold**'),
            _layout('table', header=_cells('a', 'b|c'), rows=[_cells('1'), _cells('2', 'x\ny')]),
            _layout('code', lines=['x = 1', '  y'], lang='python'),
            _layout('grid_fallback', lines=['a  b']),
            _layout('figure', id='p3_1'),
            _layout('rule'),
        )
    )
    assert page.index == 2
    header, text, table, code, grid, image = page.children
    assert isinstance(header, HeaderBlock) and header.level == 2 and header.content == 'Title'
    assert header.bbox == (0.05, 0.1, 0.55, 0.2)
    assert isinstance(text, TextBlock) and text.content == 'Some **bold**' and text.bbox is None
    assert isinstance(table, TableBlock)
    assert table.content == '| a | b\\|c |\n|---|---|\n| 1 |  |\n| 2 | x y |'
    assert isinstance(code, CodeBlock) and code.content == 'x = 1\n  y' and code.language == 'python'
    assert isinstance(grid, CodeBlock) and grid.language is None
    assert isinstance(image, ImageBlock) and image.image_url is None


def test_paragraphs_keep_their_emphasis():
    page = page_blocks(
        _page(
            _layout('paragraph', text='bold', bold=True),
            _layout('paragraph', text='italic', italic=True),
            _layout('paragraph', text='both', bold=True, italic=True),
        )
    )
    assert [block.content for block in page.children] == ['**bold**', '*italic*', '***both***']


def test_table_without_header_uses_the_first_row():
    page = page_blocks(_page(_layout('table', rows=[_cells('h1', 'h2'), _cells('1', '2')])))
    assert page.children[0].content == '| h1 | h2 |\n|---|---|\n| 1 | 2 |'


def test_consecutive_list_items_are_one_list():
    page = page_blocks(
        _page(
            _layout('list_item', text='one', level=0, marker='•', ordered=False, bbox=_rect(10, 10, 50, 10)),
            _layout('list_item', text='nested', level=1, marker='1.', ordered=True, bbox=_rect(20, 20, 100, 10)),
            _layout('paragraph', text='after'),
            _layout('list_item', text='again', level=0, marker='-', ordered=False),
        )
    )
    first, after, second = page.children
    assert first.content == '- one\n  1. nested'
    assert first.bbox == (0.05, 0.1, 0.6, 0.3)
    assert after.content == 'after' and second.content == '- again'


def test_figures_embed_extracted_images():
    image = Fake(format='jpg', bytes=b'\xff\xd8', duplicate_of=None)
    page = page_blocks(_page(_layout('figure', id='p3_1')), {'p3_1': image})
    assert page.children[0].image_url == 'data:image/jpeg;base64,/9g='


def test_offsets_on_a_real_pdf():
    parser = LiteParse(ocr_enabled=False, keep_headers_footers=True, quiet=True, extract_blocks=True)
    result = parser.parse(str(DATA / 'bill_of_lading.pdf'))
    document = PagedDocument(children=[page_blocks(page) for page in result.pages])
    content = to_markdown(document, 'a' * 64, 'liteparse')

    assert content.startswith('<!-- Page number: 1 -->\n\n# Acme BILL OF LADING\n\n## Original, Not Negotiable')
    blocks = [block for page in document.children for block in page.children]
    assert any(isinstance(block, TableBlock) for block in blocks)
    assert all(block.bbox is not None for block in blocks)
    for block in blocks:
        text = content[block.offset.lower : block.offset.upper]
        assert text.endswith(block.content) if not isinstance(block, ImageBlock) else text.startswith('![')


def test_deduplicated_figures_take_the_bytes_they_repeat():
    original = Fake(format='png', bytes=b'\x89PNG', duplicate_of=None)
    repeat = Fake(format='png', bytes=b'', duplicate_of='p1_1')
    images = {'p1_1': original, 'p2_1': repeat, 'p3_1': Fake(format='png', bytes=b'', duplicate_of=None)}

    page = page_blocks(_page(_layout('figure', id='p2_1'), _layout('figure', id='p3_1')), images)

    assert page.children[0].image_url == 'data:image/png;base64,iVBORw=='
    assert page.children[1].image_url is None
