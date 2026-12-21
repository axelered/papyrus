import asyncio
import base64
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.types import Receive, Scope, Send

from server.api.request import Op, destination_errors
from server.errors import (
    DeadlineExceeded,
    DestinationFailed,
    FileTooComplex,
    LocationForbidden,
    ProcessingFailed,
    ProcessingTimeout,
    QueueFull,
    SourceFetchFailed,
    SourceForbidden,
    SourceNotFound,
    SourceTooLarge,
    Unauthorized,
    UnknownConnector,
    UnsupportedUri,
)
from server.io.locations import Materialized
from server.io.workspace import Workspace
from server.services.detect import Document, lookup
from server.types.base import ApiModel
from server.types.common import Encoding, Fetch, FormatLabel, ImageFormat, OpResponse, OutputMode, Result, Source
from server.types.pdf import MergeResponse, SplitResponse
from server.utils.openapi import problem_ranges, problem_responses
from server.utils.problem import (
    BadRequest,
    PayloadTooLarge,
    ProblemError,
    UnsupportedMediaType,
    ValidationFailed,
)
from server.utils.timing import stage

_ENVELOPE = frozenset({'source', 'sources', 'options', 'result'})

# errors every operation can return: transport, auth, admission, source and destination, deadline (specs/api.md);
# documented once in the guides and covered by the `4XX` and `5XX` responses, not listed per operation
OP_ERRORS: tuple[type[ProblemError], ...] = (
    BadRequest,
    Unauthorized,
    SourceForbidden,
    LocationForbidden,
    SourceNotFound,
    PayloadTooLarge,
    SourceTooLarge,
    UnsupportedMediaType,
    ValidationFailed,
    UnsupportedUri,
    UnknownConnector,
    FileTooComplex,
    ProcessingFailed,
    ProblemError,
    SourceFetchFailed,
    DestinationFailed,
    QueueFull,
    ProcessingTimeout,
    DeadlineExceeded,
)
IMAGE_FILES = {format.mime_type: {'schema': {'type': 'string', 'format': 'binary'}} for format in ImageFormat}
PDF_FILE = {lookup(FormatLabel.PDF).mime_type: {'schema': {'type': 'string', 'format': 'binary'}}}


def check_shared_file(materialized: Materialized, document: Document) -> None:
    """A resolved share link that returns a web page got a login or access page, never the shared file"""
    link = materialized.fetched.link if materialized.fetched else None
    if link and document.format.label == FormatLabel.HTML:
        raise SourceForbidden(f'{link} link did not return a file, check that the file is shared publicly')


def source_of(name: str, document: Document, materialized: Materialized, **facts: Any) -> Source:
    """`name` is the materialized name, before detection renames the file to its detected extension"""
    value = document.format
    fetched = materialized.fetched
    return Source(
        uri=materialized.uri,
        name=name,
        size=document.path.stat().st_size,
        mime_type=value.mime_type,
        extension=value.extension,
        label=value.label,
        group=value.group,
        fetch=Fetch(url=fetched.url, status=fetched.status, link=fetched.link) if fetched else None,
        **facts,
    )


def result_of(path: Path, label: str, **facts: Any) -> Result:
    """Facts of a produced file; its type comes from the format table, never from detection"""
    value = lookup(label)
    return Result(
        name=path.name,
        size=path.stat().st_size,
        mime_type=value.mime_type,
        extension=value.extension,
        label=value.label,
        group=value.group,
        **facts,
    )


def op_responses(files: Mapping[str, dict[str, Any]], *errors: type[ProblemError]) -> dict[int | str, dict[str, Any]]:
    """OpenAPI responses of an operation: the JSON envelope comes from `response_model`, `files` are the op files"""
    return {
        200: {
            'description': 'The JSON envelope (light with a destination), or the op file for `output=file`',
            'content': dict(files),
            'headers': {
                'Content-Disposition': {'description': 'File name, for `output=file`', 'schema': {'type': 'string'}}
            },
        },
        **error_responses(*errors),
    }


