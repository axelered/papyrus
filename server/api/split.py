from fastapi import APIRouter, Depends, Request, Response

from server.api.output import check_shared_file, op_responses, respond_all, result_of, source_of
from server.api.request import op_context, openapi_body
from server.auth import require_api_key
from server.errors import PageOutOfRange, ResultTooLarge, UnreadableFile, UnsupportedFormat
from server.io.workspace import MAX_NAME
from server.types.common import FormatLabel
from server.types.pdf import SplitRequest, SplitResponse, SplitResult
from server.utils.pages import PageRange
from server.utils.timing import stage

# results over this many times `limits.max_file_size` in total are refused (specs/pdf.md, Limits and Errors)
RESULTS_FACTOR = 2
# longest range kept in a file name, and the room left for ` (100).pdf`
_RANGE_NAME = 48
_SUFFIX_NAME = 10

_ZIP = {'application/zip': {'schema': {'type': 'string', 'format': 'binary'}}}

router = APIRouter(prefix='/v1', tags=['split'], dependencies=[Depends(require_api_key)])


@router.post(
    '/split',
    summary='Cut a PDF into one file per page range',
    openapi_extra=openapi_body(SplitRequest),
    response_model=SplitResponse,
    responses=op_responses(_ZIP, UnsupportedFormat, UnreadableFile, PageOutOfRange, ResultTooLarge),
)
async def split(request: Request) -> Response:
    services = request.app.state.services
    async with op_context(request, SplitRequest) as op:
        with stage('materialize'):
            source = await op.source.get(op.workspace)
        name = source.path.name
        with stage('detect'):
            document = await services.detect.detect(source.path)
        check_shared_file(source, document)
        if document.format.label != FormatLabel.PDF:
            raise UnsupportedFormat(f'only a pdf can be split, the source is {document.format.label}')
        stem = document.path.stem
        ranges = [item.pages for item in op.model.ranges]
        files = [op.workspace.new_file(file_name) for file_name in result_names(stem, ranges)]
        cuts = list(zip(ranges, files, strict=True))
        max_total = RESULTS_FACTOR * int(request.app.state.config.limits.max_file_size)
        with stage('split'):
            page_count = await services.pdf.split(document.path, cuts, max_total)
        results = [
            SplitResult(
                **dict(result_of(file, FormatLabel.PDF, page_count=len(list(pages.numbers(page_count))))),
                page_range=str(pages),
            )
            for pages, file in cuts
        ]
        reply = SplitResponse(
            source=source_of(name, document, source, page_count=page_count),
            options=op.model.options,
            results=results,
        )
        return await respond_all(op, reply, files, f'{stem}.zip')


def result_names(stem: str, ranges: list[PageRange]) -> list[str]:
    """`<stem>-<range>.pdf` with commas as `_`, unique and short enough to never be cut by the Workspace"""
    names: list[str] = []
    for pages in ranges:
        label = str(pages).replace(',', '_')
        if len(label) > _RANGE_NAME:
            # never through a number, which would name another page
            label = label[:_RANGE_NAME].rpartition('_')[0]
        base = f'{stem[: MAX_NAME - _SUFFIX_NAME - len(label) - 1]}-{label}'
        # ` (2)` and not `-2`, which would read as another range
        name, copy = f'{base}.pdf', 1
        while name in names:
            copy += 1
            name = f'{base} ({copy}).pdf'
        names.append(name)
    return names
