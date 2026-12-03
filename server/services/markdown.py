import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from server.errors import PageOutOfRange, ProcessingFailed, UnreadableFile, UnsupportedFormat
from server.services.base import Service, pool_errors
from server.types.common import FormatGroup, FormatLabel
from server.types.markdown import Chunk, ChunkingOptions, Extracted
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


@dataclass(frozen=True)
class Outputs:
    """Files a reader writes, paths as strings for the pool; chunks and the document only when their target is set"""

    markdown: str
    # SHA-256 of the source as received, the key of the block ids
    sha256: str
    chunking: ChunkingOptions | None = None
    chunks: str | None = None
    document: str | None = None
    # image bytes in the document (`options.images: embed`)
    images: bool = False

    @classmethod
    def of(
        cls,
        target: Path,
        sha256: str,
        chunking: ChunkingOptions | None,
        chunks_target: Path | None,
        document_target: Path | None,
        images: bool,
    ) -> 'Outputs':
        return cls(str(target), sha256, chunking, _optional(chunks_target), _optional(document_target), images)


def convert_to_markdown(source: str, out: Outputs) -> str | None:
    """Pool worker: writes the markdown (and chunks and blocks) of `source`, returns the document title

    markitdown is imported here so only worker processes pay for it, and its errors are translated to ProblemError
    so the parent never has to unpickle library exception types.
    """
    from markitdown import FileConversionException, UnsupportedFormatException

    from server.blocks.markdown import markdown_to_document

    try:
        result = _ensure_converter().convert_local(source)
    except UnsupportedFormatException:
        raise UnsupportedFormat('file format is not supported for markdown extraction') from None
    except FileConversionException:
        raise UnreadableFile('file could not be converted, it may be corrupted or mislabeled') from None
    except Exception as e:
        raise ProcessingFailed(f'markdown extraction failed ({type(e).__name__})') from None
    _write(markdown_to_document(result.markdown, result.title, out.images), out, 'markitdown')
    return result.title


def read_pdf(source: str, out: Outputs, pages: PageRange | None = None) -> int:
    """Pool worker: the PDF text layer read by LiteParse as layout blocks (specs/blocks.md); returns the page count

    LiteParse ignores selected pages past the end, so the selection is checked against its page count.
    """
    from liteparse import LiteParse, ParseError

    from server.blocks.block import PagedDocument
    from server.blocks.liteparse import page_blocks

    # specs/liteparse.md, PDF Reader: text layer only, headers and footers kept as in OCR; building one is about 0.1 ms
    parser = LiteParse(
        ocr_enabled=False,
        output_format='markdown',
        keep_headers_footers=True,
        quiet=True,
        target_pages=None if pages is None else str(pages),
        extract_blocks=True,
        extract_images=out.images,
    )
    try:
        result = parser.parse(source)
    except ParseError:
        raise UnreadableFile('file could not be read as PDF, it may be corrupted, encrypted or mislabeled') from None
    except Exception as e:
        raise ProcessingFailed(f'markdown extraction failed ({type(e).__name__})') from None
    if pages is not None and pages.last > result.total_pages:
        raise PageOutOfRange(f'page {pages.last} is out of range, the document has {result.total_pages} pages')
    images = {image.id: image for image in result.images}
    _write(PagedDocument(children=[page_blocks(page, images) for page in result.pages]), out, 'liteparse')
    return result.total_pages


def fence_code(source: str, out: Outputs, language: str) -> None:
    """Pool worker for code sources: markitdown would pass them through, turning `#` comments into headings"""
    from server.blocks.block import CodeBlock, PageBlock, PagedDocument

    try:
        text = decode_text(Path(source).read_bytes())
    except Exception as e:
        raise ProcessingFailed(f'code decoding failed ({type(e).__name__})') from None
    document = PagedDocument(children=[PageBlock(children=[CodeBlock(content=text, language=language)])])
    _write(document, out, 'code')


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


def _write(document: 'PagedDocument', out: Outputs, reader: str) -> None:
    """The markdown serialized from the blocks, chunked on the same text the offsets point into"""
    from server.blocks.serialize import to_markdown

    markdown = to_markdown(document, out.sha256, reader)
    Path(out.markdown).write_text(markdown, encoding='utf-8', newline='')
    if out.document is not None:
        Path(out.document).write_text(document.model_dump_json(), encoding='utf-8')
    if out.chunking is not None and out.chunks is not None:
        _chunk(markdown, out.chunking, out.chunks)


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
        *,
        sha256: str,
        document_target: Path | None = None,
        images: bool = False,
    ) -> Extracted:
        """Writes the text stored in the file to `target`, chunked in the same worker call

        `pages` selects PDF pages; the caller rejects it for other formats (specs/liteparse.md, Page Range).
        `document_target` receives the blocks as JSON (specs/blocks.md), with image bytes when `images` is set; `sha256`
        of the source as received keys the block ids.
        """
        value = document.format
        out = Outputs.of(target, sha256, chunking, chunks_target, document_target, images)
        source = str(document.path)
        with pool_errors():
            # only derived code is fenced; explicit formats grouped as code (ipynb) have a markitdown converter
            if value.derived and value.group == FormatGroup.CODE:
                await self._pool.run(fence_code, source, out, value.label)
                return Extracted()
            if value.label == FormatLabel.PDF:
                return Extracted(page_count=await self._pool.run(read_pdf, source, out, pages))
            return Extracted(title=await self._pool.run(convert_to_markdown, source, out))

    async def needs_ocr(self, document: 'Document', pages: PageRange | None = None) -> bool:
        """Whether the document text layer is unusable and only OCR reads it, judged on the selected pages"""
        with pool_errors():
            needed, content = await self._pool.run(classify_document, str(document.path), document.format.label, pages)
        logger.info('%s classified as %s, ocr %s', document.format.label, content, 'needed' if needed else 'not needed')
        return needed

    async def chunk(self, source: Path, chunks_target: Path, chunking: ChunkingOptions) -> None:
        with pool_errors():
            await self._pool.run(chunk_file, str(source), str(chunks_target), chunking)

    async def aclose(self) -> None:
        await self._pool.aclose()


def _optional(path: Path | None) -> str | None:
    return str(path) if path is not None else None
