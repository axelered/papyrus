from fastapi import APIRouter, Depends, Request, Response

from server.api.output import check_shared_file, op_responses, respond, result_of, source_of
from server.api.render import document_origin
from server.api.request import op_context, openapi_body
from server.auth import require_api_key
from server.errors import UnreadableFile, UnsupportedFormat
from server.services.detect import Format, lookup
from server.types.common import Encoding, FormatLabel
from server.types.convert import ConvertFormat, ConvertRequest, ConvertResponse
from server.utils.timing import stage

_DOCUMENTS = frozenset(
    {ConvertFormat.DOCX, ConvertFormat.ODT, ConvertFormat.TXT, ConvertFormat.HTML, ConvertFormat.PDF}
)
_SPREADSHEETS = frozenset(
    {ConvertFormat.XLSX, ConvertFormat.ODS, ConvertFormat.CSV, ConvertFormat.HTML, ConvertFormat.PDF}
)
_PRESENTATIONS = frozenset({ConvertFormat.PPTX, ConvertFormat.ODP, ConvertFormat.PDF})

# a source converts within its family or to pdf (adr/convert.md); pdf and images are never a source
TARGETS: dict[str, frozenset[ConvertFormat]] = {
    FormatLabel.DOCX: _DOCUMENTS,
    FormatLabel.DOC: _DOCUMENTS,
    FormatLabel.ODT: _DOCUMENTS,
    FormatLabel.RTF: _DOCUMENTS,
    FormatLabel.TXT: _DOCUMENTS,
    FormatLabel.HTML: _DOCUMENTS,
    FormatLabel.XLSX: _SPREADSHEETS,
    FormatLabel.XLS: _SPREADSHEETS,
    FormatLabel.ODS: _SPREADSHEETS,
    FormatLabel.CSV: _SPREADSHEETS,
    FormatLabel.PPTX: _PRESENTATIONS,
    FormatLabel.PPT: _PRESENTATIONS,
    FormatLabel.ODP: _PRESENTATIONS,
}

TEXT_TARGETS = frozenset({ConvertFormat.TXT, ConvertFormat.CSV, ConvertFormat.HTML})

_BINARY = {'schema': {'type': 'string', 'format': 'binary'}}
CONVERT_FILES = {lookup(format).mime_type: _BINARY for format in ConvertFormat}

router = APIRouter(prefix='/v1', tags=['convert'], dependencies=[Depends(require_api_key)])


@router.post(
    '/convert',
    summary='Convert a document to another format of its family or to PDF',
    openapi_extra=openapi_body(ConvertRequest),
    response_model=ConvertResponse,
    responses=op_responses(CONVERT_FILES, UnsupportedFormat, UnreadableFile),
)
async def convert(request: Request) -> Response:
    services = request.app.state.services
    async with op_context(request, ConvertRequest) as op:
        with stage('materialize'):
            source = await op.source.get(op.workspace)
        name = source.path.name
        with stage('detect'):
            document = await services.detect.detect(source.path)
        check_shared_file(source, document)
        format = op.model.options.format
        check_pair(document.format, format)
        target = op.workspace.new_file(f'{document.path.stem}.{format}')
        if document.format.label == FormatLabel.HTML and format == ConvertFormat.PDF:
            # Chromium prints HTML, the same PDF as /v1/render uses (adr/browser.md, HTML to PDF)
            with stage('print'):
                await services.browser.pdf(document_origin(op, document), target, document=document.path)
        else:
            with stage('convert'):
                await services.convert.convert(document.path, target, format)
        reply = ConvertResponse(
            source=source_of(name, document, source),
            options=op.model.options,
            result=result_of(target, format),
        )
        encoding = Encoding.UTF8 if format in TEXT_TARGETS else Encoding.BASE64
        return await respond(op, reply, target, encoding)


def check_pair(source: Format, format: ConvertFormat) -> None:
    label = source.label
    targets = TARGETS.get(label)
    if targets is None:
        raise UnsupportedFormat(f'{source.mime_type} ({label}) is not supported for conversion')
    if label == format:
        raise UnsupportedFormat(f'the document is already {format}')
    if format not in targets:
        raise UnsupportedFormat(f'{label} cannot be converted to {format}')
