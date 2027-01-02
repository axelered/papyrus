import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from tenacity import AsyncRetrying, RetryCallState, retry_if_exception, stop_after_attempt, wait_random_exponential

from server.blocks.block import CodeBlock, PageBlock, PagedDocument, TextBlock
from server.blocks.markdown import MARKER
from server.blocks.serialize import to_markdown
from server.config import MistralConfig, OcrBackendConfig, OcrConfig
from server.errors import (
    OcrFailed,
    OcrNotConfigured,
    OcrRateLimited,
    PageOutOfRange,
    ProcessingTimeout,
    TooManyPages,
    UnknownOcrBackend,
    UnreadableFile,
)
from server.io.workspace import Workspace
from server.ocr.base import OcrAdapter, OcrError, OcrThrottled, OcrTimeout, OcrTransient
from server.services.base import Service
from server.services.convert import ConvertService
from server.services.detect import Document, Format
from server.services.markdown import MarkdownService
from server.services.render import Raster, RenderService, RenderSpec
from server.types.common import FormatGroup, FormatLabel, ImageFormat
from server.types.convert import ConvertFormat
from server.types.markdown import ChunkingOptions, Extracted
from server.types.render import Fit
from server.utils.pages import PageRange
from server.utils.problem import ProblemError
from server.utils.timing import stage

TIMEOUT = 120
ATTEMPTS = 3
# longest wait between attempts; a backend asking for more fails at once
MAX_WAIT = 30

# office formats with pages, read from their PDF export; legacy formats arrive modernized (ConvertService.modernize)
# and spreadsheets are left out, pagination cuts them
CONVERSIONS = frozenset({FormatLabel.DOCX, FormatLabel.PPTX})
IMAGES = frozenset(
    {
        FormatLabel.PNG,
        FormatLabel.JPEG,
        FormatLabel.WEBP,
        FormatLabel.GIF,
        FormatLabel.BMP,
        FormatLabel.TIFF,
        FormatLabel.AVIF,
    }
)
FORMATS = CONVERSIONS | IMAGES | {FormatLabel.PDF}
# the frames of other images are an animation, not pages
SINGLE_PAGE = IMAGES - {FormatLabel.TIFF}

logger = logging.getLogger('papyrus.ocr')


class _Backend:
    """A configured backend: its own slots, and its adapter built on first use"""

    def __init__(self, config: OcrBackendConfig, adapter: OcrAdapter | None):
        self.config = config
        self.slots = asyncio.Semaphore(config.concurrency)
        self._adapter = adapter

    @property
    def adapter(self) -> OcrAdapter:
        if self._adapter is None:
            self._adapter = _create(self.config)
        return self._adapter

    async def aclose(self) -> None:
        adapter, self._adapter = self._adapter, None
        if adapter is not None:
            await adapter.aclose()


