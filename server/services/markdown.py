import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from server.errors import PageOutOfRange, ProcessingFailed, UnsupportedFormat
from server.services.base import Service, pool_errors
from server.types.common import FormatGroup, FormatLabel
from server.types.markdown import Chunk, ChunkingOptions, Extracted
from server.utils.digest import sha256_file
from server.utils.pages import PageRange
from server.utils.pool import ProcessPool
from server.utils.problem import ProblemError
from server.utils.text import decode_text

if TYPE_CHECKING:
    from server.blocks.block import PagedDocument

    # detection loads magika, which pool workers must not import
    from server.services.detect import Document, Format

TIMEOUT = 120
MAX_TASKS = 100

CHUNKS = TypeAdapter(list[Chunk])

# formats read as text: PDFs by LiteParse, the others by markitdown; legacy office formats are modernized before
# (ConvertService.modernize)
FORMATS = frozenset(
    {
        FormatLabel.PDF,
        FormatLabel.DOCX,
        FormatLabel.PPTX,
        FormatLabel.XLSX,
        FormatLabel.XLS,
        FormatLabel.OUTLOOK,
        FormatLabel.HTML,
        FormatLabel.CSV,
        FormatLabel.TSV,
        FormatLabel.MARKDOWN,
        FormatLabel.TXT,
        FormatLabel.JSON,
        FormatLabel.JSONL,
        FormatLabel.XML,
        FormatLabel.RSS,
        FormatLabel.ATOM,
        FormatLabel.IPYNB,
        FormatLabel.EPUB,
        FormatLabel.ZIP,
    }
)

logger = logging.getLogger('papyrus.markdown')

_converter: Any = None


def init_worker() -> None:
    """Pool initializer: markitdown, LiteParse and the chunking libraries loaded before the first task"""
    from server.services import chunking

    _ensure_converter()
    import liteparse  # noqa: F401

    chunking.configure()
    import chonkie  # noqa: F401
    import pypdfium2  # noqa: F401  the OCR classifier


def convert_to_markdown(
    source: str, target: str, chunking: ChunkingOptions | None = None, chunks_target: str | None = None
) -> str | None:
    """Pool worker: writes markdown to `target` (and chunks to `chunks_target`), returns the document title

    markitdown is imported here so only worker processes pay for it, and its errors are translated to ProblemError
    so the parent never has to unpickle library exception types.
    """
    from markitdown import FileConversionException, UnsupportedFormatException

    try:
        result = _ensure_converter().convert_local(source)
    except UnsupportedFormatException:
        raise UnsupportedFormat('file format is not supported for markdown extraction') from None
    except FileConversionException:
        raise UnsupportedFormat('file could not be converted, it may be corrupted or mislabeled') from None
    except Exception as e:
        raise ProcessingFailed(f'markdown extraction failed ({type(e).__name__})') from None
    from server.blocks.markdown import markdown_to_document

    _write(markdown_to_document(result.markdown, result.title), source, target, chunking, chunks_target)
    return result.title


def read_pdf(
    source: str,
    target: str,
    chunking: ChunkingOptions | None = None,
    chunks_target: str | None = None,
    pages: PageRange | None = None,
) -> int:
    """Pool worker: the PDF text layer read by LiteParse as layout blocks (adr/blocks.md); returns the page count

    LiteParse ignores selected pages past the end, so the selection is checked against its page count.
    """
    from liteparse import LiteParse, ParseError

    from server.blocks.block import PagedDocument
    from server.blocks.liteparse import page_blocks

    # adr/liteparse.md, PDF Reader: text layer only, headers and footers kept as in OCR; building one is about 0.1 ms
    parser = LiteParse(
        ocr_enabled=False,
        output_format='markdown',
        keep_headers_footers=True,
        quiet=True,
        target_pages=None if pages is None else str(pages),
        extract_blocks=True,
    )
    try:
        result = parser.parse(source)
    except ParseError:
        raise UnsupportedFormat('file could not be read as PDF, it may be corrupted, encrypted or mislabeled') from None
    except Exception as e:
        raise ProcessingFailed(f'markdown extraction failed ({type(e).__name__})') from None
    if pages is not None and pages.last > result.total_pages:
        raise PageOutOfRange(f'page {pages.last} is out of range, the document has {result.total_pages} pages')
    document = PagedDocument(children=[page_blocks(page) for page in result.pages])
    _write(document, source, target, chunking, chunks_target)
    return result.total_pages


def fence_code(
    source: str, target: str, language: str, chunking: ChunkingOptions | None = None, chunks_target: str | None = None
) -> None:
    """Pool worker for code sources: markitdown would pass them through, turning `#` comments into headings"""
    from server.blocks.block import CodeBlock, PageBlock, PagedDocument

    try:
        text = decode_text(Path(source).read_bytes())
    except Exception as e:
        raise ProcessingFailed(f'code decoding failed ({type(e).__name__})') from None
    document = PagedDocument(children=[PageBlock(children=[CodeBlock(content=text, language=language)])])
    _write(document, source, target, chunking, chunks_target)


