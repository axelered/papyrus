import asyncio
import logging
from dataclasses import asdict
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, Request, Response

from server.api.output import check_shared_file, op_responses, respond, result_of, source_of
from server.api.request import op_context, openapi_body
from server.auth import require_api_key
from server.blocks.block import PagedDocument
from server.errors import (
    ImageTooLarge,
    OcrFailed,
    OcrNotConfigured,
    OcrRateLimited,
    PageOutOfRange,
    PageRangeUnsupported,
    TooManyPages,
    UnknownOcrBackend,
    UnreadableFile,
    UnsupportedFormat,
)
from server.services.markdown import CHUNKS
from server.types.common import Encoding, FormatGroup, FormatLabel
from server.types.markdown import ImageMode, MarkdownRequest, MarkdownResponse, OcrOptions, ReadMode
from server.utils.digest import sha256_file
from server.utils.timing import stage

if TYPE_CHECKING:
    from server.factory import Services
    from server.services.detect import Document

# auto reads these with OCR without classifying: images have no text layer, slides read as flat text lose their layout
OCR_ONLY = frozenset({FormatGroup.IMAGE, FormatGroup.PRESENTATION})

logger = logging.getLogger('papyrus.markdown')

router = APIRouter(prefix='/v1', tags=['markdown'], dependencies=[Depends(require_api_key)])


@router.post(
    '/markdown',
    summary='Extract markdown from a document',
    openapi_extra=openapi_body(MarkdownRequest),
    response_model=MarkdownResponse,
    # chunked or blocks file output is the JSON document, documented by the response model
    responses=op_responses(
        {'text/markdown': {'schema': {'type': 'string'}}},
        UnsupportedFormat,
        UnreadableFile,
        ImageTooLarge,
        TooManyPages,
        PageOutOfRange,
        PageRangeUnsupported,
        OcrNotConfigured,
        UnknownOcrBackend,
        OcrFailed,
        OcrRateLimited,
    ),
)
async def markdown(request: Request) -> Response:
    services: Services = request.app.state.services
    async with op_context(request, MarkdownRequest) as op:
        options = op.model.options
        # before the source is read: a wrong name fails also when the document needs no OCR
        backend = services.ocr.resolve(options.ocr.backend if options.ocr else None)
        with stage('materialize'):
            source = await op.source.get(op.workspace)
        name = source.path.name
        with stage('detect'):
            original = await services.detect.detect(source.path)
        # block ids hash the source as received: modernized and converted copies differ on every request
        with stage('hash'):
            sha256 = await asyncio.to_thread(sha256_file, original.path)
        check_shared_file(source, original)
        # todo: for mode=OCR modernize can be skipped, office files are converted to PDF anyway
        with stage('modernize'):
            document = await services.convert.modernize(original, op.workspace)

        pages = options.pages
        # outside PDFs only OCR has pages, and auto must not let the content decide whether a request fails
        paged = pages is not None and document.format.label != FormatLabel.PDF
        ocr_reads = backend is not None and services.ocr.accepts(document.format)
        mode = options.read_mode
        if mode == ReadMode.OCR:
            if backend is None:
                raise OcrNotConfigured('readMode ocr needs an OCR backend, this server has none')
            if not services.ocr.accepts(document.format):
                mode = ReadMode.TEXT  # fallback: formats without pages are read as text
        elif mode == ReadMode.AUTO:
            if backend is None or not services.ocr.accepts(document.format):
                mode = ReadMode.TEXT  # fallback: no backend, or a format without pages
            elif document.format.group in OCR_ONLY:
                mode = ReadMode.OCR  # images, presentations
            elif paged:
                raise _page_range_unsupported(original, options.read_mode, ocr_reads)
            else:
                with stage('classify'):
                    mode = ReadMode.OCR if await services.markdown.needs_ocr(document, pages) else ReadMode.TEXT
        if paged and mode != ReadMode.OCR:
            raise _page_range_unsupported(original, options.read_mode, ocr_reads)

        target = op.workspace.new_file(f'{document.path.stem}.md')
        chunks_target = op.workspace.new_file(f'{document.path.stem}.chunks.json') if options.chunking else None
        document_target = op.workspace.new_file(f'{document.path.stem}.document.json') if options.blocks else None
        # specs/blocks.md, Contract: images take effect only with blocks
        images = options.blocks and options.images == ImageMode.EMBED
        if mode == ReadMode.OCR:
            try:
                with stage('ocr'):
                    result = await services.ocr.read(
                        document,
                        op.workspace,
                        target,
                        options.chunking,
                        chunks_target,
                        pages,
                        backend=backend,
                        sha256=sha256,
                        document_target=document_target,
                        images=images,
                    )
            except TooManyPages as e:
                if options.read_mode != ReadMode.AUTO or paged:
                    raise
                mode = ReadMode.TEXT  # fallback: too long to read with OCR, auto reads it as text
                logger.info('%s, read as text', e.detail)
        if mode == ReadMode.TEXT:
            if not services.markdown.accepts(document.format):
                raise UnsupportedFormat(
                    f'{original.format.mime_type} ({original.format.label}) is not supported for '
                    f'markdown extraction'
                    + (', set readMode to ocr to read images' if original.format.group == FormatGroup.IMAGE else '')
                )
            with stage('markdown'):
                result = await services.markdown.read(
                    document,
                    target,
                    options.chunking,
                    chunks_target,
                    pages,
                    sha256=sha256,
                    document_target=document_target,
                    images=images,
                )

        response = MarkdownResponse(
            source=source_of(name, original, source, **asdict(result)),
            options=options.model_copy(
                update={'read_mode': mode, 'ocr': OcrOptions(backend=backend) if mode == ReadMode.OCR else None}
            ),
            result=result_of(target, FormatLabel.MARKDOWN),
            chunks=CHUNKS.validate_json(chunks_target.read_bytes()) if chunks_target else None,
            document=PagedDocument.model_validate_json(document_target.read_bytes()) if document_target else None,
        )
        return await respond(op, response, target, Encoding.UTF8)


def _page_range_unsupported(original: 'Document', mode: ReadMode, ocr_reads: bool) -> PageRangeUnsupported:
    """specs/liteparse.md, Formats: pages exist for PDFs, and for the other formats only when read with OCR"""
    label = original.format.label
    if ocr_reads and mode != ReadMode.OCR:
        return PageRangeUnsupported(f'pageRange on {label} needs readMode ocr')
    return PageRangeUnsupported(f'pageRange needs a format with pages, {label} has none here')
