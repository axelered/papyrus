import pytest

from server.utils.pages import MAX_PAGE, PageRange


@pytest.mark.parametrize(
    ('value', 'normalized'),
    [('3', '3'), ('1-5,8,10-12', '1-5,8,10-12'), (' 8 , 1-3 ', '1-3,8'), ('2-4,3-6,7', '2-7'), ('5-5,5', '5')],
)
def test_parses_and_normalizes(value: str, normalized: str):
    assert str(PageRange.parse(value)) == normalized


@pytest.mark.parametrize(
    'value', ['', ',', '0', '0-2', '3-2', '1-', '-3', 'a', '1;2', '1,,2', '1.5', '1 - 3', '\u0663', '\uff11-\uff13']
)
def test_rejects_invalid_items(value: str):
    with pytest.raises(ValueError, match='invalid page range item'):
        PageRange.parse(value)


@pytest.mark.parametrize('value', [str(MAX_PAGE + 1), f'1-{MAX_PAGE + 1}', '1-99999999999', '9' * 5000])
def test_rejects_pages_past_the_maximum(value: str):
    with pytest.raises(ValueError, match=f'pages go up to {MAX_PAGE}'):
        PageRange.parse(value)


def test_accepts_the_maximum_page_and_leading_zeros():
    assert str(PageRange.parse(f'0001-{MAX_PAGE}')) == f'1-{MAX_PAGE}'


def test_lists_only_the_pages_of_the_document():
    pages = PageRange.parse(f'2-3,5-{MAX_PAGE}')

    assert list(pages.numbers(6)) == [2, 3, 5, 6]
    assert pages.last == MAX_PAGE
