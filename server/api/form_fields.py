from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from server.api.output import check_shared_file, error_responses, source_of
from server.api.request import op_context, openapi_body
from server.auth import require_api_key
from server.errors import UnreadableFile, UnsupportedForm, UnsupportedFormat
from server.types.common import FormatLabel
from server.types.form import FormFieldsRequest, FormFieldsResponse
from server.utils.timing import stage

router = APIRouter(prefix='/v1', tags=['form-fields'], dependencies=[Depends(require_api_key)])


@router.post(
    '/form-fields',
    summary='List the form fields of a PDF',
    openapi_extra=openapi_body(FormFieldsRequest),
    response_model=FormFieldsResponse,
    responses={
        200: {'description': 'Source facts and form fields'},
        **error_responses(UnsupportedFormat, UnreadableFile, UnsupportedForm),
    },
)
async def form_fields(request: Request) -> JSONResponse:
    services = request.app.state.services
    async with op_context(request, FormFieldsRequest) as op:
        with stage('materialize'):
            source = await op.source.get(op.workspace)
        name = source.path.name
        with stage('detect'):
            document = await services.detect.detect(source.path)
        check_shared_file(source, document)
        if document.format.label != FormatLabel.PDF:
            raise UnsupportedFormat(f'only a pdf has form fields to read, the source is {document.format.label}')
        with stage('form'):
            fields, page_count = await services.pdf.form_fields(document.path)
        response = FormFieldsResponse(
            source=source_of(name, document, source, page_count=page_count),
            options=op.model.options,
            form_fields=fields,
        )
        return JSONResponse(response.model_dump(mode='json', exclude_none=True))
