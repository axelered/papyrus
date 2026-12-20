from pathlib import Path
from typing import TYPE_CHECKING

from server.errors import PageOutOfRange, ProcessingFailed, ResultTooLarge, UnreadableFile
from server.services.base import Service, pool_errors
from server.utils.pages import PageRange
from server.utils.pool import ProcessPool
from server.utils.problem import ProblemError

if TYPE_CHECKING:
    from pikepdf import Pdf

TIMEOUT = 120
MAX_TASKS = 200


def init_worker() -> None:
    """Pool initializer: qpdf loaded before the first task"""
    import pikepdf  # noqa: F401


def split_pdf(source: str, cuts: list[tuple[PageRange, str]], max_total: int) -> int:
    """Pool worker: writes the pages of each range to its target and returns the page count of the source"""
    import pikepdf

    try:
        with pikepdf.open(source) as document:
            count = len(document.pages)
            if not count:
                raise UnreadableFile('PDF has no pages')
            for pages, _ in cuts:
                if pages.last > count:
                    raise PageOutOfRange(f'page {pages.last} is out of range, the document has {count}')
            total = 0
            for pages, target in cuts:
                _copy_pages(document, pages, target)
                total += Path(target).stat().st_size
                if total > max_total:
                    raise ResultTooLarge(f'results exceed {max_total} bytes in total, ask for fewer or smaller ranges')
            return count
    except ProblemError:
        raise
    except (pikepdf.PdfError, pikepdf.PasswordError):
        raise UnreadableFile('PDF could not be read, it may be corrupted or encrypted') from None
    except Exception as e:
        raise ProcessingFailed(f'splitting failed ({type(e).__name__})') from None


def _copy_pages(document: 'Pdf', pages: PageRange, target: str) -> None:
    import pikepdf

    with pikepdf.new() as result:
        # todo: flatten `partial_fields` of the copy before any release, they carry values of excluded pages
        # (specs/pdf.md, Partial Forms)
        result.add_pages_from(document, [number - 1 for number in pages.numbers(len(document.pages))])
        # a new PDF declares 1.3, older than what the copied pages may use
        result.save(target, min_version=document.pdf_version, object_stream_mode=pikepdf.ObjectStreamMode.generate)


class PdfService(Service):
    def __init__(self, processes: int, timeout: float = TIMEOUT, max_tasks: int = MAX_TASKS):
        self._pool = ProcessPool('pdf', processes, timeout=timeout, max_tasks=max_tasks, initializer=init_worker)

    async def warm(self) -> None:
        await self._pool.start()

    async def split(self, source: Path, cuts: list[tuple[PageRange, Path]], max_total: int) -> int:
        """Writes one PDF per cut, at most `max_total` bytes together; returns the page count of `source`"""
        with pool_errors():
            return await self._pool.run(
                split_pdf, str(source), [(pages, str(target)) for pages, target in cuts], max_total
            )

    async def aclose(self) -> None:
        await self._pool.aclose()
