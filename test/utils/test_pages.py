import pytest

from server.utils.pages import PageRange


@pytest.mark.parametrize(
    ('value', 'normalized'),
    [('3', '3'), ('1-5,8,10-12', '1-5,8,10-12'), (' 8 , 1-3 ', '1-3,8'), ('2-4,3-6,7', '2-7'), ('5-5,5', '5')],
)
def test_parses_and_normalizes(value: str, normalized: str):
    assert str(PageRange.parse(value)) == normalized


@pytest.mark.parametrize('value', ['', ',', '0', '0-2', '3-2', '1-', '-3', 'a', '1;2', '1,,2', '1.5'])
def test_rejects_invalid_items(value: str):
    with pytest.raises(ValueError, match='invalid page range item'):
        PageRange.parse(value)


def test_lists_only_the_pages_of_the_document():
    pages = PageRange.parse('2-3,5-1000000000')

    assert list(pages.numbers(6)) == [2, 3, 5, 6]
    assert len(pages) == 999999998
    assert pages.last == 1000000000
