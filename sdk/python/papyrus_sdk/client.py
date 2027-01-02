from asyncio import sleep as async_sleep
from collections.abc import Mapping, Sequence
from time import sleep
from types import TracebackType
from typing import Any, Literal, Self, TypeVar

import httpx

from papyrus_sdk import wire
from papyrus_sdk.errors import APIError, PapyrusError
from papyrus_sdk.models import (
    ApiModel,
    ChunkingOptions,
    ConvertFormat,
    ConvertResponse,
    CutRange,
    CutResponse,
    FillResponse,
    Fit,
    FormFieldsResponse,
    ImageFormat,
    ImageMode,
    InspectResponse,
    Locator,
    MarkdownResponse,
    MergeResponse,
    OcrOptions,
    ReadMode,
    RenderResponse,
    ScreenshotResponse,
    StatusResponse,
    ThumbnailResponse,
    WaitUntil,
)

M = TypeVar('M', bound=ApiModel)

ImageFormatName = ImageFormat | Literal['png', 'jpeg', 'webp']
ReadModeName = ReadMode | Literal['text', 'auto', 'ocr']
ImageModeName = ImageMode | Literal['omit', 'embed']
FitName = Fit | Literal['contain', 'cover']
ConvertFormatName = ConvertFormat | Literal['pdf', 'docx', 'xlsx', 'pptx', 'odt', 'ods', 'odp', 'html', 'txt', 'csv']
WaitUntilName = WaitUntil | Literal['load', 'domcontentloaded', 'networkidle']
FormValue = str | bool | list[str]
Timeout = float | httpx.Timeout


