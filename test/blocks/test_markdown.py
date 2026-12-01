from server.blocks.block import CodeBlock, HeaderBlock, ImageBlock, TableBlock, TextBlock
from server.blocks.markdown import markdown_to_document, markdown_to_page


def _blocks(markdown: str, images: bool = False) -> list:
    document = markdown_to_document(markdown, images=images)
    assert len(document.children) == 1
    return document.children[0].children


def test_one_block_per_top_level_token():
    blocks = _blocks(
        '# Title\n\nSome *bold* text\nnext line\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- x\n  - y\n- z\n\n'
        '1. one\n2. two\n\n> quote\n\n<div>raw</div>\n\n```py\nx = 1\n```\n\n    indented\n'
    )
    assert [type(block) for block in blocks] == [
        HeaderBlock,
        TextBlock,
        TableBlock,
        TextBlock,
        TextBlock,
        TextBlock,
        TextBlock,
        CodeBlock,
        CodeBlock,
    ]
    assert blocks[0].level == 1 and blocks[0].content == 'Title'
    assert blocks[1].content == 'Some *bold* text\nnext line'
    assert blocks[2].content == '| a | b |\n|---|---|\n| 1 | 2 |'
    assert blocks[3].content == '- x\n  - y\n- z'
    assert blocks[7].language == 'py' and blocks[7].content == 'x = 1\n'
    assert blocks[8].language is None and blocks[8].content == 'indented\n'


def test_lone_carriage_returns_are_line_breaks():
    blocks = _blocks('a\rb\r\n# Title\r\rc')
    assert [(block.type, block.content) for block in blocks] == [('text', 'a\nb'), ('header', 'Title'), ('text', 'c')]


def test_setext_heading_level():
    [block] = _blocks('Title\n-----\n')
    assert isinstance(block, HeaderBlock) and block.level == 2 and block.content == 'Title'


def test_rules_are_dropped():
    assert [block.content for block in _blocks('a\n\n---\n\nb\n')] == ['a', 'b']


def test_paragraph_with_only_an_image_is_an_image():
    image, text = _blocks('![A logo](data:image/png;base64,AA)\n\nSee ![x](a.png) here\n', images=True)
    assert isinstance(image, ImageBlock) and image.annotation == 'A logo'
    assert image.image_url == 'data:image/png;base64,AA'
    assert isinstance(text, TextBlock)


def test_image_urls_kept_only_with_images_and_data():
    [omitted] = _blocks('![a](data:image/png;base64,AA)\n')
    [linked] = _blocks('![a](https://axelered.com/logo.png)\n', images=True)
    assert omitted.image_url is None and linked.image_url is None


def test_lines_without_token_are_kept_as_text():
    blocks = _blocks('[Axelered]\n\n[axelered]: https://axelered.com\n')
    assert [block.content for block in blocks] == ['[Axelered]', '[axelered]: https://axelered.com']


def test_page_markers_split_pages():
    document = markdown_to_document(
        '<!-- Page number: 3 -->\n\nfirst\n\n<!-- Page number: 4 -->\n<!-- Page number: 5 -->\n\nlast'
    )
    assert [page.index for page in document.children] == [2, 3, 4]
    assert [[block.content for block in page.children] for page in document.children] == [['first'], [], ['last']]
    assert document.unit == 'Page'


def test_slide_markers_set_the_unit():
    document = markdown_to_document('<!-- Slide number: 1 -->\n# Deck\n')
    assert document.unit == 'Slide' and document.children[0].index == 0


def test_text_before_the_first_marker_is_a_page_without_index():
    document = markdown_to_document('cover\n\n<!-- Page number: 1 -->\n\nbody\n')
    assert [page.index for page in document.children] == [None, 0]


def test_without_markers_one_page_without_index():
    document = markdown_to_document('', title='Doc')
    assert document.title == 'Doc'
    assert len(document.children) == 1 and document.children[0].index is None
    assert document.children[0].children == []


def test_marker_in_a_code_fence_is_code():
    document = markdown_to_document('```\n<!-- Page number: 1 -->\n```\n')
    assert document.children[0].index is None


def test_markdown_to_page_drops_model_markers():
    page = markdown_to_page('a\n\n<!-- Page number: 7 -->\n\nb\n')
    assert page.index is None and [block.content for block in page.children] == ['a', 'b']
