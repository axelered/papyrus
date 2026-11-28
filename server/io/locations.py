import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fsspec import AbstractFileSystem
from fsspec.asyn import sync
from s3fs import S3FileSystem

from server.errors import DestinationFailed, SourceFetchFailed, SourceNotFound, SourceTooLarge
from server.io.http import Fetched, HttpFetcher
from server.io.workspace import Workspace
from server.types.storage import S3Connection
from server.utils.problem import ProblemError

logger = logging.getLogger('papyrus.locations')


@dataclass(frozen=True)
class Materialized:
    path: Path
    uri: str  # display form of the source, for `source.uri`
    fetched: Fetched | None = None  # set only for http(s) sources


@dataclass(frozen=True)
class Delivered:
    uri: str  # display form of the destination, for `result.uri`
    size: int


class Location:
    """A resolved source or destination; each storage type reports its own facts (adr/architecture.md, Locations)

    `display` never carries secrets: it is used in responses, logs and problem details.
    """

    readable = False
    writable = False

    def __init__(self, display: str):
        self.display = display

    async def get(self, workspace: Workspace) -> Materialized:
        raise NotImplementedError

    async def put(self, path: Path, mime_type: str) -> Delivered:
        raise NotImplementedError

    async def aclose(self) -> None:
        pass


class PartLocation(Location):
    """A multipart file part, already in the workspace"""

    readable = True

    def __init__(self, display: str, path: Path):
        super().__init__(display)
        self._path = path

    async def get(self, workspace: Workspace) -> Materialized:
        return Materialized(self._path, self.display)


class HttpLocation(Location):
    """An http(s) URL behind the SSRF-guarded fetcher"""

    readable = True

    def __init__(self, url: str, http: HttpFetcher):
        super().__init__(url)
        self.url = url
        self._http = http

    async def get(self, workspace: Workspace) -> Materialized:
        fetched = await self._http.fetch(self.url, workspace)
        return Materialized(fetched.path, self.display, fetched)


def s3_filesystem(connection: S3Connection, *, inline: bool = False) -> AbstractFileSystem:
    """s3fs over a connection; without keys a connector uses the ambient credentials (IAM role, env), an inline
    connection is anonymous, so a request never borrows the container's identity

    Inline filesystems skip the fsspec instance cache, which would share one caller's client with another.
    """
    options: dict[str, Any] = {}
    if connection.endpoint:
        options['endpoint_url'] = connection.endpoint
    if connection.region:
        options['client_kwargs'] = {'region_name': connection.region}
    if connection.has_keys:
        options.update(key=connection.access_key_id, secret=connection.secret_access_key)
        options['token'] = connection.session_token
    elif inline:
        options['anon'] = True
    if inline:
        options['skip_instance_cache'] = True
    return S3FileSystem(**options)


def s3_display(connection: S3Connection, bucket: str, key: str) -> str:
    """Path-style URL of an inline object, never carrying credentials"""
    if connection.endpoint:
        return f'{connection.endpoint.rstrip("/")}/{bucket}/{key}'
    host = f's3.{connection.region}.amazonaws.com' if connection.region else 's3.amazonaws.com'
    return f'https://{host}/{bucket}/{key}'


def _close_filesystem(filesystem: AbstractFileSystem) -> None:
    # s3fs only closes sync clients on garbage collection; `_s3creator` is what its own finalizer closes
    creator = getattr(filesystem, '_s3creator', None)
    if creator is not None:
        sync(filesystem.loop, creator.__aexit__, None, None, None)


class S3Location(Location):
    """An object `<bucket>/<key>` on an s3fs filesystem; fsspec calls run in a thread (sync API)"""

    readable = True
    writable = True

    def __init__(
        self, display: str, filesystem: AbstractFileSystem, path: str, max_file_size: int, *, owned: bool = False
    ):
        super().__init__(display)
        self._filesystem = filesystem
        self._path = path
        self._max_file_size = max_file_size
        self._owned = owned  # an inline filesystem, closed with the op; connector ones are shared and cached

    async def aclose(self) -> None:
        if self._owned:
            try:
                await asyncio.to_thread(_close_filesystem, self._filesystem)
            except Exception as e:
                logger.warning('closing the s3 client of %s failed', self.display, exc_info=e)

    async def get(self, workspace: Workspace) -> Materialized:
        local = workspace.new_file(self._path.rsplit('/', 1)[-1])
        await asyncio.to_thread(self._get, local)
        return Materialized(local, self.display)

    async def put(self, path: Path, mime_type: str) -> Delivered:
        try:
            await asyncio.to_thread(self._filesystem.put_file, str(path), self._path, ContentType=mime_type)
        except Exception as e:
            logger.warning('upload to %s failed', self.display, exc_info=e)
            raise DestinationFailed(f'upload to {self.display!r} failed ({type(e).__name__})') from e
        return Delivered(self.display, path.stat().st_size)

    def _get(self, local: Path) -> None:
        try:
            info = self._filesystem.info(self._path)
            if info.get('type') != 'file':
                raise SourceNotFound(f'{self.display!r} is not a file')
            if (info.get('size') or 0) > self._max_file_size:
                raise SourceTooLarge(f'source exceeds {self._max_file_size} bytes')
            self._filesystem.get_file(self._path, str(local))
        except ProblemError:
            raise
        except FileNotFoundError as e:
            raise SourceNotFound(f'{self.display!r} does not exist') from e
        except Exception as e:
            logger.warning('download of %s failed', self.display, exc_info=e)
            raise SourceFetchFailed(f'download of {self.display!r} failed ({type(e).__name__})') from e
        if local.stat().st_size > self._max_file_size:
            raise SourceTooLarge(f'source exceeds {self._max_file_size} bytes')
