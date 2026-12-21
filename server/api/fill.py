from fastapi import APIRouter, Depends, Request, Response

from server.api.output import check_shared_file, op_responses, respond, result_of, source_of
from server.api.request import op_context, openapi_body
from server.auth import require_api_key
from server.errors import InvalidFormValues, UnreadableFile, UnsupportedForm, UnsupportedFormat
from server.io.workspace import MAX_NAME
from server.services.detect import lookup
from server.types.common import Encoding, FormatLabel
from server.types.form import FillRequest, FillResponse
from server.utils.timing import stage

_SUFFIX = '-filled.pdf'
_PDF = {lookup(FormatLabel.PDF).mime_type: {'schema': {'type': 'string', 'format': 'binary'}}}

router = APIRouter(prefix='/v1', tags=['fill'], dependencies=[Depends(require_api_key)])


@router.post(
    '/fill',
    summary='Fill the form of a PDF',
    openapi_extra=openapi_body(FillRequest),
    response_model=FillResponse,
    responses=op_responses(_PDF, UnsupportedFormat, UnreadableFile, UnsupportedForm, InvalidFormValues),
)
async def fill(request: Request) -> Response:
    services = request.app.state.services
    async with op_context(request, FillRequest) as op:
        with stage('materialize'):
            source = await op.source.get(op.workspace)
        name = source.path.name
        with stage('detect'):
            document = await services.detect.detect(source.path)
        check_shared_file(source, document)
        if document.format.label != FormatLabel.PDF:
            raise UnsupportedFormat(f'only a pdf form can be filled, the source is {document.format.label}')
        target = op.workspace.new_file(f'{document.path.stem[: MAX_NAME - len(_SUFFIX)]}{_SUFFIX}')
        with stage('form'):
            page_count = await services.pdf.fill_form(document.path, op.model.values, target)
        reply = FillResponse(
            source=source_of(name, document, source, page_count=page_count),
            options=op.model.options,
            result=result_of(target, FormatLabel.PDF, page_count=page_count),
        )
        return await respond(op, reply, target, Encoding.BASE64)
