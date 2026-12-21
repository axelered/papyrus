from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from server.errors import ProcessingFailed, UnreadableFile
from server.utils.problem import ProblemError

if TYPE_CHECKING:
    from pikepdf import Object, Page, Pdf


@contextmanager
def pdf_problems(work: str) -> Iterator[None]:
    import pikepdf

    try:
        yield
    except ProblemError:
        raise
    except pikepdf.PikepdfError:
        raise UnreadableFile('PDF could not be read, it may be corrupted or encrypted') from None
    except Exception as e:
        raise ProcessingFailed(f'{work} failed ({type(e).__name__})') from None


def count_pages(document: 'Pdf') -> int:
    count = len(document.pages)
    if not count:
        raise UnreadableFile('PDF has no pages')
    return count


def is_widget(annotation: 'Object') -> bool:
    from pikepdf import Dictionary, Name

    return isinstance(annotation, Dictionary) and annotation.get('/Subtype') == Name.Widget


def page_widgets(page: 'Page') -> 'list[Object]':
    return [item for item in page.obj.get('/Annots', []) if is_widget(item)]


def field_lineage(field: 'Object') -> 'list[Object]':
    """The field and its parents, up to the top-level one"""
    from pikepdf import Dictionary

    lineage, seen = [field], {field.objgen}
    while isinstance(parent := lineage[-1].get('/Parent'), Dictionary) and parent.objgen not in seen:
        lineage.append(parent)
        seen.add(parent.objgen)
    return lineage
