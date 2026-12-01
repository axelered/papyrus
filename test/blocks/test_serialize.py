import pytest

from server.blocks.block import CodeBlock, HeaderBlock, ImageBlock, PageBlock, PagedDocument, TableBlock, TextBlock
from server.blocks.markdown import markdown_to_document
from server.blocks.serialize import to_markdown

SHA = 'a' * 64


def _document(*pages: PageBlock, unit: str = 'Page') -> PagedDocument:
    document = PagedDocument(children=list(pages))
    document.unit = unit
    return document


def _assert_offsets(document: PagedDocument, content: str) -> None:
    assert document.offset == (0, len(content))
    for page in document.children:
        for block in page.children:
            text = content[block.offset.lower : block.offset.upper]
            if isinstance(block, HeaderBlock):
                assert text == f'{"#" * max(block.level, 1)} {block.content}'
            elif isinstance(block, CodeBlock):
                assert block.content in text and text.startswith('```')
            elif isinstance(block, ImageBlock):
                assert text.startswith('![') and text.endswith('()')
            else:
                assert text == block.content


def test_writes_markers_and_blocks():
    document = _document(
        PageBlock(
            index=0,
            children=[
                HeaderBlock(level=2, content='Title\n'),
                TextBlock(content='\r\nbody\r\nline  \n'),
                TableBlock(content='| a |\n|---|'),
                ImageBlock(annotation='Logo [1]', image_url='data:image/png;base64,AA'),
            ],
        ),
        PageBlock(index=1, children=[CodeBlock(content='x = 1\n', language='py')]),
        unit='Slide',
    )
    content = to_markdown(document, SHA, 'markitdown')
    assert content == (
        '<!-- Slide number: 1 -->\n\n## Title\n\nbody\nline\n\n| a |\n|---|\n\n![Logo \\[1\\]]()\n\n'
        '<!-- Slide number: 2 -->\n\n```py\nx = 1\n```'
    )
    first, second = document.children
    assert first.offset == (0, content.index('\n\n<!-- Slide number: 2'))
    assert second.offset == (content.index('<!-- Slide number: 2'), len(content))
    assert first.children[0].content == 'Title' and first.children[1].content == 'body\nline'
    assert first.children[3].image_url == 'data:image/png;base64,AA'
    _assert_offsets(document, content)


def test_page_without_index_has_no_marker():
    document = _document(PageBlock(children=[TextBlock(content='a'), TextBlock(content='b')]))
    assert to_markdown(document, SHA, 'markitdown') == 'a\n\nb'
    assert document.children[0].offset == (0, 4)


def test_empty_blocks_are_dropped_and_empty_pages_have_no_offset():
    document = _document(PageBlock(children=[TextBlock(content=' \n '), HeaderBlock(content=' ')]))
    assert to_markdown(document, SHA, 'markitdown') == ''
    assert document.children[0].children == [] and document.children[0].offset is None


def test_empty_code_is_written():
    document = _document(PageBlock(children=[CodeBlock(content='', language='python')]))
    assert to_markdown(document, SHA, 'markitdown') == '```python\n```'


def test_header_keeps_a_leading_hash_of_its_text():
    document = _document(PageBlock(children=[HeaderBlock(level=2, content='#1 Priority')]))
    assert to_markdown(document, SHA, 'markitdown') == '## #1 Priority'


def test_pages_without_index_do_not_take_the_ids_of_numbered_pages():
    document = markdown_to_document('cover\n\n<!-- Page number: 1 -->\n\nbody\n')
    to_markdown(document, SHA, 'markitdown')
    cover, first = document.children
    assert (cover.index, first.index) == (None, 0)
    assert cover.id != first.id and cover.children[0].id != first.children[0].id


def test_header_level_zero_is_written_as_one():
    document = _document(PageBlock(children=[HeaderBlock(content='Title')]))
    assert to_markdown(document, SHA, 'markitdown') == '# Title'


def test_ids_are_deterministic_per_source_and_reader():
    def ids(sha: str, reader: str = 'markitdown') -> list:
        document = markdown_to_document('<!-- Page number: 1 -->\n\n# A\n\nb\n')
        to_markdown(document, sha, reader)
        page = document.children[0]
        return [document.id, page.id, *(block.id for block in page.children)]

    assert ids(SHA) == ids(SHA)
    assert len(set(ids(SHA))) == 4
    assert set(ids(SHA)).isdisjoint(ids('b' * 64))
    # another reader gives other blocks, so other ids
    assert set(ids(SHA)).isdisjoint(ids(SHA, 'mistral'))


@pytest.mark.parametrize(
    'markdown',
    [
        '# A\n\ntext *b*\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- x\n  - y\n',
        '<!-- Page number: 1 -->\n\n# A\n\n![x](y.png)\n\n<!-- Page number: 2 -->\n\n```js\nlet a\n```\n',
        '[a]\n\n[a]: https://axelered.com\n\n> quote\n',
    ],
)
def test_offsets_point_at_the_written_blocks(markdown: str):
    document = markdown_to_document(markdown)
    content = to_markdown(document, SHA, 'markitdown')
    _assert_offsets(document, content)
    # serializing the parsed markdown again is stable
    assert to_markdown(markdown_to_document(content), SHA, 'markitdown') == content