class Papyrus:
    """Synchronous client

    Every operation takes one document (`merge` a list of them), in one of three forms:
    - positional: a URI when the string contains `://`, otherwise a local path; bytes and binary files are uploaded;
      a location object is sent as the source
    - `source=`: a URI, sent as is. Use it for strings coming from users or LLMs: it never reads the local disk.
      Internal services may also pass an `S3Locator` or `S3PresignedLocator`, when the server enables them
    - `file=`: an upload, as a path, bytes or binary file (always sent from its beginning)

    Options left to None take the server defaults.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: Timeout = wire.DEFAULT_TIMEOUT,
        max_retries: int = 2,
        http_client: httpx.Client | None = None,
    ):
        """`base_url` and `api_key` default to PAPYRUS_BASE_URL and PAPYRUS_API_KEY

        `timeout` must exceed the server's `limits.deadline`; it applies to `http_client` too, which stays open on
        close().
        """
        self._settings = wire.Settings.resolve(base_url, api_key, timeout, max_retries)
        self._owned = http_client is None
        self._http = http_client or httpx.Client(limits=wire.LIMITS)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._owned:
            self._http.close()

    def markdown(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        read_mode: ReadModeName | None = None,
        page_range: str | None = None,
        ocr: OcrOptions | None = None,
        chunking: ChunkingOptions | None = None,
        blocks: bool | None = None,
        images: ImageModeName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> MarkdownResponse:
        """Markdown of a document or web page, from its text or page images per `read_mode`, chunked with `chunking`

        `page_range` reads only those pages, from 1 (`"1-5,8"`): PDFs in every mode, other paged formats with `ocr`.
        `ocr` names the OCR backend that reads the pages, `read_mode` still decides whether OCR runs.
        `blocks` adds `document`, the pages as typed blocks with offsets and, for PDFs and Mistral OCR, bounding boxes;
        `images="embed"` puts the image bytes in it.
        """
        target = wire.resolve_input(document, source, file, filename, disk=True)
        options = {
            'read_mode': read_mode,
            'page_range': page_range,
            'ocr': ocr,
            'chunking': chunking,
            'blocks': blocks,
            'images': images,
        }
        return self._send(wire.op_call('/v1/markdown', MarkdownResponse, target, options, destination), timeout)

    def render(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        page: int | None = None,
        width: int | None = None,
        height: int | None = None,
        dpi: int | None = None,
        format: ImageFormatName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> RenderResponse:
        """One page or image frame at a readable size"""
        target = wire.resolve_input(document, source, file, filename, disk=True)
        options = {'page': page, 'width': width, 'height': height, 'dpi': dpi, 'format': format}
        return self._send(wire.op_call('/v1/render', RenderResponse, target, options, destination), timeout)

    def thumbnail(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        page: int | None = None,
        width: int | None = None,
        height: int | None = None,
        fit: FitName | None = None,
        format: ImageFormatName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> ThumbnailResponse:
        """One page, image or web page fitted into a box"""
        target = wire.resolve_input(document, source, file, filename, disk=True)
        options = {'page': page, 'width': width, 'height': height, 'fit': fit, 'format': format}
        return self._send(wire.op_call('/v1/thumbnail', ThumbnailResponse, target, options, destination), timeout)

    def screenshot(
        self,
        url: str,
        *,
        width: int | None = None,
        height: int | None = None,
        full_page: bool | None = None,
        scale: int | None = None,
        wait_until: WaitUntilName | None = None,
        delay: int | None = None,
        format: ImageFormatName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> ScreenshotResponse:
        """A web page captured in headless Chromium"""
        options = {
            'width': width,
            'height': height,
            'full_page': full_page,
            'scale': scale,
            'wait_until': wait_until,
            'delay': delay,
            'format': format,
        }
        return self._send(wire.op_call('/v1/screenshot', ScreenshotResponse, url, options, destination), timeout)

    def convert(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        format: ConvertFormatName,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> ConvertResponse:
        """The document in another format of its family (document, spreadsheet, presentation) or in `pdf`"""
        target = wire.resolve_input(document, source, file, filename, disk=True)
        options = {'format': format}
        return self._send(wire.op_call('/v1/convert', ConvertResponse, target, options, destination), timeout)

    def cut(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        ranges: Sequence[str | CutRange],
        timeout: Timeout | None = None,
    ) -> CutResponse:
        """One PDF per page range of a PDF, in `ranges` order

        A range lists pages from 1 (`"1-3,7"`), always taken in document order; ranges may overlap and repeat.
        With a `CutRange` the server writes each file to its `destination`, and the results have no content.
        """
        target = wire.resolve_input(document, source, file, filename, disk=True)
        items = wire.page_ranges(ranges)
        return self._send(wire.op_call('/v1/cut', CutResponse, target, {}, ranges=items), timeout)

    def merge(
        self,
        documents: Sequence[wire.File | Locator | wire.MergeSource],
        *,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> MergeResponse:
        """One PDF with the pages of several, in `documents` order

        A document is anything the other operations take, or a `MergeSource` to choose its pages or name it. List it
        more than once to reorder its pages.
        """
        return self._send(wire.merge_call(documents, destination, disk=True), timeout)

    def inspect(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        timeout: Timeout | None = None,
    ) -> InspectResponse:
        """Detected format and checks of a document, without processing it"""
        target = wire.resolve_input(document, source, file, filename, disk=True)
        return self._send(wire.op_call('/v1/inspect', InspectResponse, target, {}), timeout)

    def form_fields(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        timeout: Timeout | None = None,
    ) -> FormFieldsResponse:
        """The fields of a PDF form, with their values, options and places on the pages"""
        target = wire.resolve_input(document, source, file, filename, disk=True)
        return self._send(wire.op_call('/v1/form-fields', FormFieldsResponse, target, {}), timeout)

    def fill(
        self,
        document: wire.File | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: wire.File | None = None,
        filename: str | None = None,
        values: Mapping[str, FormValue],
        flatten: bool | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> FillResponse:
        """The PDF with `values` in its form fields, by the full names `form_fields` lists

        A text, a choice and a radio group take a string, a checkbox a bool and a multiple choice a list. Nothing is
        filled unless every value fits its field. `flatten` turns the form into page content.
        """
        target = wire.resolve_input(document, source, file, filename, disk=True)
        options = {'flatten': flatten}
        call = wire.op_call('/v1/fill', FillResponse, target, options, destination, values=dict(values))
        return self._send(call, timeout)

    def health(self) -> StatusResponse:
        """Raises unless the server is up; a public route, the API key is not verified"""
        return self._attempt(wire.HEALTH, {}, wire.timeout_of(wire.PROBE_TIMEOUT))

    def ready(self) -> bool:
        """False when the server is at capacity, raises when it is unreachable; the API key is not verified"""
        try:
            self._attempt(wire.READY, {}, wire.timeout_of(wire.PROBE_TIMEOUT))
        except APIError as e:
            if e.code == 'not_ready':
                return False
            raise
        return True

    def _send(self, call: wire.Call[M], timeout: Timeout | None) -> M:
        limit = self._settings.timeout if timeout is None else wire.timeout_of(timeout)
        attempt = 0
        with call.content() as content:
            while True:
                try:
                    return self._attempt(call, content, limit)
                except PapyrusError as e:
                    if attempt >= self._settings.max_retries or not wire.retryable(e):
                        raise
                    delay = wire.wait(attempt, e)
                sleep(delay)
                attempt += 1

    def _attempt(self, call: wire.Call[M], content: dict[str, Any], timeout: httpx.Timeout) -> M:
        settings = self._settings
        try:
            request = self._http.build_request(
                call.method, settings.base_url + call.path, headers=settings.headers(), timeout=timeout, **content
            )
            response = self._http.send(request, follow_redirects=False)
        except httpx.HTTPError as e:
            raise wire.connection_error(e) from e
        return wire.parse(call, response)


class AsyncPapyrus:
    """Asynchronous client, on asyncio

    Same operations as `Papyrus`, but it never reads the local disk: besides URIs (positional with `://`, or
    `source=`) and location objects it uploads only bytes, anything else raises NotImplementedError.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        timeout: Timeout = wire.DEFAULT_TIMEOUT,
        max_retries: int = 2,
        http_client: httpx.AsyncClient | None = None,
    ):
        """`base_url` and `api_key` default to PAPYRUS_BASE_URL and PAPYRUS_API_KEY

        `timeout` must exceed the server's `limits.deadline`; it applies to `http_client` too, which stays open on
        aclose().
        """
        self._settings = wire.Settings.resolve(base_url, api_key, timeout, max_retries)
        self._owned = http_client is None
        self._http = http_client or httpx.AsyncClient(limits=wire.LIMITS)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owned:
            await self._http.aclose()

    async def markdown(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        read_mode: ReadModeName | None = None,
        page_range: str | None = None,
        ocr: OcrOptions | None = None,
        chunking: ChunkingOptions | None = None,
        blocks: bool | None = None,
        images: ImageModeName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> MarkdownResponse:
        """Markdown of a document or web page, from its text or page images per `read_mode`, chunked with `chunking`

        `page_range` reads only those pages, from 1 (`"1-5,8"`): PDFs in every mode, other paged formats with `ocr`.
        `ocr` names the OCR backend that reads the pages, `read_mode` still decides whether OCR runs.
        `blocks` adds `document`, the pages as typed blocks with offsets and, for PDFs and Mistral OCR, bounding boxes;
        `images="embed"` puts the image bytes in it.
        """
        target = wire.resolve_input(document, source, file, filename, disk=False)
        options = {
            'read_mode': read_mode,
            'page_range': page_range,
            'ocr': ocr,
            'chunking': chunking,
            'blocks': blocks,
            'images': images,
        }
        return await self._send(wire.op_call('/v1/markdown', MarkdownResponse, target, options, destination), timeout)

    async def render(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        page: int | None = None,
        width: int | None = None,
        height: int | None = None,
        dpi: int | None = None,
        format: ImageFormatName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> RenderResponse:
        """One page or image frame at a readable size"""
        target = wire.resolve_input(document, source, file, filename, disk=False)
        options = {'page': page, 'width': width, 'height': height, 'dpi': dpi, 'format': format}
        return await self._send(wire.op_call('/v1/render', RenderResponse, target, options, destination), timeout)

    async def thumbnail(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        page: int | None = None,
        width: int | None = None,
        height: int | None = None,
        fit: FitName | None = None,
        format: ImageFormatName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> ThumbnailResponse:
        """One page, image or web page fitted into a box"""
        target = wire.resolve_input(document, source, file, filename, disk=False)
        options = {'page': page, 'width': width, 'height': height, 'fit': fit, 'format': format}
        return await self._send(wire.op_call('/v1/thumbnail', ThumbnailResponse, target, options, destination), timeout)

    async def screenshot(
        self,
        url: str,
        *,
        width: int | None = None,
        height: int | None = None,
        full_page: bool | None = None,
        scale: int | None = None,
        wait_until: WaitUntilName | None = None,
        delay: int | None = None,
        format: ImageFormatName | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> ScreenshotResponse:
        """A web page captured in headless Chromium"""
        options = {
            'width': width,
            'height': height,
            'full_page': full_page,
            'scale': scale,
            'wait_until': wait_until,
            'delay': delay,
            'format': format,
        }
        return await self._send(wire.op_call('/v1/screenshot', ScreenshotResponse, url, options, destination), timeout)

    async def convert(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        format: ConvertFormatName,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> ConvertResponse:
        """The document in another format of its family (document, spreadsheet, presentation) or in `pdf`"""
        target = wire.resolve_input(document, source, file, filename, disk=False)
        options = {'format': format}
        return await self._send(wire.op_call('/v1/convert', ConvertResponse, target, options, destination), timeout)

    async def cut(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        ranges: Sequence[str | CutRange],
        timeout: Timeout | None = None,
    ) -> CutResponse:
        """One PDF per page range of a PDF, in `ranges` order

        A range lists pages from 1 (`"1-3,7"`), always taken in document order; ranges may overlap and repeat.
        With a `CutRange` the server writes each file to its `destination`, and the results have no content.
        """
        target = wire.resolve_input(document, source, file, filename, disk=False)
        items = wire.page_ranges(ranges)
        return await self._send(wire.op_call('/v1/cut', CutResponse, target, {}, ranges=items), timeout)

    async def merge(
        self,
        documents: Sequence[str | bytes | Locator | wire.MergeSource],
        *,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> MergeResponse:
        """One PDF with the pages of several, in `documents` order

        A document is anything the other operations take, or a `MergeSource` to choose its pages or name it. List it
        more than once to reorder its pages.
        """
        return await self._send(wire.merge_call(documents, destination, disk=False), timeout)

    async def inspect(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        timeout: Timeout | None = None,
    ) -> InspectResponse:
        """Detected format and checks of a document, without processing it"""
        target = wire.resolve_input(document, source, file, filename, disk=False)
        return await self._send(wire.op_call('/v1/inspect', InspectResponse, target, {}), timeout)

    async def form_fields(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        timeout: Timeout | None = None,
    ) -> FormFieldsResponse:
        """The fields of a PDF form, with their values, options and places on the pages"""
        target = wire.resolve_input(document, source, file, filename, disk=False)
        return await self._send(wire.op_call('/v1/form-fields', FormFieldsResponse, target, {}), timeout)

    async def fill(
        self,
        document: str | bytes | Locator | None = None,
        /,
        *,
        source: str | Locator | None = None,
        file: bytes | None = None,
        filename: str | None = None,
        values: Mapping[str, FormValue],
        flatten: bool | None = None,
        destination: str | Locator | None = None,
        timeout: Timeout | None = None,
    ) -> FillResponse:
        """The PDF with `values` in its form fields, by the full names `form_fields` lists

        A text, a choice and a radio group take a string, a checkbox a bool and a multiple choice a list. Nothing is
        filled unless every value fits its field. `flatten` turns the form into page content.
        """
        target = wire.resolve_input(document, source, file, filename, disk=False)
        options = {'flatten': flatten}
        call = wire.op_call('/v1/fill', FillResponse, target, options, destination, values=dict(values))
        return await self._send(call, timeout)

    async def health(self) -> StatusResponse:
        """Raises unless the server is up; a public route, the API key is not verified"""
        return await self._attempt(wire.HEALTH, {}, wire.timeout_of(wire.PROBE_TIMEOUT))

    async def ready(self) -> bool:
        """False when the server is at capacity, raises when it is unreachable; the API key is not verified"""
        try:
            await self._attempt(wire.READY, {}, wire.timeout_of(wire.PROBE_TIMEOUT))
        except APIError as e:
            if e.code == 'not_ready':
                return False
            raise
        return True

    async def _send(self, call: wire.Call[M], timeout: Timeout | None) -> M:
        limit = self._settings.timeout if timeout is None else wire.timeout_of(timeout)
        attempt = 0
        with call.content() as content:
            while True:
                try:
                    return await self._attempt(call, content, limit)
                except PapyrusError as e:
                    if attempt >= self._settings.max_retries or not wire.retryable(e):
                        raise
                    delay = wire.wait(attempt, e)
                await async_sleep(delay)
                attempt += 1

    async def _attempt(self, call: wire.Call[M], content: dict[str, Any], timeout: httpx.Timeout) -> M:
        settings = self._settings
        try:
            request = self._http.build_request(
                call.method, settings.base_url + call.path, headers=settings.headers(), timeout=timeout, **content
            )
            response = await self._http.send(request, follow_redirects=False)
        except httpx.HTTPError as e:
            raise wire.connection_error(e) from e
        return wire.parse(call, response)