class OcrService(Service):
    """Reads documents from their page images with one of the configured backends (specs/ocr.md)"""

    def __init__(
        self,
        config: OcrConfig | None,
        render: RenderService,
        convert: ConvertService,
        markdown: MarkdownService,
        renders: int,
        adapters: Mapping[str, OcrAdapter] | None = None,
        timeout: float = TIMEOUT,
        backoff: float = 1,
    ):
        self._default = config.default if config else None
        adapters = adapters or {}
        self._backends = (
            {name: _Backend(backend, adapters.get(name)) for name, backend in config.backends.items()} if config else {}
        )
        self._render = render
        self._convert = convert
        self._markdown = markdown
        self._timeout = timeout
        self._backoff = wait_random_exponential(multiplier=backoff, max=MAX_WAIT)
        # held around every OCR render, whatever the backend, so slow documents cannot take the whole shared render pool
        self._renders = asyncio.Semaphore(renders)

    def resolve(self, name: str | None) -> str | None:
        """The backend to read with, the default without a `name`; None when the server has no backend"""
        if name is None:
            return self._default
        if not self._backends:
            raise OcrNotConfigured(f'OCR backend {name!r} was requested, this server has none')
        if name not in self._backends:
            raise UnknownOcrBackend(f'OCR backend {name!r} is not configured')
        return name

    def accepts(self, value: Format) -> bool:
        """Formats with pages; the others have no page image to read"""
        return value.label in FORMATS

    async def warm(self) -> None:
        """Builds every client and never calls a backend: an OCR outage must not stop startup"""
        for configured in self._backends.values():
            _ = configured.adapter

    async def read(
        self,
        document: Document,
        workspace: Workspace,
        target: Path,
        chunking: ChunkingOptions | None = None,
        chunks_target: Path | None = None,
        pages: PageRange | None = None,
        *,
        backend: str,
        sha256: str,
        document_target: Path | None = None,
        images: bool = False,
    ) -> Extracted:
        """Writes the pages read by `backend` to `target` and chunks them (specs/ocr.md, Scheduling)

        `pages` selects the pages to read: the first selected page is rendered first and tells the page count, the
        selection is checked against it and `max_pages` counts the selected pages (specs/liteparse.md, OCR). The
        markdown is serialized from the page blocks (specs/blocks.md), written as JSON to `document_target`; `images`
        asks the backend for image bytes, `sha256` of the source as received and the backend name key the block ids.
        """
        configured = self._backends[backend]
        max_pages = configured.config.max_pages
        source = await self._pdf(document, workspace)
        start = pages.spans[0][0] if pages is not None else 1
        with stage('render'):
            try:
                first, raster = await self._render_page(configured, source, workspace, start)
            except PageOutOfRange:
                if start == 1:
                    raise UnreadableFile('the document has no pages') from None
                raise PageOutOfRange(f'page {start} is out of range') from None
        count = 1 if document.format.label in SINGLE_PAGE else raster.page_count or 1
        try:
            if pages is not None and pages.last > count:
                raise PageOutOfRange(f'page {pages.last} is out of range, the document has {count} pages')
            numbers = list(pages.numbers(count)) if pages is not None else list(range(1, count + 1))
            if len(numbers) > max_pages:
                raise TooManyPages(
                    f'{len(numbers)} pages selected, at most {max_pages} can be read'
                    if pages is not None
                    else f'the document has {count} pages, at most {max_pages} can be read'
                )
        except (PageOutOfRange, TooManyPages):
            first.unlink(missing_ok=True)
            raise

        async def read(number: int) -> PageBlock:
            page = await self._read_page(
                configured, source, workspace, number, first if number == start else None, images
            )
            page.index = number - 1
            return page

        with stage('pages'):
            blocks = PagedDocument(children=await _in_order(read, numbers, configured.config.concurrency))
        blocks.unit = 'Slide' if document.format.group == FormatGroup.PRESENTATION else 'Page'
        markdown = to_markdown(blocks, sha256, backend)
        target.write_text(markdown, encoding='utf-8', newline='')
        if document_target is not None:
            document_target.write_text(blocks.model_dump_json(), encoding='utf-8')
        if chunking is not None and chunks_target is not None:
            with stage('chunk'):
                await self._markdown.chunk(target, chunks_target, chunking)
        width, height = raster.source_size or (None, None)
        return Extracted(page_count=raster.page_count, width=width, height=height)

    async def aclose(self) -> None:
        for configured in self._backends.values():
            await configured.aclose()

    async def _pdf(self, document: Document, workspace: Workspace) -> Path:
        """Office documents as PDF, PDF and images as they are"""
        if document.format.label not in CONVERSIONS:
            return document.path
        pdf = workspace.new_file(f'{document.path.stem}.pdf')
        with stage('convert'):
            await self._convert.convert(document.path, pdf, ConvertFormat.PDF)
        return pdf

    async def _render_page(
        self, configured: _Backend, source: Path, workspace: Workspace, number: int
    ) -> tuple[Path, Raster]:
        spec = RenderSpec(
            page=number,
            width=None,
            height=None,
            dpi=configured.adapter.dpi,
            fit=Fit.CONTAIN,
            format=ImageFormat.JPEG,
            max_pixels=configured.adapter.max_pixels,
        )
        image = workspace.new_file(f'page-{number}.jpg')
        async with self._renders:
            return image, await self._render.page(source, image, spec)

    async def _read_page(
        self,
        configured: _Backend,
        source: Path,
        workspace: Workspace,
        number: int,
        image: Path | None,
        images: bool,
    ) -> PageBlock:
        """Blocks of page `number`, rendered inside the slot so the slots also bound the renders waiting

        The image is kept across attempts: a retry does not render again, and the slot is free while waiting.
        """
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(ATTEMPTS),
                wait=self._wait,
                retry=retry_if_exception(_retryable),
                before_sleep=_log_retry(number),
                reraise=True,
            ):
                with attempt:
                    async with configured.slots:
                        if image is None:
                            image, _ = await self._render_page(configured, source, workspace, number)
                        return await self._call(configured.adapter, image, images)
        except OcrError as e:
            raise _problem(number, e) from e
        finally:
            if image is not None:
                image.unlink(missing_ok=True)
        raise AssertionError('unreachable: the last attempt returns or raises')

    async def _call(self, adapter: OcrAdapter, image: Path, images: bool) -> PageBlock:
        try:
            async with asyncio.timeout(self._timeout):
                page = await adapter.read(image, images)
        except TimeoutError:
            raise OcrTimeout(f'the OCR backend exceeded {self._timeout:g}s') from None
        for block in page.children:
            # page markers belong to the serializer, one written by the model would corrupt chunk pages; code is
            # verbatim, spacing and line endings are normalized by the serializer
            if isinstance(block, TextBlock) and not isinstance(block, CodeBlock) and block.content:
                block.content = MARKER.sub('', block.content)
        return page

    def _wait(self, state: RetryCallState) -> float:
        error = _error(state)
        if isinstance(error, OcrThrottled) and error.retry_after is not None:
            return error.retry_after
        return self._backoff(state)


