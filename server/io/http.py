import logging
import mimetypes
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

import httpcore
import httpx

from server import version
from server.config import HttpConfig
from server.errors import SourceFetchFailed, SourceForbidden, SourceNotFound, SourceTooLarge
from server.io.workspace import Workspace
from server.utils.net import HostForbidden, HostPolicy, HostUnresolvable, Resolver, pin_transport, resolve_host
from server.utils.problem import ProblemError

logger = logging.getLogger('papyrus.http')

HTTP_SCHEMES = frozenset({'http', 'https'})
_CHUNK = 64 * 1024
_NOT_FOUND = frozenset({404, 410})


@dataclass(frozen=True)
class Fetched:
    path: Path
    url: str  # final URL after redirects
    status: int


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
    ):
        self._config = config
        self._max_file_size = max_file_size
        self._policy = HostPolicy(config.allowed_hosts, config.allow_private, resolver)
        if transport is None:
            transport = pin_transport(httpx.AsyncHTTPTransport(trust_env=False), self._policy, network)
        self._client = httpx.AsyncClient(
            timeout=config.timeout, headers=_headers(config.locale), transport=transport, trust_env=False
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def fetch(self, url: str, workspace: Workspace) -> Fetched:
        if not self._config.enabled:
            raise SourceForbidden('http(s) sources are disabled')
        current = httpx.URL(url)
        try:
            for _ in range(self._config.max_redirects + 1):
                self._check(current)
                async with self._client.stream('GET', current, follow_redirects=False) as response:
                    if response.is_redirect:
                        current = self._redirect_target(response)
                        continue
                    path = await self._save(response, workspace)
                    return Fetched(path, str(response.url), response.status_code)
        except HostForbidden as e:  # raised on connect, for every new connection and so every redirect hop
            raise SourceForbidden(str(e)) from None
        except HostUnresolvable as e:
            raise SourceFetchFailed(str(e)) from e
        except ProblemError:
            raise
        except httpx.HTTPError as e:
            logger.warning('fetch of %s failed', current, exc_info=e)
            raise SourceFetchFailed(f'fetch of {str(current)!r} failed ({type(e).__name__})') from e
        raise SourceFetchFailed(f'more than {self._config.max_redirects} redirects')

    def _check(self, url: httpx.URL) -> None:
        """Scheme and host name per hop, before the request; addresses are checked on connect"""
        if url.scheme not in HTTP_SCHEMES or not url.host:
            raise SourceForbidden(f'{str(url)!r} is not an http(s) URL')
        try:
            self._policy.check_name(url.host)
        except HostForbidden as e:
            raise SourceForbidden(str(e)) from None

    @staticmethod
    def _redirect_target(response: httpx.Response) -> httpx.URL:
        location = response.headers.get('location')
        if not location:
            raise SourceFetchFailed(f'redirect without location from {str(response.url)!r}')
        return response.url.join(location)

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
    """RFC 9110 product token only, and the configured language (adr/architecture.md, Request Identity)"""
    headers = {'User-Agent': user_agent()}
    if locale:
        headers['Accept-Language'] = accept_language(locale)
    return headers


def accept_language(locale: str) -> str:
    """The tag, then its base language as a fallback, as Chromium sends it: `it-IT` gives `it-IT,it;q=0.9`"""
    base = locale.split('-', 1)[0]
    return locale if base == locale else f'{locale},{base};q=0.9'


def _filename(response: httpx.Response) -> str:
    """URL basename, with an extension guessed from Content-Type when missing so format detection still works"""
    name = PurePosixPath(unquote(response.url.path)).name or 'source'
    if not PurePosixPath(name).suffix:
        content_type = response.headers.get('content-type', '').split(';', 1)[0].strip()
        name += mimetypes.guess_extension(content_type) or ''
    return name
