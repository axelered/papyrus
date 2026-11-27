import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

import httpcore
import httpx

Resolver = Callable[[str, int], Awaitable[list[str]]]


class HostForbidden(PermissionError):
    """The host is not allowed by the policy or resolves to a non-public address"""


class HostUnresolvable(OSError):
    """The host has no address; raised on connect by `PinnedBackend`, which httpx passes through unmapped"""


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
    unmapped (adr/architecture.md, HTTP Fetch Policy).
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