async def _in_order(
    read: Callable[[int], Awaitable[PageBlock]], numbers: list[int], concurrency: int
) -> list[PageBlock]:
    """Pages in order; at most `concurrency` are queued, so a long document does not take every place in the FIFO"""
    pages: list[PageBlock] = [PageBlock() for _ in numbers]
    pending = iter(enumerate(numbers))

    async def work() -> None:
        for index, number in pending:
            pages[index] = await read(number)

    try:
        async with asyncio.TaskGroup() as group:
            for _ in range(min(concurrency, len(numbers))):
                group.create_task(work())
    except ExceptionGroup as e:
        # problem handlers only know single errors
        raise e.exceptions[0] from None
    return pages


def _create(config: OcrBackendConfig) -> OcrAdapter:
    # imported here: only the SDKs of the configured types are loaded
    if isinstance(config, MistralConfig):
        from server.ocr.mistral import MistralAdapter

        return MistralAdapter(config.model, config.api_key.get_secret_value(), config.url)
    from server.ocr.qwen import QwenAdapter

    api_key = config.api_key.get_secret_value() if config.api_key else None
    return QwenAdapter(config.model, config.url, api_key, config.extra_body)


def _retryable(error: BaseException) -> bool:
    if isinstance(error, OcrThrottled):
        return error.retry_after is None or error.retry_after <= MAX_WAIT
    return isinstance(error, (OcrTransient, OcrTimeout))


def _error(state: RetryCallState) -> BaseException | None:
    return state.outcome.exception() if state.outcome else None


def _log_retry(number: int) -> Callable[[RetryCallState], None]:
    def log(state: RetryCallState) -> None:
        delay = state.next_action.sleep if state.next_action else 0
        logger.warning('page %s attempt %s: %s, retry in %.1fs', number, state.attempt_number, _error(state), delay)

    return log


def _problem(number: int, error: OcrError) -> ProblemError:
    detail = f'page {number}: {error}'
    if isinstance(error, OcrThrottled):
        return OcrRateLimited(detail, error.retry_after)
    if isinstance(error, OcrTimeout):
        return ProcessingTimeout(detail)
    return OcrFailed(detail)
