import logging
import mimetypes
from collections.abc import Sequence
from dataclasses import dataclass
from email.message import Message
from email.utils import collapse_rfc2231_value
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import httpcore
import httpx

from server import version
from server.config import HttpConfig
from server.errors import SourceFetchFailed, SourceForbidden, SourceNotFound, SourceTooLarge
from server.io.links import LinkResolver
from server.io.workspace import Workspace
from server.utils.net import (
    HostForbidden,
    HostPolicy,
    HostUnresolvable,
    RedirectFailed,
    Resolver,
    SafeClient,
    Target,
    pin_transport,
    resolve_host,
)
from server.utils.problem import ProblemError

logger = logging.getLogger('papyrus.http')

_CHUNK = 64 * 1024
_NOT_FOUND = frozenset({404, 410})


@dataclass(frozen=True)
class Fetched:
    path: Path
    url: str  # final URL after redirects
    status: int
    link: str | None = None  # share link resolver the URL went through


class HttpFetcher:
    """Downloads http(s) sources, refusing non-public addresses on every connection unless allow_private is set

    Every connection is resolved, validated and pinned in one step by `PinnedBackend`, so DNS rebinding cannot swap
    the address. Tests replace the socket layer with `network`, or the whole transport with `transport`, which skips
    the pinning. Environment proxies, CA bundles and `.netrc` are ignored (`trust_env=False`).
    """

    def __init__(
        self,
        config: HttpConfig,
        max_file_size: int,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = resolve_host,
        network: httpcore.AsyncNetworkBackend | None = None,
        links: Sequence[LinkResolver] = (),
    ):
        self._config = config
        self._max_file_size = max_file_size
        self._links = tuple(links)
        policy = HostPolicy(config.allowed_hosts, config.allow_private, resolver)
        if transport is None:
            transport = pin_transport(httpx.AsyncHTTPTransport(trust_env=False), policy, network)
        client = httpx.AsyncClient(
            timeout=config.timeout, headers=_headers(config.locale), transport=transport, trust_env=False
        )
        self._client = SafeClient(client, policy, config.max_redirects)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, url: str, workspace: Workspace) -> Fetched:
        if not self._config.enabled:
            raise SourceForbidden('http(s) sources are disabled')
        matched: list[str] = []

        async def intercept(hop: httpx.URL) -> Target | None:
            for link in self._links:
                if (target := await link.resolve(hop, self._client)) is not None:
                    matched.append(link.name)
                    return target
            return None

        try:
            async with self._client.stream(url, intercept=intercept if self._links else None) as response:
                path = await self._save(response, workspace)
                return Fetched(path, str(response.url), response.status_code, matched[0] if matched else None)
        except HostForbidden as e:  # per hop on the name, and on connect for every new connection
            raise SourceForbidden(str(e)) from None
        except RedirectFailed as e:
            raise SourceFetchFailed(str(e)) from None
        except HostUnresolvable as e:
            raise SourceFetchFailed(str(e)) from e
        except ProblemError:
            raise
        except httpx.HTTPError as e:
            logger.warning('fetch of %s failed', url, exc_info=e)
            raise SourceFetchFailed(f'fetch of {url!r} failed ({type(e).__name__})') from e

    async def _save(self, response: httpx.Response, workspace: Workspace) -> Path:
        check_source_status(response, str(response.url))
        return await save_body(response, workspace, self._max_file_size)


def check_source_status(response: httpx.Response, display: str) -> None:
    """Maps a source response status; `display` names the source, so a signed URL never reaches the message"""
    if response.status_code in _NOT_FOUND:
        raise SourceNotFound(f'{display!r} returned HTTP {response.status_code}')
    if not response.is_success:
        raise SourceFetchFailed(f'{display!r} returned HTTP {response.status_code}')


async def save_body(response: httpx.Response, workspace: Workspace, max_file_size: int) -> Path:
    """Streams a response body into the workspace, enforcing `max_file_size` on the header and while reading"""
    length = response.headers.get('content-length')
    if length and length.isdigit() and int(length) > max_file_size:
        raise SourceTooLarge(f'source exceeds {max_file_size} bytes')

    local = workspace.new_file(_filename(response))
    received = 0
    with local.open('wb') as file:
        async for chunk in response.aiter_bytes(_CHUNK):
            received += len(chunk)
            if received > max_file_size:
                raise SourceTooLarge(f'source exceeds {max_file_size} bytes')
            file.write(chunk)
    return local


def user_agent() -> str:
    return f'Papyrus/{version.__version__}'


def _headers(locale: str | None) -> dict[str, str]:
    """RFC 9110 product token only, and the configured language (specs/architecture.md, Request Identity)"""
    headers = {'User-Agent': user_agent()}
    if locale:
        headers['Accept-Language'] = accept_language(locale)
    return headers


def accept_language(locale: str) -> str:
    """The tag, then its base language as a fallback, as Chromium sends it: `it-IT` gives `it-IT,it;q=0.9`"""
    base = locale.split('-', 1)[0]
    return locale if base == locale else f'{locale},{base};q=0.9'


def _filename(response: httpx.Response) -> str:
    """`Content-Disposition` name, else the URL basename, with an extension guessed from Content-Type when missing"""
    name = _disposition_name(response.headers.get('content-disposition'))
    name = name or PurePosixPath(unquote(response.url.path)).name or 'source'
    if not PurePosixPath(name).suffix:
        content_type = response.headers.get('content-type', '').split(';', 1)[0].strip()
        name += mimetypes.guess_extension(content_type) or ''
    return name


def _disposition_name(header: str | None) -> str | None:
    """RFC 6266 filename, `filename*` before `filename`; the workspace strips any path from it"""
    if not header:
        return None
    message = Message()
    message['content-disposition'] = header
    names = [value for key, value in message.get_params([], header='content-disposition') if key == 'filename']
    extended = [collapse_rfc2231_value(value) for value in names if isinstance(value, tuple)]
    plain = [value for value in names if isinstance(value, str)]
    return next((name for name in [*extended, *plain] if name.strip()), None)
