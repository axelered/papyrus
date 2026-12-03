import asyncio
import ipaddress
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpcore
import httpx

Resolver = Callable[[str, int], Awaitable[list[str]]]

HTTP_SCHEMES = frozenset({'http', 'https'})


class HostForbidden(PermissionError):
    """The host is not allowed by the policy or resolves to a non-public address"""


class HostUnresolvable(OSError):
    """The host has no address; raised on connect by `PinnedBackend`, which httpx passes through unmapped"""


class RedirectFailed(Exception):
    """Too many redirects, or a redirect without a location"""


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split('%', 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split('%', 1)[0])
    except ValueError:
        return False
    return True


async def resolve_host(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


@dataclass(frozen=True)
class HostPolicy:
    """Outbound host policy: optional host allowlist, and only public addresses unless allow_private is set"""

    allowed_hosts: tuple[str, ...] = ()
    allow_private: bool = False
    resolver: Resolver = resolve_host

    def check_name(self, host: str) -> str:
        host = host.lower()
        if self.allowed_hosts and host not in self.allowed_hosts:
            raise HostForbidden(f'host {host!r} is not allowed')
        return host

    async def check(self, host: str, port: int) -> None:
        """Validates without pinning; resolution is skipped when private addresses are allowed anyway"""
        host = self.check_name(host)
        if not self.allow_private:
            await self.resolve(host, port)

    async def resolve(self, host: str, port: int) -> list[str]:
        """Returns the addresses to connect to, in resolver order; every one must pass, so a pin is never a weaker pick

        Raises HostForbidden on policy denial and OSError when the host cannot be resolved.
        """
        host = self.check_name(host)
        addresses = [host.split('%', 1)[0]] if is_ip(host) else await self.resolver(host, port)
        if not addresses:
            raise OSError(f'host {host!r} has no address')
        if not self.allow_private and not all(is_public(address) for address in addresses):
            raise HostForbidden(f'host {host!r} resolves to a non-public address')
        return list(dict.fromkeys(addresses))


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connects only to addresses `policy` validated, in the same step: no second lookup a rebinding DNS could answer

    httpcore starts TLS after `connect_tcp` with the URL host as `server_hostname`, so `Host`, SNI, certificate checks
    and pooling (keyed by hostname) are unchanged. Raises `HostForbidden` and `HostUnresolvable`, which httpx leaves
    unmapped (specs/architecture.md, HTTP Fetch Policy).
    """

    def __init__(self, policy: HostPolicy, inner: httpcore.AsyncNetworkBackend | None = None):
        self._policy = policy
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            addresses = await self._policy.resolve(host, port)
        except HostForbidden:
            raise
        except OSError as e:
            raise HostUnresolvable(f'cannot resolve host {host.lower()!r}') from e
        # one connect timeout for all addresses, tried in resolver order; the last error when none accepts
        deadline = None if timeout is None else time.monotonic() + timeout
        error: Exception = httpcore.ConnectError(f'no address of {host!r} accepted')
        for address in addresses:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                return await self._inner.connect_tcp(address, port, remaining, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                error = e
        raise error

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None
    ) -> httpcore.AsyncNetworkStream:
        raise HostForbidden('unix sockets are not allowed')

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def pin_transport(
    transport: httpx.AsyncHTTPTransport, policy: HostPolicy, inner: httpcore.AsyncNetworkBackend | None = None
) -> httpx.AsyncHTTPTransport:
    """httpx 0.28 has no public network backend option; `test_net` fails if the private attribute changes"""
    transport._pool._network_backend = PinnedBackend(policy, inner)
    return transport


@dataclass(frozen=True)
class Target:
    """The request to send instead of a hop, returned by an `intercept` hook"""

    url: httpx.URL
    headers: Mapping[str, str] = field(default_factory=dict)


Intercept = Callable[[httpx.URL], Awaitable[Target | None]]


class SafeClient:
    """httpx GETs that check the host policy on every hop and follow redirects by hand

    The scheme and host name are checked before each request; addresses are validated and pinned on connect by the
    client transport (`pin_transport`). Raises HostForbidden, HostUnresolvable, RedirectFailed and httpx errors.
    """

    def __init__(self, client: httpx.AsyncClient, policy: HostPolicy, max_redirects: int):
        self._client = client
        self._policy = policy
        self._max_redirects = max_redirects

    async def aclose(self) -> None:
        await self._client.aclose()

    @asynccontextmanager
    async def stream(
        self, url: str | httpx.URL, headers: Mapping[str, str] | None = None, intercept: Intercept | None = None
    ) -> AsyncIterator[httpx.Response]:
        """The first non-redirect response; `intercept` may replace one hop, after which it is no longer called

        `max_redirects` bounds the whole chain. `Authorization` is dropped when a redirect changes origin.
        """
        current = httpx.URL(url)
        sent = httpx.Headers(headers)
        for _ in range(self._max_redirects + 1):
            if intercept is not None and (target := await intercept(current)) is not None:
                current, sent, intercept = target.url, httpx.Headers(target.headers), None
            self._check(current)
            async with self._client.stream('GET', current, headers=sent, follow_redirects=False) as response:
                if not response.is_redirect:
                    yield response
                    return
                following = _redirect_target(response)
            if _origin(following) != _origin(current):
                sent.pop('authorization', None)
            current = following
        raise RedirectFailed(f'more than {self._max_redirects} redirects')

    def _check(self, url: httpx.URL) -> None:
        if url.scheme not in HTTP_SCHEMES or not url.host:
            raise HostForbidden(f'{str(url)!r} is not an http(s) URL')
        self._policy.check_name(url.host)


def _redirect_target(response: httpx.Response) -> httpx.URL:
    location = response.headers.get('location')
    if not location:
        raise RedirectFailed(f'redirect without location from {str(response.url)!r}')
    return response.url.join(location)


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port
