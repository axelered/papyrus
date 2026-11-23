from collections.abc import Callable, Iterable

import httpcore
import httpx
import pytest

from server.config import HttpConfig
from server.io.http import HttpFetcher
from server.io.links import LinkResolver

Handler = Callable[[httpx.Request], httpx.Response]
FetcherFactory = Callable[..., HttpFetcher]

PUBLIC_IP = '93.184.215.14'
OK = b'HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\ndata'


def _resolver(dns: dict[str, list[str]] | None):
    async def resolver(host: str, _: int) -> list[str]:
        if dns is None:
            return [PUBLIC_IP]
        if host not in dns:
            raise OSError(f'unknown host {host}')
        return dns[host]

    return resolver


@pytest.fixture
def make_fetcher() -> FetcherFactory:
    """Builds a fetcher over a mock transport (no pinning, HTTP behaviour only); hosts resolve via `dns`"""

    def make(
        handler: Handler,
        dns: dict[str, list[str]] | None = None,
        max_file_size: int = 1024,
        links: tuple[LinkResolver, ...] = (),
        **config: object,
    ) -> HttpFetcher:
        return HttpFetcher(
            HttpConfig.model_validate(config),
            max_file_size,
            transport=httpx.MockTransport(handler),
            resolver=_resolver(dns),
            links=links,
        )

    return make


class FakeNetwork(httpcore.AsyncNetworkBackend):
    """Socket layer under the real pinned transport: records every address connected to, answers canned responses

    `responses` maps an address to the raw responses of its successive connections (default `OK`); addresses in
    `refused` fail like a closed port.
    """

    def __init__(self, responses: dict[str, list[bytes]] | None = None, refused: Iterable[str] = ()):
        self.responses = responses or {}
        self.refused = set(refused)
        self.connects: list[tuple[str, int]] = []

    async def connect_tcp(
        self, host: str, port: int, timeout=None, local_address=None, socket_options=None
    ) -> httpcore.AsyncNetworkStream:
        self.connects.append((host, port))
        if host in self.refused:
            raise httpcore.ConnectError(f'{host} refused')
        queue = self.responses.get(host)
        return httpcore.AsyncMockStream([queue.pop(0) if queue else OK])

    async def sleep(self, seconds: float) -> None:
        pass


PinnedFactory = Callable[..., tuple[HttpFetcher, FakeNetwork]]


@pytest.fixture
def make_pinned() -> PinnedFactory:
    """Builds a fetcher over the real pinned transport and a `FakeNetwork`; hosts resolve via `resolver` or `dns`"""

    def make(
        dns: dict[str, list[str]] | None = None,
        network: FakeNetwork | None = None,
        resolver=None,
        **config: object,
    ) -> tuple[HttpFetcher, FakeNetwork]:
        network = network or FakeNetwork()
        fetcher = HttpFetcher(
            HttpConfig.model_validate(config), 1024, resolver=resolver or _resolver(dns), network=network
        )
        return fetcher, network

    return make
