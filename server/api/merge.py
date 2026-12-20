from pathlib import Path

from fastapi import APIRouter, Depends, Request, Response

from server.api.output import check_shared_file, op_responses, respond, result_of, source_of
from server.api.request import Op, op_context, openapi_body, source_errors
from server.auth import require_api_key
from server.errors import PageOutOfRange, SourceTooLarge, UnreadableFile, UnsupportedFormat
from server.io.locations import Materialized
from server.io.workspace import MAX_NAME
from server.services.detect import Document, lookup
from server.types.common import Encoding, FormatLabel
from server.types.pdf import MergedSource, MergeRequest, MergeResponse
from server.utils.timing import stage

_SUFFIX = '-merged.pdf'
_PDF = {lookup(FormatLabel.PDF).mime_type: {'schema': {'type': 'string', 'format': 'binary'}}}

router = APIRouter(prefix='/v1', tags=['merge'], dependencies=[Depends(require_api_key)])


@router.post(
    '/merge',
    summary='Join pages of several PDFs into one',
    openapi_extra=openapi_body(MergeRequest),
    response_model=MergeResponse,
    responses=op_responses(_PDF, UnsupportedFormat, UnreadableFile, PageOutOfRange),
)
async def merge(request: Request) -> Response:
    services = request.app.state.services
    async with op_context(request, MergeRequest) as op:
        with stage('materialize'):
            sources = await _materialize(op, int(request.app.state.config.limits.max_file_size))
        names = [source.path.name for source in sources]
        # by path: detection renames the file, and one part can be listed more than once
        documents: dict[Path, Document] = {}
        with stage('detect'):
            for index, source in enumerate(sources):
                with source_errors(MergeRequest, index):
                    if source.path not in documents:
                        documents[source.path] = await services.detect.detect(source.path)
                    document = documents[source.path]
                    check_shared_file(source, document)
                    if document.format.label != FormatLabel.PDF:
                        raise UnsupportedFormat(f'only pdfs can be merged, the source is {document.format.label}')
        files = [documents[source.path] for source in sources]
        target = op.workspace.new_file(f'{files[0].path.stem[: MAX_NAME - len(_SUFFIX)]}{_SUFFIX}')
        ranges = [item.pages for item in op.model.sources]
        with stage('merge'):
            counts = await services.pdf.merge(
                [(document.path, pages) for document, pages in zip(files, ranges, strict=True)], target
            )
        page_count = sum(
            count if pages is None else len(list(pages.numbers(count)))
            for count, pages in zip(counts, ranges, strict=True)
        )
        reply = MergeResponse(
            sources=[
                MergedSource(
                    **dict(source_of(name, document, source, page_count=count)),
                    page_range=None if pages is None else str(pages),
                )
                for name, document, source, count, pages in zip(names, files, sources, counts, ranges, strict=True)
            ],
            options=op.model.options,
            result=result_of(target, FormatLabel.PDF, page_count=page_count),
        )
        return await respond(op, reply, target, Encoding.BASE64)


async def _materialize(op: Op[MergeRequest], max_total: int) -> list[Materialized]:
    """One source at a time, so the workspace never holds much more than `max_total` bytes of them"""
    sources, total = [], 0
    for index, location in enumerate(op.sources):
        with source_errors(MergeRequest, index):
            source = await location.get(op.workspace)
        total += source.path.stat().st_size
        if total > max_total:
            raise SourceTooLarge(f'sources exceed {max_total} bytes in total')
        sources.append(source)
    return sources
