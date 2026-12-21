import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager, AsyncExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from server.config import Config
from server.errors import DeadlineExceeded, UnsupportedUri
from server.io.locations import HttpLocation, Location
from server.io.resolver import PART_SCHEME, Direction, Resolver
from server.io.workspace import Workspace
from server.services.detect import Document
from server.types.common import BaseRequest
from server.utils.body import JSON, MULTIPART, read_body
from server.utils.openapi import components
from server.utils.problem import located
from server.utils.timing import stage

DEFAULT_PART = 'file'
METADATA_FIELD = 'metadata'

_MAX_FILE_PARTS = 8

# reserved name that never resolves, so relative references of uploaded HTML fail at the proxy
DOCUMENT_ORIGIN = 'http://document.invalid'


@dataclass
class Op[M: BaseRequest]:
    model: M
    parts: dict[str, Path]
    workspace: Workspace
    sources: list[Location]
    destinations: list[Location] = field(default_factory=list)

    @property
    def source(self) -> Location:
        """The only source of every op but merge"""
        return self.sources[0]

    @property
    def destination(self) -> Location | None:
        """The only destination of an op with one result"""
        return self.destinations[0] if self.destinations else None


@asynccontextmanager
async def op_context[M: BaseRequest](request: Request, model: type[M]) -> AsyncIterator[Op[M]]:
    """Admission slot, workspace and deadline around one operation; parses the body and resolves its locations

    Locations are resolved before any processing, so a bad source or destination never wastes work.
    """
    config: Config = request.app.state.config
    resolver: Resolver = request.app.state.resolver
    with request.app.state.admission.slot(), Workspace(config.limits.tmp_dir) as workspace:
        deadline = asyncio.timeout(config.limits.deadline)
        try:
            async with deadline, AsyncExitStack() as stack:
                with stage('parse'):
                    parsed, parts = await parse_body(request, model, workspace, int(config.limits.max_file_size))
                    if parsed.navigated:
                        sources = [resolver.page(locator) for locator in parsed.locators]
                    else:
                        sources = []
                        for index, locator in enumerate(parsed.locators):
                            with source_errors(model, index):
                                sources.append(_enter(stack, resolver.resolve(locator, parts, Direction.SOURCE)))
                    destinations = []
                    for index, locator in enumerate(parsed.destinations):
                        with destination_errors(model, index):
                            destinations.append(_enter(stack, resolver.resolve(locator, parts, Direction.DESTINATION)))
                yield Op(parsed, parts, workspace, sources, destinations)
        except TimeoutError as e:
            if deadline.expired():
                raise DeadlineExceeded(f'request exceeded {config.limits.deadline}s') from e
            raise


async def parse_body[M: BaseRequest](
    request: Request, model: type[M], workspace: Workspace, max_size: int
) -> tuple[M, dict[str, Path]]:
    """The validated model and the file parts saved in the workspace"""
    body = await read_body(
        request,
        new_file=workspace.new_file,
        data_field=METADATA_FIELD,
        max_file_size=max_size,
        max_files=max(_MAX_FILE_PARTS, model.max_sources),
    )
    data = body.data
    single = model.max_sources == 1
    if single and body.content_type == MULTIPART and 'source' not in data and DEFAULT_PART in body.files:
        data['source'] = f'{PART_SCHEME}://{DEFAULT_PART}'
    try:
        # camelCase only on the wire; Python names stay valid for constructors in code
        parsed = model.model_validate(data, by_alias=True, by_name=False)
    except ValidationError as e:
        raise RequestValidationError(e.errors()) from e
    if body.content_type == JSON:
        for index, locator in enumerate(parsed.locators):
            if isinstance(locator, str) and locator.startswith(f'{PART_SCHEME}://'):
                with source_errors(model, index):
                    raise UnsupportedUri('file:// sources require multipart/form-data')
    return parsed, body.files


def source_errors(model: type[BaseRequest], index: int) -> AbstractContextManager[None]:
    """Names the source in the problems it causes, when the request has several"""
    return located(f'sources[{index}]') if model.max_sources > 1 else nullcontext()


def destination_errors(model: type[BaseRequest], index: int) -> AbstractContextManager[None]:
    """Names the item whose destination causes a problem, when the request has a list of them"""
    return located(f'{model.destination_list}[{index}]') if model.destination_list else nullcontext()


def document_origin(op: Op, document: Document) -> str:
    """A fetched page keeps its URL so relative links resolve, anything else gets the synthetic document origin"""
    if isinstance(op.source, HttpLocation):
        return op.source.url
    return f'{DOCUMENT_ORIGIN}/{quote(document.path.name)}'


def _enter(stack: AsyncExitStack, location: Location) -> Location:
    stack.push_async_callback(location.aclose)
    return location


def openapi_body(model: type[BaseRequest]) -> dict[str, Any]:
    """Documents both transports; the request is parsed manually so FastAPI cannot infer it"""
    ref = components.ref(model)
    part = {'type': 'string', 'format': 'binary'}
    if model.max_sources > 1:
        metadata = 'The request as JSON; each uploaded source is file://<part>'
        parts = {'additionalProperties': {**part, 'description': 'A source document, under any part name'}}
        files = {}
    else:
        metadata = 'The request as JSON; source defaults to file://file'
        parts = {}
        files = {DEFAULT_PART: {**part, 'description': 'The source document'}}
    return {
        'requestBody': {
            'required': True,
            'content': {
                'application/json': {'schema': ref},
                'multipart/form-data': {
                    'schema': {
                        'type': 'object',
                        'properties': {
                            METADATA_FIELD: {**ref, 'description': metadata},
                            **files,
                        },
                        **parts,
                    },
                    'encoding': {METADATA_FIELD: {'contentType': 'application/json'}},
                },
            },
        }
    }