def classify_document(source: str, label: str, pages: PageRange | None = None) -> tuple[bool, str]:
    """Pool worker: whether the text layer is unusable and the class that says so (server/ocr/classify/)"""
    from server.ocr.classify import needs_ocr

    try:
        return needs_ocr(source, label, pages)
    except Exception as e:
        raise ProcessingFailed(f'content classification failed ({type(e).__name__})') from None


def chunk_file(source: str, chunks_target: str, chunking: ChunkingOptions) -> None:
    """Pool worker for markdown produced elsewhere (OCR)"""
    _chunk(Path(source).read_text(encoding='utf-8'), chunking, chunks_target)


def _ensure_converter() -> Any:
    global _converter
    if _converter is None:
        from markitdown import MarkItDown

        _converter = MarkItDown(enable_plugins=False)
    return _converter


def _write(
    document: 'PagedDocument', source: str, target: str, chunking: ChunkingOptions | None, chunks_target: str | None
) -> None:
    """The markdown serialized from the blocks, chunked on the same text the offsets point into"""
    from server.blocks.serialize import to_markdown

    markdown = to_markdown(document, sha256_file(source))
    Path(target).write_text(markdown, encoding='utf-8', newline='')
    if chunking is not None and chunks_target is not None:
        _chunk(markdown, chunking, chunks_target)


def _chunk(markdown: str, chunking: ChunkingOptions, chunks_target: str) -> None:
    from server.services.chunking import chunk_markdown

    try:
        chunks = chunk_markdown(markdown, chunking)
    except ProblemError:
        raise
    except Exception as e:
        raise ProcessingFailed(f'chunking failed ({type(e).__name__})') from None
    Path(chunks_target).write_bytes(CHUNKS.dump_json(chunks))


class MarkdownService(Service):
    def __init__(self, processes: int):
        self._pool = ProcessPool('markdown', processes, timeout=TIMEOUT, max_tasks=MAX_TASKS, initializer=init_worker)

    async def warm(self) -> None:
        await self._pool.start()

    def accepts(self, value: 'Format') -> bool:
        """Explicit allowlist plus every format derived from magika that is text (code, configs, markup)"""
        return value.label in FORMATS or (value.derived and value.text)

    async def read(
        self,
        document: 'Document',
        target: Path,
        chunking: ChunkingOptions | None = None,
        chunks_target: Path | None = None,
        pages: PageRange | None = None,
    ) -> Extracted:
        """Writes the text stored in the file to `target`, chunked in the same worker call

        `pages` selects PDF pages; the caller rejects it for other formats (adr/liteparse.md, Page Range).
        """
        value = document.format
        # only derived code is fenced; explicit formats grouped as code (ipynb) have a markitdown converter
        if value.derived and value.group == FormatGroup.CODE:
            await self._fence_code(document.path, target, value.label, chunking, chunks_target)
            return Extracted()
        if value.label == FormatLabel.PDF:
            with pool_errors():
                count = await self._pool.run(
                    read_pdf, str(document.path), str(target), chunking, _optional(chunks_target), pages
                )
            return Extracted(page_count=count)
        return Extracted(title=await self._convert(document.path, target, chunking, chunks_target))

    async def needs_ocr(self, document: 'Document', pages: PageRange | None = None) -> bool:
        """Whether the document text layer is unusable and only OCR reads it, judged on the selected pages"""
        with pool_errors():
            needed, content = await self._pool.run(classify_document, str(document.path), document.format.label, pages)
        logger.info('%s classified as %s, ocr %s', document.format.label, content, 'needed' if needed else 'not needed')
        return needed

    async def _convert(
        self, source: Path, target: Path, chunking: ChunkingOptions | None = None, chunks_target: Path | None = None
    ) -> str | None:
        with pool_errors():
            return await self._pool.run(
                convert_to_markdown, str(source), str(target), chunking, _optional(chunks_target)
            )

    async def _fence_code(
        self,
        source: Path,
        target: Path,
        language: str,
        chunking: ChunkingOptions | None = None,
        chunks_target: Path | None = None,
    ) -> None:
        with pool_errors():
            await self._pool.run(fence_code, str(source), str(target), language, chunking, _optional(chunks_target))

    async def chunk(self, source: Path, chunks_target: Path, chunking: ChunkingOptions) -> None:
        with pool_errors():
            await self._pool.run(chunk_file, str(source), str(chunks_target), chunking)

    async def aclose(self) -> None:
        await self._pool.aclose()


def _optional(path: Path | None) -> str | None:
    return str(path) if path is not None else None