def error_responses(*errors: type[ProblemError]) -> dict[int | str, dict[str, Any]]:
    """OpenAPI responses of the errors of an operation

    Only the statuses of the op's own `errors` are listed, each with every code it can carry (shared ones
    included); every other error falls under the `4XX` and `5XX` ranges.
    """
    statuses = {error.status for error in errors}
    shared = (error for error in OP_ERRORS if error.status in statuses)
    return {**problem_responses(*shared, *errors), **problem_ranges()}


class WorkspaceFileResponse(FileResponse):
    """Removes the workspace once the file is streamed, including when the client disconnects mid-stream"""

    def __init__(self, path: Path, media_type: str, workspace: Workspace):
        super().__init__(path, media_type=media_type, filename=path.name)
        self._workspace = workspace
        workspace.keep()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._workspace.cleanup()


async def respond(op: Op, response: OpResponse | MergeResponse, artifact: Path, encoding: Encoding) -> Response:
    """Builds the reply for `response`, whose result describes `artifact` without content (specs/api.md, Output Modes)

    The op file is the artifact, or the full JSON document when the response has data sections.
    """
    has_data = _has_data(response)
    inline = op.destination is None and op.model.output == OutputMode.JSON
    if has_data or inline:
        update = {'encoding': encoding, 'content': _content(artifact, encoding)}
        response.result = response.result.model_copy(update=update)
    if has_data:
        path = op.workspace.new_file(f'{artifact.stem}.json')
        path.write_text(response.model_dump_json(exclude_none=True), encoding='utf-8')
        file, media_type = result_of(path, FormatLabel.JSON), 'application/json'
    else:
        path, file, media_type = artifact, response.result, _media_type(response.result.mime_type, encoding)

    if op.destination:
        with stage('deliver'):
            delivered = await op.destination.put(path, file.mime_type)
        light = file.model_copy(update={'uri': delivered.uri, 'encoding': None, 'content': None})
        response = type(response).model_validate({**_envelope(response), 'result': light})
        return _json(response)
    if not inline:
        return WorkspaceFileResponse(path, media_type, op.workspace)
    return _json(response)


async def respond_all(op: Op, response: SplitResponse, artifacts: list[Path], archive: str) -> Response:
    """Like `respond` for several results: uploaded, inline in the envelope, or one zip named `archive`"""
    if op.destinations:
        with stage('deliver'):
            # one at a time: after a failure only the results before it are stored (specs/pdf.md, Split)
            uploads = zip(response.results, artifacts, op.destinations, strict=True)
            for index, (result, artifact, destination) in enumerate(uploads):
                with destination_errors(type(op.model), index):
                    result.uri = (await destination.put(artifact, result.mime_type)).uri
        return _json(response)
    if op.model.output == OutputMode.JSON:
        response.results = [
            result.model_copy(update={'encoding': Encoding.BASE64, 'content': _content(artifact, Encoding.BASE64)})
            for result, artifact in zip(response.results, artifacts, strict=True)
        ]
        return _json(response)
    path = op.workspace.new_file(archive)
    with stage('zip'):
        await asyncio.to_thread(_zip, artifacts, path)
    return WorkspaceFileResponse(path, 'application/zip', op.workspace)


def _zip(artifacts: list[Path], target: Path) -> None:
    """Stored, PDFs are already compressed; each file is removed once added so the workspace holds one copy"""
    with zipfile.ZipFile(target, 'w') as archive:
        for artifact in artifacts:
            archive.write(artifact, artifact.name)
            artifact.unlink()


def _content(path: Path, encoding: Encoding) -> str:
    if encoding == Encoding.UTF8:
        return path.read_text(encoding='utf-8')
    return base64.b64encode(path.read_bytes()).decode('ascii')


def _media_type(mime_type: str, encoding: Encoding) -> str:
    return f'{mime_type}; charset=utf-8' if encoding == Encoding.UTF8 and mime_type.startswith('text/') else mime_type


def _has_data(response: ApiModel) -> bool:
    return any(getattr(response, name) is not None for name in type(response).model_fields if name not in _ENVELOPE)


def _envelope(response: ApiModel) -> dict[str, Any]:
    """The fixed keys only; data sections stay behind with the heavy content"""
    return {name: getattr(response, name) for name in _ENVELOPE & type(response).model_fields.keys()}


def _json(response: ApiModel) -> JSONResponse:
    return JSONResponse(response.model_dump(mode='json', exclude_none=True))
